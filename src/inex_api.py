"""INEX via HTTP direto (httpx), substituindo a navegação Playwright.

Os **5 passos** do fluxo rodam aqui — o navegador só faz o login (os endpoints de
autenticação têm gate anti-bot; os `/secure/` aceitam o JWT do localStorage):

  1 · Solicitação de Compra   `criar_solicitacao`
  2 · Inexigibilidade         `criar_inexigibilidade`
  3 · Liberar                 `liberar_processo`
  4 · Homologação             `homologar`
  5 · Contratação             `criar_contrato`

Método: capturar um fluxo real com `src.api.attach_capture(..., with_response=True)`
(`uv run inex.py --capture`), usar os `request_body` como TEMPLATES e substituir só o
que varia. O núcleo comum (trace, formatação, REPLACE_PROPERTY, confirmação de
soft-validation) está em `src/epublica_rest.py`.

Três padrões que valem para o backend inteiro e custaram caro para descobrir:

- **Pojo vivo > template.** Onde existe um `form`/`novo` que devolve o pojo já escopado
  ao registro (`_form_pojo`), use-o. O pojo do trace carrega ids do processo CAPTURADO
  em campos aninhados que não dá para achar por substituição, e o servidor recusa lá na
  frente com `[RW-0004] "… não pertence a licitação X"`.
- **Lupas escopadas pela tela.** O escopo de uma lupa não vai em `idHeadParentAsLong`:
  vai serializado em `selectBean.beanText` / `searchParams.formPojo`, e a MESMA lupa tem
  corpos diferentes por tela (`selectBean.currentPath`). Ver `_select_listAll`.
- **Soft-validation.** As caixas de "Atenção" são um 409 com lista `CONFIRM`, reenviado
  com o header `x-epublica-confirms` — automático no `Rest.call`.
"""

from __future__ import annotations

import copy
import json
import re
import unicodedata
import uuid
from decimal import Decimal
from pathlib import Path

from src.api import EpublicaClient
from src.epublica_rest import Rest, br_money, load_trace, template, to_br, to_iso

TRACE_PATH = Path(__file__).resolve().parent.parent / "INEX" / "inex_trace.jsonl"

# Máquina de estados do movimento (campo `labelStatusMovimento` do entity-graph),
# observada no trace de um pipeline completo:
#   Não liberada → Liberada → Publicada → Abertura de Documento
#                → Proposta de Preços → Julgado → Homologado
STATUS_NAO_LIBERADA = "Não liberada"

def _trace() -> list[dict]:
    """Templates deste fluxo. O cache vive no `load_trace` (comum a todos os fluxos)."""
    return load_trace(TRACE_PATH)


# ---------------------------------------------------------------------------
# Buscas (o que na UI eram lupas/grids)
# ---------------------------------------------------------------------------

def _trace_pairs(resource: str):
    """(request_body, response_body) de cada `{resource}/listAll` do trace, em ordem."""
    alvo = f"{resource}/listAll"
    for rec in _trace():
        if rec["method"] != "POST" or alvo not in rec["url"] or not rec.get("request_body"):
            continue
        try:
            resp = json.loads(rec.get("response_body") or "null")
        except json.JSONDecodeError:
            resp = None
        yield json.loads(rec["request_body"]), resp


def _search_template(resource: str, *, grupo: str | None = None) -> tuple[dict, bool]:
    """Template de `{resource}/listAll`, preferindo uma ocorrência COM busca simples.

    A mesma listagem aparece várias vezes no trace (carga inicial sem filtro, recargas,
    e a que o usuário filtrou). Quando existe a filtrada, ela é a melhor: dá para filtrar
    no servidor. Algumas lupas, porém, nunca foram filtradas (na UI o usuário escolhia a
    linha na modal, sem digitar) — aí devolvemos a versão sem filtro e a seleção é feita
    no cliente. O `keyActive` NUNCA é inventado: varia por tela e as que não têm chaves
    de busca simples respondem "Filtro simples não implementado".

    `grupo` desempata quando a MESMA rota serve a lupas diferentes: `tiporegistro/listAll`,
    por exemplo, tem o mesmo `idTable` para "finalidade" (LICITACAO_FINALIDADE), "pesquisa
    de preço" (PP_CONTRATACAO_SERVICO) e "categoria do processo" (CATEGORIA_PROCESSO_PNCP)
    — o que muda é o corpo. Escolhemos a ocorrência cuja RESPOSTA capturada trouxe aquele
    grupo; pegar a errada devolve entidades de outro universo e o servidor estoura um
    NullPointerException lá na frente.

    Retorna (body, tem_busca_simples).
    """
    primeiro = None
    for body, resp in _trace_pairs(resource):
        if grupo:
            rows = (resp or {}).get("rows") or []
            if not any(r.get("grupo") == grupo for r in rows if isinstance(r, dict)):
                continue
        if primeiro is None:
            primeiro = body
        if ((body.get("searchBean") or {}).get("searchProperties") or {}).get("simple"):
            return copy.deepcopy(body), True
    if primeiro is None:
        raise LookupError(
            f"{resource}/listAll: ausente no trace" + (f" para o grupo {grupo!r}" if grupo else "")
        )
    return copy.deepcopy(primeiro), False


# Lupas: resource -> (currentPath, idTable, keyActive). É tudo que o servidor precisa
# para saber QUAL lupa é — o resto do corpo capturado (actions, title, textNoData…) é
# configuração da tabela do SPA, que ele ignora. Extraído do trace uma vez e verificado
# endpoint a endpoint: mesmo termo, mesma linha escolhida, ~300 bytes no lugar de 2–27 KB.
#
# `currentPath` escopa a lupa à tela; sem ele, `compras/material` e `tiporegistro`
# devolvem a listagem inteira (o material certo nem vem na página) e a escolha sai
# errada. Já a lupa de despesa é o oposto: com `currentPath` o servidor estoura
# NullPointerException — por isso ele é opcional, e o None ali é deliberado.
_LUPAS: dict[str, tuple[str | None, str, str | None]] = {
    "despesa": (
        None,
        "compublicacontabilidadeorcamentodespesawebDespesaTableService", "all"),
    "compras/material": (
        "comprassecuresolicitacaoemissaoitemmaterialmodalView",
        "compublicacomprasmovimentoservicesolicitacaoemissaotablematerialrelacionar"
        "SolicitacaoMaterialTableService", None),
    "advogado": (
        "comprassecureprocessolicitatorioinexigibilidadeCustom",
        "compublicamultifinalitarioadvogadowebAdvogadoTableService", "all"),
    "documentohabilitacao": (
        "comprassecureprocessolicitatorioinexigibilidadedocumentoExigidoTable",
        "compublicamultifinalitariodocumentohabilitacaowebDocumentoHabilitacaoTableService",
        "all"),
    "veiculocomunicacao": (
        "comprassecurepublicacaoLicitacaoView",
        "compublicamultifinalitarioveiculocomunicacaowebVeiculoComunicacaoTableService", None),
    "veiculocomunicacaotipo": (
        "comprassecurepublicacaoLicitacaoView",
        "compublicamultifinalitarioveiculocomunicacaotipowebVeiculoComunicacaoTipoTableService",
        None),
    "tiporegistro": (
        "comprassecureprocessolicitatorioinexigibilidadeconfiguracaoView",
        "compublicanucleotiporegistrowebTipoRegistroTableService", None),
}


def _corpo_lupa(resource: str, termo: str) -> dict | None:
    """Corpo de `{resource}/listAll` montado aqui, sem template. None se a lupa não
    estiver mapeada — aí o chamador cai no trace."""
    if resource not in _LUPAS:
        return None
    path, id_table, key_active = _LUPAS[resource]
    body: dict = {
        "idTable": id_table,
        "pagination": {"count": 300},
        "searchBean": {"searchProperties": {
            "simple": {"value": str(termo), "keyActive": key_active}}},
    }
    if path:
        body["selectBean"] = {"currentPath": path}
    return body


def _buscar(rest: Rest, nome: str, resource: str, termo: str, *, campo="codigo",
            grupo: str | None = None) -> dict:
    """Busca genérica de lupa: POST {resource}/listAll e match pelo CÓDIGO exato —
    com fallback para a 1ª linha.

    O fallback existe porque em algumas lupas o termo casa por outra coluna e o código
    difere; é o mesmo comportamento do `lookup_search_pick` do caminho Playwright, que
    foi ajustado ao vivo depois de o match estrito quebrar o caso da despesa.

    O corpo sai do `_LUPAS` quando a lupa está mapeada; as que não estão continuam vindo
    do trace. `grupo` desempata rotas que servem a lupas diferentes (`tiporegistro`) —
    com o corpo montado aqui ele é só filtro das linhas devolvidas.
    """
    body = _corpo_lupa(resource, termo)
    if body is None:
        body, tem_busca = _search_template(resource, grupo=grupo)
        if tem_busca:
            body["searchBean"]["searchProperties"]["simple"]["value"] = str(termo)
        elif body.get("pagination"):
            body["pagination"]["count"] = 300  # sem filtro: traz tudo e escolhe aqui
    rows = (rest.post(nome, f"{resource}/listAll", body) or {}).get("rows") or []
    rows = [r for r in rows if r.get("id") is not None]
    if grupo:
        rows = [r for r in rows if r.get("grupo") == grupo]
    if not rows:
        raise RuntimeError(f"{nome}: nada encontrado para {termo!r}")
    exato = [r for r in rows if str(r.get(campo)) == str(termo)]
    return exato[0] if exato else rows[0]


def _buscar_solicitacao(rest: Rest, pojo: dict, numero: str) -> dict:
    """A solicitação a vincular ao processo, pela lupa ESCOPADA pelo formulário.

    ⚠️ Esta lupa filtra pela DATA: só oferece solicitações com `data <= formPojo.
    licitacao.emissao`. Usar o template do trace sem reescrever o `formPojo` mandava a
    emissão do processo CAPTURADO (2026-08-07), então qualquer solicitação posterior a
    essa data ficava invisível — e o erro saía como "nada encontrado", parecendo
    problema da solicitação. Verificado trocando só essa data no corpo: com 2026-08-07 a
    solicitação 436 (de 2026-08-08) não aparece; com 2026-08-08 aparece.

    Como o `pojo` desta execução já traz `licitacao.emissao` correta, o escopo passa a
    acompanhar a emissão informada — e não a data em que o trace foi capturado.
    """
    body, tem_busca = _search_template("select/solicitacao")
    sb = body.setdefault("selectBean", {})
    # beanText é o configItem (é nele que a lupa devolve a seleção); formPojo é o
    # formulário inteiro, de onde sai o filtro por data.
    sb["beanText"] = json.dumps(pojo["configItem"])
    try:
        params = json.loads(sb.get("searchParams") or "{}")
    except json.JSONDecodeError:
        params = {}
    params["formPojo"] = json.dumps(pojo)
    sb["searchParams"] = json.dumps(params)

    if tem_busca:
        body["searchBean"]["searchProperties"]["simple"]["value"] = str(numero)
    elif body.get("pagination"):
        body["pagination"]["count"] = 300
    rows = [r for r in ((rest.post("solicitacao", "select/solicitacao/listAll", body) or {})
                        .get("rows") or []) if r.get("id") is not None]
    codigo = str(numero).split("/")[0]
    exato = [r for r in rows if str(r.get("codigo")) == codigo]
    if exato:
        return exato[0]
    if rows:
        return rows[0]
    raise RuntimeError(
        f"Solicitação {numero} não aparece na lupa do processo. A lupa só lista "
        f"solicitações com data até a emissão do processo "
        f"({to_br(pojo['licitacao']['emissao'])}) — confira se a solicitação não é "
        f"posterior a essa data."
    )


def buscar_solicitacao_liberada(rest: Rest, termo: str, documento: str,
                                prefixo: str) -> dict | None:
    """Solicitação LIBERADA deste credor, preferindo as que casam o prefixo de teste.

    Substitui o `find_solicitacao_numero` (que raspava a grid) e herda as duas manhas
    dele: (a) a busca simples NÃO casa o CNPJ pontuado, então procuramos pelo 1º nome
    do contratado e filtramos as linhas cuja descrição contém o documento; (b) entre as
    LIBERADA vale a de maior código, primeiro entre as que casam o prefixo e, se
    nenhuma casar (o `test` foi bumpado entre os Passos 1 e 2), entre todas.

    Retorna `{"numero": "352/2026", "codigo": 352, "exato": bool}` ou None.
    """
    body, _ = _search_template("solicitacao")
    body["searchBean"]["searchProperties"]["simple"]["value"] = termo
    if body.get("pagination"):
        # o template vem com 25 por página; a busca simples casa `all` (código, data,
        # descrição…), então um termo pouco discriminante enche a 1ª página de lixo e a
        # solicitação recém-liberada não chega até o filtro por CNPJ abaixo.
        body["pagination"]["count"] = 300
    rows = (rest.post("buscar_solicitacao", "solicitacao/listAll", body) or {}).get("rows") or []
    liberadas = [
        r for r in rows
        if str(r.get("situacao") or "").upper() == "LIBERADA" and r.get("codigo")
        and documento in str(r.get("descricao") or "")
    ]
    if not liberadas:
        return None
    com_prefixo = [
        r for r in liberadas if prefixo and prefixo in str(r.get("descricao") or "")
    ]
    escolhidas = com_prefixo or liberadas
    melhor = max(escolhidas, key=lambda r: r["codigo"])
    ano = str(melhor.get("exercicio") or (melhor.get("data") or "")[:4])
    return {"numero": f"{melhor['codigo']}/{ano}", "codigo": melhor["codigo"],
            "exato": bool(com_prefixo)}


def buscar_processo(rest: Rest, numero: str) -> dict | None:
    """Processo de compra pelo Número (ex.: 'TEST05-INEX-267/2026').

    Equivale ao `find_processo_rid` do caminho Playwright (que digitava na busca da
    grid e lia o rid da linha), mas sem o retry por Enter que não dispara: aqui o
    filtro vai no corpo e a resposta já traz o id.
    """
    body = template(_trace(), "POST", "processo/licitatorio/listAll")
    body["searchBean"]["searchProperties"]["simple"] = {"value": numero, "keyActive": "all"}
    resp = rest.post("buscar_processo", "processo/licitatorio/listAll", body)
    rows = (resp or {}).get("rows") or []
    for row in rows:
        # a grid devolve o número dentro de um HTML na coluna de descrição
        if numero in str(row.get("licitacaoTable") or "") or numero == row.get("numero"):
            return row
    # SEM fallback para rows[0]: a busca simples casa por outras colunas além do número,
    # e devolver "a única linha que veio" faria os Passos 3/4/5 liberarem, homologarem ou
    # contratarem o processo ERRADO. Melhor falhar dizendo o que veio.
    return None


# ---------------------------------------------------------------------------
# Passo 1 — Solicitação de Compra
# ---------------------------------------------------------------------------

def _num(value) -> float:
    """'R$ 57.000,00' / '57.000,00' / 57000 -> 57000.0."""
    if isinstance(value, (int, float, Decimal)):
        return float(value)
    s = str(value).replace("R$", "").strip().replace(".", "").replace(",", ".")
    return float(s or 0)


def _qtd_fmt(value) -> str:
    """Quantidade no formato do grid: 5 casas decimais (ex.: '1,00000')."""
    return f"{Decimal(str(_num(value))):,.5f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _despesas_lista(despesas) -> list[str]:
    """Aceita `"1050"` ou `["824", "1123"]` — as funções abaixo são API pública e uma
    string solta (chamada ad-hoc, REPL) tem de continuar valendo."""
    itens = [despesas] if isinstance(despesas, str) else list(despesas or [])
    itens = [str(d).strip() for d in itens if str(d).strip()]
    if not itens:
        raise RuntimeError("nenhuma despesa informada (info.toml: `despesas = [...]`)")
    return itens


_VALOR_MINIMO_DESPESA = Decimal("0.01")


def _valores_despesas(valor_total, n: int) -> list[float]:
    """N linhas de despesa: a 1ª leva o VALOR TOTAL inteiro; as demais, R$ 0,01.

    NÃO é rateio. O e-Publica recusa linha de despesa com 0,00, então as despesas
    secundárias entram com o menor valor aceito, só para ficarem VINCULADAS ao processo.
    O total da grid fica `valor_total + 0,01*(n-1)` — e é assim mesmo: verificado na
    tela, solicitação 450/2026 gravou R$ 15.000,01 e foi LIBERADA. Os itens e as
    parcelas seguem com o valor redondo do PDF.
    """
    if n < 1:
        raise RuntimeError("é preciso ao menos uma despesa")
    total = Decimal(str(_num(valor_total))).quantize(_VALOR_MINIMO_DESPESA)
    return [float(total)] + [float(_VALOR_MINIMO_DESPESA)] * (n - 1)


def _buscar_despesa(rest: Rest, nome: str, codigo: str) -> dict:
    """A despesa da lupa, avisando no log quando o código devolvido não é o pedido.

    O `_buscar` cai na 1ª linha quando nada casa exato (fallback deliberado — a lupa
    "Despesas LOA" às vezes casa por outra coluna). Com N despesas são N chances de
    gravar a dotação errada, e o sintoma só apareceria lá no Gerar (CMP-0003).
    """
    desp = _buscar(rest, nome, "despesa", codigo)
    if str(desp.get("codigo")) != str(codigo):
        rest.log.append({"step": nome, "aviso": f"pedi {codigo}, veio {desp.get('codigo')}"})
    return desp


def criar_solicitacao(
    client: EpublicaClient,
    *,
    descricao: str,
    emissao: str,
    centro_custo: str,
    material: str,
    despesas,
    itens: list[dict],
    valor_total,
    commit: bool = False,
    liberar: bool = True,
    steps_log: list | None = None,
) -> dict:
    """Cria (e libera) a Solicitação de Compra via HTTP.

    A tela é um formulário com DUAS grids em rascunho no servidor: os itens e as
    despesas. Cada grid nasce de um `.../draft` que devolve um `draftTaskId`; as linhas
    são empurradas com `.../draft-update`; o `POST solicitacao/emissao` final grava tudo
    referenciando esses task ids (por isso o corpo do commit é pequeno).

      1  GET  solicitacao/emissao/novo?tipo=COMPRA        -> pojo base
      2  POST solicitacao/emissao/despesa/draft {}        -> despesaTaskId
      3  POST solicitacao/emissao/item/material/draft {}  -> materialTaskId
      4  POST centroCusto/select/doSelect                 -> centro de custo (era ui-select)
      5  POST compras/material/listAll                    -> material (era lupa)
      6  POST .../item/material/draft-update              -> 1 linha por item
      7  POST despesa/listAll                             -> despesa (era lupa)
      8  POST .../despesa/draft-update                    -> 1 linha por despesa
      9  POST solicitacao/emissao                         -> COMMIT  {id}
     10  GET  solicitacao/emissao?id={id}                 -> movimento id + codigo
     11  PUT  solicitacao/emissao/libera/{movimento_id}   -> LIBERADA

    `itens`: [{"complemento": str, "quantidade": num, "valor_unit": num|str}].
    `despesas`: código único ou lista de códigos — a 1ª leva o valor total, as demais
    R$ 0,01 (ver `_valores_despesas`).
    `valor_total`: o "VALOR TOTAL DO CONTRATO" do PDF — é ele que vai na despesa, e não a
    soma dos itens, para não divergir do que os Passos 2 e 5 gravam.
    `commit=False` executa 1..8 (rascunhos descartáveis) e não grava nada.
    """
    rest = Rest(client, alias=client.alias, exercicio=client.exercicio, log=steps_log)
    recs = _trace()
    out: dict = {
        "solicitacao_id": None, "movimento_id": None, "numero": None,
        "liberada": False, "committed": False, "steps": rest.log,
    }

    # 1. pojo base do movimento
    pojo = rest.get("novo", "solicitacao/emissao/novo", params={"tipo": "COMPRA"})

    # 2-3. rascunhos das duas grids
    despesa_task = rest.post("draft_despesa", "solicitacao/emissao/despesa/draft", {})["draftTaskId"]
    material_task = rest.post(
        "draft_material", "solicitacao/emissao/item/material/draft", {}
    )["draftTaskId"]
    pojo["despesaTaskId"] = despesa_task
    pojo["materialTaskId"] = material_task

    # 4. cabeçalho: data, descrição e centro de custo
    sol = pojo["solicitacao"]
    sol["data"] = to_iso(emissao)
    sol["data_fmt"] = to_br(emissao)
    sol["descricao"] = descricao

    cc_tpl = copy.deepcopy(template(recs, "POST", "centroCusto/select/doSelect"))
    cc_tpl["searchValue"] = str(centro_custo)
    centros = rest.post("centro_custo", "centroCusto/select/doSelect", cc_tpl) or []
    centro = next((c for c in centros if str(c.get("codigo")) == str(centro_custo)), None)
    if not centro:
        raise RuntimeError(f"Centro de custo {centro_custo!r} não encontrado")
    sol["centroCusto"] = centro

    # 5-6. itens (o material é o mesmo para todos — uma busca só)
    mat = _buscar(rest, "material", "compras/material", material)
    item_tpl = template(recs, "POST", "solicitacao/emissao/item/material/draft-update")
    row_tpl = item_tpl["registers"][0]
    for n, item in enumerate(itens, 1):
        qtd = _num(item["quantidade"])
        unit = _num(item["valor_unit"])
        total = qtd * unit
        row = copy.deepcopy(row_tpl)
        row.update({
            "solicitacao": sol, "material": mat,
            "materialTaskId": material_task, "despesaTaskId": despesa_task,
            "complemento": item["complemento"], "complemento_fmt": item["complemento"],
            "quantidade": qtd, "quantidade_fmt": _qtd_fmt(qtd),
            "valorUnitario": unit, "valorUnitario_fmt": _qtd_fmt(unit),
            "valorTotal": total, "valorTotal_fmt": br_money(total),
            "uniqueID": str(uuid.uuid4()), "isInserting": True, "editing": True,
        })
        row.pop("compraItem", None)  # só existe quando a linha vem de um item já gravado
        rest.post(
            f"item[{n}]", "solicitacao/emissao/item/material/draft-update",
            {"draftTaskId": material_task, "registers": [row]},
        )

    # 7-8. despesa: usa o VALOR TOTAL DO CONTRATO lido do PDF — o mesmo que os Passos 2 e
    # 5 enviam. Recalcular pela soma dos itens fazia a reserva orçamentária divergir do
    # processo quando o arredondamento por item ou o parser da tabela não fechavam.
    drow_tpl = template(recs, "POST", "solicitacao/emissao/despesa/draft-update")["registers"][0]
    codigos = _despesas_lista(despesas)
    for n, (codigo, valor) in enumerate(
        zip(codigos, _valores_despesas(valor_total, len(codigos))), 1
    ):
        desp = _buscar_despesa(rest, f"despesa[{n}]", codigo)
        drow = copy.deepcopy(drow_tpl)
        drow.update({
            "pojo": pojo, "despesa": desp,
            "valorIndicado": valor, "valorIndicado_fmt": None,
            "uniqueID": str(uuid.uuid4()), "dirty": True, "editing": True,
            # A grid abre com UMA linha em branco em edição (o template do trace tem
            # isInserting=False); da 2ª em diante a linha nasce do "+ Novo", como nos
            # itens e nas parcelas — daí o True.
            "isInserting": n > 1,
        })
        rest.post(
            f"despesa_row[{n}]", "solicitacao/emissao/despesa/draft-update",
            {"draftTaskId": despesa_task, "registers": [drow]},
        )

    if not commit:
        return out

    # 9. commit
    saved = rest.post("commit", "solicitacao/emissao", pojo)
    sol_id = saved["id"]
    out["solicitacao_id"] = sol_id
    out["committed"] = True

    # 10. recarrega p/ pegar o id do movimento e o código (= número da solicitação)
    mov = rest.get("reload", "solicitacao/emissao", params={"id": sol_id})
    out["movimento_id"] = mov.get("id")
    codigo = (mov.get("solicitacao") or {}).get("codigo")
    ano = to_iso(emissao)[:4]
    out["numero"] = f"{codigo}/{ano}" if codigo else None

    # 11. liberar
    if liberar:
        rest.put("liberar", f"solicitacao/emissao/libera/{out['movimento_id']}",
                 out["movimento_id"])
        out["liberada"] = True
    return out


# ---------------------------------------------------------------------------
# Passo 2 — Processo de Inexigibilidade
# ---------------------------------------------------------------------------

# Caracteres que o SPA troca por "_" no nome antes de subir (mesma regex do
# pFileServerService.uploadToFileServer).
_NOME_INVALIDO_RE = re.compile(r"""[/\\?%*:|"<>$&#@']+""")


def upload_arquivo(client: EpublicaClient, path) -> str:
    """Sobe um arquivo e devolve o `codeSessionFile` (id temporário do file-server).

    O upload NÃO é `/rest/.../secure/`: é `POST /epublica/app/file-server/upload?alias=…`
    com `multipart/form-data`. E são **DUAS partes**, não uma:

      file_part  XML de metadados (nome, extensão COM ponto, tamanho, anexo=false)
      file       os bytes, como application/octet-stream

    Mandar só o `file` devolve **204 sem corpo** — e o servidor não guarda nada. Não é
    erro HTTP: `204` passa por `is_success`, e o id sai vazio, então o texto era gravado
    sem anexo e ninguém percebia até abrir a tela ("Arquivo para Publicação" em branco).
    Com o `file_part` a resposta é 200 e o corpo é o id puro (ex.: "6586405").

    O contrato veio do bundle do próprio SPA (`main.js`, `pFileServerService`): o upload é
    multipart e o `attach_capture` só grava as chamadas JSON de `/rest/`, então ele nunca
    apareceu no trace.
    """
    path = Path(path)
    raw = path.read_bytes()
    nome = _NOME_INVALIDO_RE.sub("_", path.name)
    ponto = nome.rfind(".")
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f"<FileUploadXml><name>{nome[:ponto]}</name>"
        f"<extensao>{nome[ponto:]}</extensao>"
        f"<tamanho>{len(raw)}</tamanho><anexo>false</anexo></FileUploadXml>"
    )
    r = client.post(
        "/app/file-server/upload",
        params={"alias": client.alias},
        files={
            "file_part": ("file_part", xml.encode("utf-8"),
                          "application/xml; charset: ISO-8859-1"),
            "file": ("file", raw, "application/octet-stream"),
        },
    )
    if not r.is_success:
        raise RuntimeError(f"upload {path.name}: HTTP {r.status_code} {r.text[:200]}")
    file_id = r.text.strip().strip('"')
    if not file_id:
        # 204 (ou 200 vazio): o file-server aceitou e descartou. Falhar aqui, e não
        # gravar um texto sem anexo.
        raise RuntimeError(
            f"upload {path.name}: HTTP {r.status_code} sem id — o file-server não "
            f"guardou o arquivo (falta o file_part?)"
        )
    return file_id


def _do_select(rest: Rest, nome: str, resource: str, valor: str, *, campo="codigoTotal") -> dict:
    """Lupas do tipo `doSelect` (centro de custo, pasta de texto, fornecedor): devolvem
    uma LISTA de candidatos para o termo digitado."""
    body = copy.deepcopy(template(_trace(), "POST", f"{resource}/doSelect"))
    body["searchValue"] = str(valor)
    rows = rest.post(nome, f"{resource}/doSelect", body) or []
    if not rows:
        raise RuntimeError(f"{nome}: nada encontrado para {valor!r}")
    exato = [r for r in rows if str(r.get(campo)) == str(valor)]
    return exato[0] if exato else rows[0]


def criar_inexigibilidade(
    client: EpublicaClient,
    *,
    numero: str,
    emissao: str,
    objeto: str,
    solicitacao_numero: str,
    responsavel_juridico: str,
    despesas,
    valor_total,
    documento_credor: str,
    documentos: list[str],
    textos: list[tuple],
    config_categoria: str = "8",
    commit: bool = False,
    steps_log: list | None = None,
) -> dict:
    """Cria o Processo de Inexigibilidade completo via HTTP.

    O miolo é o mesmo padrão da Solicitação (duas grids em rascunho + commit), com um
    detalhe: o `POST .../gerarItens` recebe **o formulário inteiro** e o commit
    (`POST processo/licitatorio/inexigibilidade`) recebe **exatamente o mesmo corpo**
    (só `hasItem` muda). Por isso usamos o corpo capturado do `gerarItens` como TEMPLATE
    do edital inteiro — todos os campos fixos (finalidade, embasamento legal, modo de
    disputa, forma de entrega/pagamento, textos padrão…) vêm de lá já corretos — e
    substituímos só o que varia por INEX, mais o advogado, que vem do info.toml.

      1  GET  .../inexigibilidade/novo
      2  POST .../despesas/draft  +  .../itens/draft   -> draftTaskIds
      3  POST advogado/listAll  +  select/solicitacao/listAll
      4  POST .../gerarItens            (formulário inteiro + a solicitação escolhida)
      5  POST .../despesas/draft-update (linha da despesa)
      6  POST processo/licitatorio/inexigibilidade   -> COMMIT, devolve o licitacao id

    Dados complementares (depois do commit):
      7  documentohabilitacao/listAll + .../documentoExigido/merge   (1 por documento)
      8  participantes: draft -> fornecedor/doSelect -> serverActions -> draft-update -> save
      9  textos: upload multipart -> textopasta/doSelect -> .../textos/save   (1 por texto)
     10  configuracao/listAll -> seta 04.01 -> configuracao/saveAll

    `textos`: [(codigo_pasta, nome, caminho_do_pdf)].
    """
    rest = Rest(client, alias=client.alias, exercicio=client.exercicio, log=steps_log)
    recs = _trace()
    out: dict = {
        "licitacao_id": None, "movimento_id": None, "numero": numero,
        "documentos": 0, "textos": 0, "anexos": [], "committed": False, "steps": rest.log,
    }

    # 1-2. pojo base (só para validar a rota) e os dois rascunhos de grid
    rest.get("novo", "processo/licitatorio/inexigibilidade/novo")
    despesa_task = rest.post(
        "draft_despesas", "processo/licitatorio/inexigibilidade/despesas/draft", {}
    )["draftTaskId"]
    item_task = rest.post(
        "draft_itens", "processo/licitatorio/inexigibilidade/itens/draft", {}
    )["draftTaskId"]

    # 3. formulário completo a partir do template + o que varia
    pojo = copy.deepcopy(template(recs, "POST", "processo/licitatorio/inexigibilidade/gerarItens"))
    lic = pojo["licitacao"]
    lic["numero"] = numero
    lic["emissao"] = to_iso(emissao)
    lic["emissao_fmt"] = to_br(emissao)
    lic["objetoResumido"] = objeto
    lic["execucaoInicio"] = to_iso(emissao)
    lic["advogado"] = _buscar(rest, "advogado", "advogado", responsavel_juridico)
    pojo["itemDraftTaskId"] = item_task
    pojo["despesaDraftTaskId"] = despesa_task
    pojo["title"] = "Adicionar inexigibilidade"

    sol = _buscar_solicitacao(rest, pojo, solicitacao_numero)
    pojo["configItem"]["solicitacoes"] = [sol]

    # 4. gera os itens a partir da solicitação
    rest.post("gerarItens", "processo/licitatorio/inexigibilidade/gerarItens", pojo)

    # 5. despesas — a 1ª com o valor total, as demais com R$ 0,01 (ver _valores_despesas).
    # O `detalhamentoCard` vem do template e fica como está: é HTML da despesa capturada,
    # o servidor ignora, e já era enviado assim quando havia uma despesa só.
    drow_tpl = template(
        recs, "POST", "processo/licitatorio/inexigibilidade/despesas/draft-update"
    )["registers"][0]
    codigos = _despesas_lista(despesas)
    for n, (codigo, valor) in enumerate(
        zip(codigos, _valores_despesas(valor_total, len(codigos))), 1
    ):
        desp = _buscar_despesa(rest, f"despesa[{n}]", codigo)
        drow = copy.deepcopy(drow_tpl)
        drow.update({
            "pojo": pojo, "despesa": desp, "valor": valor, "valor_fmt": None,
            "uniqueID": str(uuid.uuid4()), "dirty": True, "editing": True,
            "isInserting": n > 1,
        })
        rest.post(
            f"despesa_row[{n}]", "processo/licitatorio/inexigibilidade/despesas/draft-update",
            {"draftTaskId": despesa_task, "registers": [drow]},
        )

    if not commit:
        return out

    # 6. commit
    pojo["hasItem"] = True
    saved = rest.post("commit", "processo/licitatorio/inexigibilidade", pojo)
    licitacao_id = ((saved or {}).get("value") or {}).get("id")
    if not licitacao_id:
        raise RuntimeError(f"Inexigibilidade: commit não devolveu id ({str(saved)[:200]})")
    out["licitacao_id"] = licitacao_id
    out["committed"] = True

    graph = rest.get("graph", f"processo/licitatorio/inexigibilidade/{licitacao_id}")
    out["movimento_id"] = graph.get("id")

    # 7. documentos exigidos (na UI eram 9 ciclos de Relacionar → modal → Confirmar)
    for code in documentos:
        doc = _buscar(rest, f"doc[{code}]", "documentohabilitacao", code)
        rest.post(
            f"merge[{code}]", "processo/licitatorio/inexigibilidade/documentoExigido/merge",
            {"parent": licitacao_id, "values": [doc]},
        )
        out["documentos"] += 1

    # 8. participante credenciado (pelo CNPJ/CPF do credor)
    part_task = rest.post(
        "draft_part", "licitacao-credenciamento-participante/participantes/draft", {}
    )["draftTaskId"]
    part_pojo = {
        "id": None, "version": None, "_dataAtivacao": None, "_dataAtivacao_fmt": "-",
        "_motivo": None, "_entityClass": None, "inativo": "N",
        "licitacaoId": licitacao_id, "draftTaskId": part_task, "envelopeAbertura": None,
        "desc": "Ativo", "denominacaoInativo": "Ativo", "inativoLabel": None,
        "opcaoInativo": "Desativar",
    }
    fornecedor = _do_select(rest, "fornecedor", "fornecedor", documento_credor, campo="codigo")
    prow_tpl = template(recs, "POST", "licitacao-credenciamento-participante/participantes/draft-update")
    prow = copy.deepcopy(prow_tpl["registers"][0])
    prow.update({
        "pojo": part_pojo, "credorFornecedor": fornecedor,
        "uniqueID": str(uuid.uuid4()), "isInserting": True, "editing": True, "dirty": True,
    })
    rest.post(
        "participante_row", "licitacao-credenciamento-participante/participantes/draft-update",
        {"draftTaskId": part_task, "registers": [prow]},
    )
    rest.post("participante_save", "licitacao-credenciamento-participante/save", part_pojo)

    # 9. textos (upload multipart + save por texto)
    texto_tpl = template(recs, "POST", "processo/licitatorio/inexigibilidade/textos/save")
    for code, nome, path in textos:
        file_id = upload_arquivo(client, path)
        pasta = _do_select(rest, f"pasta[{code}]", "textopasta", code)
        body = copy.deepcopy(texto_tpl)
        body["texto"]["textoPasta"] = pasta
        body["texto"]["anexo"]["nome"] = nome
        body["idMovimento"] = out["movimento_id"]
        body["anexoPublicacao"] = {"codeSessionFile": file_id}
        rest.post(f"texto[{code}]", "processo/licitatorio/inexigibilidade/textos/save", body)
        out["textos"] += 1
        # Guarda o id do upload: é a prova de que o arquivo foi anexado. Enquanto o
        # upload ia sem o `file_part`, o texto era criado e o arquivo sumia calado.
        out["anexos"].append({"code": code, "nome": nome,
                              "arquivo": str(path), "file_id": file_id})

    # 10. configuração 04.01 (categoria do processo)
    _set_configuracao(rest, licitacao_id, config_categoria)
    return out


_CONFIG_CATEGORIA_CODE = "com.publica.compras.parametro.licitacao.ParamLicitacaoCategoriaProcessoPNCP"


def _set_configuracao(rest: Rest, licitacao_id, categoria_codigo: str) -> None:
    """Seta o parâmetro 04.01 "Categoria do processo" na árvore de Configurações.

    Na UI isso era: abrir a árvore de 39 linhas (que chega por XHR e demora), achar a
    linha 04.01, clicar no lápis, abrir a lupa, escolher o código e confirmar. Via HTTP
    é ler a árvore, achar o nó pelo `code` da classe de parâmetro e devolvê-la inteira.
    """
    body = copy.deepcopy(template(_trace(), "POST", "processo/licitatorio/inexigibilidade/configuracao/listAll"))
    body["paramTable"] = True
    body["idHeadParentAsLong"] = licitacao_id
    # ⚠️ O filtro real é o `searchBean.parent`, não o `idHeadParentAsLong`. Deixá-lo com
    # o id que veio do trace (10883) faz a árvore voltar com UMA linha e nenhum code —
    # o erro saía como "nó 04.01 não encontrado", parecendo parâmetro renomeado.
    # Verificado trocando só esse id: com o do trace, 1 linha; com o do processo, 18.
    parent = ((body.get("searchBean") or {}).get("searchProperties") or {}).get("parent")
    if parent is not None:
        parent["value"] = licitacao_id
    tree = rest.post("config_listAll", "processo/licitatorio/inexigibilidade/configuracao/listAll",
                     body).get("rows") or []

    # A árvore vem ACHATADA E ANINHADA ao mesmo tempo: o mesmo parâmetro aparece como
    # linha de topo E como filho dos seus pais ("Parâmetros/04 PNCP/04.01"). O servidor
    # só lê o valor da ocorrência de TOPO — preencher uma cópia aninhada faz o saveAll
    # estourar NullPointerException. Por isso procuramos primeiro no nível raiz.
    node = next((n for n in tree if n.get("code") == _CONFIG_CATEGORIA_CODE), None)
    if node is None:
        codes = [str(n.get("code") or "") for n in tree]
        pncp = [c for c in codes if "PNCP" in c] or codes[:5]
        raise RuntimeError(
            "Configurações: nó 04.01 (Categoria do processo) não encontrado — "
            f"{len(tree)} linhas no topo; codes vistos: {pncp}"
        )

    categoria = _buscar(rest, "tiporegistro", "tiporegistro", categoria_codigo,
                        grupo="CATEGORIA_PROCESSO_PNCP")
    node["valuePojo"]["valueCustomEntity"] = categoria
    node["valuePojo"]["value"] = categoria.get("codigoDenominacao") or categoria.get("desc")
    rest.post("config_saveAll", "processo/licitatorio/inexigibilidade/configuracao/saveAll",
              {"pojos": tree, "parent": licitacao_id})  # sem `parent` o servidor dá NPE


# ---------------------------------------------------------------------------
# Passo 3 — Liberar
# ---------------------------------------------------------------------------

def liberar_processo(
    client: EpublicaClient,
    *,
    numero: str,
    commit: bool = True,
    steps_log: list | None = None,
) -> dict:
    """Libera o Processo de Inexigibilidade de número `numero`.

    Args:
        client: cliente autenticado (Bearer) — ver `src.api.make_client`. Carrega
                o alias e o exercício da sessão.
        numero: Número do processo, já com o prefixo de teste se houver.
        commit: False monta tudo e para antes do POST /liberar (nada muda).

    Retorna {licitacao_id, movimento_id, status, liberado, ja_liberado, steps}.
    """
    rest = Rest(client, alias=client.alias, exercicio=client.exercicio, log=steps_log)
    out: dict = {
        "licitacao_id": None,
        "movimento_id": None,
        "status": None,
        "liberado": False,
        "ja_liberado": False,
        "steps": rest.log,
    }

    row = buscar_processo(rest, numero)
    if not row:
        raise RuntimeError(f"Processo {numero!r} não encontrado")
    licitacao_id = row["id"]
    out["licitacao_id"] = licitacao_id

    graph = rest.get("graph", f"processo/licitatorio/inexigibilidade/{licitacao_id}")
    out["movimento_id"] = graph.get("id")
    out["status"] = graph.get("labelStatusMovimento")

    # Idempotência: o servidor aceita reenviar o liberar (200 de novo), mas isso
    # custa ~35s e não muda nada — o estado já passou de "Não liberada".
    if out["status"] != STATUS_NAO_LIBERADA:
        out["ja_liberado"] = True
        return out

    if not commit:
        return out

    rest.post("liberar", "processo/licitatorio/inexigibilidade/liberar", graph)
    out["liberado"] = True
    return out


# ---------------------------------------------------------------------------
# Passo 4 — Homologação (publicar + envelopes + julgar + adjudicar)
# ---------------------------------------------------------------------------

def _norm_texto(t) -> str:
    """Só letras e dígitos, sem acento e em caixa alta — para comparar textos que
    fizeram round-trip pelo e-Publica, que devolve alguns caracteres trocados (o
    travessão do PDF volta como '?')."""
    base = unicodedata.normalize("NFD", str(t or ""))
    return "".join(c for c in base.upper() if c.isalnum())


def _valores_por_linha(itens, linhas) -> list:
    """Valor unitário (do PDF) de cada linha do grid da Proposta de preço.

    Na UI isso era o `_fill_unit_values`: abrir um modal por linha e casar o item pelo
    Complemento lido do innerText. Aqui:
      1. se a quantidade de linhas bate com a de itens, casa por ORDEM — o grid
         preserva a ordem em que os itens foram gerados;
      2. senão, casa pelo Complemento NORMALIZADO;
      3. senão, deixa None e o chamador falha com o texto da linha.
    """
    if len(itens or []) == len(linhas):
        return [_num(i["valor_unit"]) for i in itens]
    por_texto = {_norm_texto(i.get("complemento")): _num(i["valor_unit"]) for i in itens or []}
    return [por_texto.get(_norm_texto(l.get("complemento"))) for l in linhas]


def _form_pojo(rest: Rest, nome: str, resource: str, url: str, licitacao_id,
               extra: dict | None = None) -> dict:
    """Pojo VIVO de um movimento, pedido ao próprio servidor.

    `POST {resource}/form {"mode":"EDIT","values":{"url":…,"parentId":licitacaoId}}`
    devolve `{"pojo": …}` já escopado ao processo. É muito melhor que reaproveitar o
    corpo do trace: o pojo capturado carrega ids do processo ANTIGO em campos aninhados
    que não dá para achar por substituição — foi assim que um item de outra licitação
    chegou ao save e o servidor recusou com [RW-0004].
    """
    values = {"url": url, "parentId": licitacao_id, **(extra or {})}
    resp = rest.post(nome, f"{resource}/form", {"mode": "EDIT", "values": values})
    pojo = (resp or {}).get("pojo")
    if pojo is None:
        raise RuntimeError(f"{nome}: {resource}/form não devolveu pojo")
    return pojo


def homologar(
    client: EpublicaClient,
    *,
    numero: str,
    data: str,
    data_publicacao: str | None = None,
    texto_nome: str | None = None,
    itens: list[dict] | None = None,
    url_publicacao: str = "",
    tipo_veiculo: str = "9",
    veiculo: str = "10",
    commit: bool = True,
    steps_log: list | None = None,
) -> dict:
    """Publica, abre os dois envelopes, julga e adjudica/homologa — tudo via HTTP.

    Não é um wizard: são quatro movimentos independentes sobre o mesmo processo, cada um
    com o padrão `form` → `draft` → `merge` → `save`. O que na UI custava 8 datepickers
    com Tab, 7 navegações de menu e um grid raspado por regex (`_fill_unit_values`) vira
    a sequência abaixo.

      publicar  : publicacaoLicitacao/form -> select/texto + veículos -> save
      documento : abertura/envelope/documento/{form,documentos/draft,merge,save}
      preço     : abertura/envelope/preco/global/{form,draft,merge,draft-update,
                  atualizar-valor-global,save}
      julgar    : julgamento/automatico/{novo,resumo/draft,save}
      adjudicar : assistente/adjudicacao/{form,item/draft,item/merge,save}  (homologar=S)

    Idempotente: cada movimento é pulado se o `labelStatusMovimento` do processo já
    passou dele (Publicada → Abertura de Documento → Proposta de Preços → Julgado →
    Homologado).
    """
    rest = Rest(client, alias=client.alias, exercicio=client.exercicio, log=steps_log)
    recs = _trace()
    data_iso, data_br = to_iso(data), to_br(data)
    pub_iso = to_iso(data_publicacao or data)
    pub_br = to_br(data_publicacao or data)

    row = buscar_processo(rest, numero)
    if not row:
        raise RuntimeError(f"Processo {numero!r} não encontrado")
    lid = row["id"]
    graph = rest.get("graph", f"processo/licitatorio/inexigibilidade/{lid}")
    status = graph.get("labelStatusMovimento")
    out: dict = {"licitacao_id": lid, "status_inicial": status, "feito": [],
                 "steps": rest.log}

    ordem = ["Liberada", "Publicada", "Abertura de Documento", "Proposta de Preços",
             "Julgado", "Homologado"]
    def ja_passou(alvo: str) -> bool:
        try:
            return ordem.index(status) >= ordem.index(alvo)
        except ValueError:
            return False

    if not commit:
        return out

    # --- 1. Publicação -----------------------------------------------------
    if not ja_passou("Publicada"):
        # pojo VIVO do form (traz licitacaoId/movimentoId deste processo). O template do
        # trace serviria de forma, mas escoparia a lupa do texto na licitação capturada.
        pub = rest.post("pub_form", "publicacaoLicitacao/form",
                        {"parent": lid, "mode": "EDIT"})["pojo"]
        pub["data"], pub["data_fmt"] = pub_iso, pub_br
        textos = _select_listAll(rest, "texto", "select/texto", pub,
                                 "comprassecurepublicacaoLicitacaoView")
        pub["texto"] = next((t for t in textos if t.get("nome") == texto_nome), None)
        if pub["texto"] is None:
            raise RuntimeError(
                f"Publicação: texto {texto_nome!r} não encontrado entre os "
                f"{len(textos)} textos do processo {numero}"
            )
        pub["tipoVeiculoComunicacao"] = _buscar(
            rest, "tipo_veiculo", "veiculocomunicacaotipo", tipo_veiculo)
        pub["veiculo"] = _buscar(rest, "veiculo", "veiculocomunicacao", veiculo)
        pub["url"] = url_publicacao
        rest.post("publicar", "publicacaoLicitacao/save", pub)
        out["feito"].append("publicar")
        # `desc` é o rótulo pronto do e-Publica ("9 - Internet"): o código sozinho não
        # diz nada a quem lê o log.
        out["publicacao"] = {
            "data": pub_br, "texto": texto_nome,
            "tipo": pub["tipoVeiculoComunicacao"].get("desc", tipo_veiculo),
            "veiculo": pub["veiculo"].get("desc", veiculo),
        }

    # --- 2. Envelope: Documento -------------------------------------------
    doc_pojo = _form_pojo(rest, "doc_form", "abertura/envelope/documento",
                          "comprassecureaberturaenvelopedocumentoView", lid)
    doc_pojo["data"], doc_pojo["data_fmt"] = data_iso, data_br
    doc_pojo["habilitado"] = "SIM"
    participantes = _select_listAll(rest, "participante", "participante", doc_pojo,
                                     "comprassecureaberturaenvelopedocumentoView")
    if not participantes:
        raise RuntimeError(f"Nenhum participante credenciado em {numero}")
    participante = participantes[0]
    if not ja_passou("Abertura de Documento"):
        doc_pojo["licitacaoParticipante"] = participante
        draft = rest.post("doc_draft", "abertura/envelope/documento/documentos/draft",
                          {"cargaInicial": True, "jsonParent": json.dumps(doc_pojo)})
        doc_pojo["draftTaskId"] = draft["draftTaskId"]
        habilitacao = _exigir_linhas(
            "Documentos de habilitação",
            _select_listAll(rest, "habilitacao", "fornecedor/habilitacao", doc_pojo,
                            "comprassecureaberturaenvelopedocumentoView"),
            f"o credor de {numero} não tem documentos de habilitação cadastrados")
        rest.post("doc_merge", "abertura/envelope/documento/documentos/merge", {
            "webDraftPojo": draft, "jsonParent": json.dumps(doc_pojo), "values": habilitacao,
        })
        rest.post("doc_save", "abertura/envelope/documento/save", doc_pojo)
        out["feito"].append("documento")

    # --- 3. Envelope: Proposta de preço ------------------------------------
    if not ja_passou("Proposta de Preços"):
        preco = _form_pojo(rest, "preco_form", "abertura/envelope/preco/global",
                           "comprassecureaberturaenvelopeprecoglobalView", lid)
        preco["data"], preco["data_fmt"] = data_iso, data_br
        preco["habilitado"] = "SIM"
        preco["licitacaoParticipante"] = participante
        draft = rest.post("preco_draft", "abertura/envelope/preco/global/draft-global/draft",
                          {"cargaInicial": True, "jsonParent": json.dumps(preco)})
        preco["valoresDraftTaskId"] = draft["draftTaskId"]
        itens_lic = _exigir_linhas(
            "Itens da proposta de preço",
            _select_listAll(rest, "itens", "licitacao/item", preco,
                            "comprassecureaberturaenvelopeprecoglobalView"),
            f"o processo {numero} não tem itens gerados")
        rest.post("preco_merge", "abertura/envelope/preco/global/draft-global/merge", {
            "webDraftPojo": draft, "jsonParent": json.dumps(preco), "values": itens_lic,
        })
        # Valores unitários: o que a UI fazia abrindo um modal por linha do grid e
        # raspando o Complemento por regex. A LINHA VIVA é o registro que volta ao
        # servidor — nunca a do trace, que carrega o `idItem` do processo capturado.
        upd_tpl = template(recs, "POST", "abertura/envelope/preco/global/draft-global/draft-update")
        linhas = (rest.post("preco_rows", "abertura/envelope/preco/global/draft-global/listAll",
                            _template_com_draft(recs,
                                                "abertura/envelope/preco/global/draft-global/listAll",
                                                draft, preco)) or {}).get("rows") or []
        valores = _valores_por_linha(itens, linhas)
        for n, (linha, valor) in enumerate(zip(linhas, valores), 1):
            reg = copy.deepcopy(linha)
            estimado = valor or reg.get("valorEstimado") or reg.get("valorUnitario")
            if estimado is None:
                raise RuntimeError(
                    f"Proposta de preço: sem valor unitário para {reg.get('complemento')!r}"
                )
            reg["valorUnitario"] = estimado
            reg["valorTotal"] = (estimado or 0) * (reg.get("quantidade") or 1)
            reg["editing"] = True
            rest.post(f"preco_row[{n}]",
                      "abertura/envelope/preco/global/draft-global/draft-update",
                      {"draftTaskId": draft["draftTaskId"], "registers": [reg],
                       "size": 1, "operationFields": upd_tpl.get("operationFields"),
                       "pojoDraftIdProperty": upd_tpl.get("pojoDraftIdProperty")})
        total = rest.post("valor_global",
                          "abertura/envelope/preco/global/draft-global/atualizar-valor-global",
                          preco)
        preco["valor"] = (total or {}).get("valorTotal")
        rest.post("preco_save", "abertura/envelope/preco/global/save", preco)
        out["feito"].append("preco")

    # --- 4. Julgamento ------------------------------------------------------
    if not ja_passou("Julgado"):
        julg = rest.get("julg_novo", "julgamento/automatico/novo", params={"parentId": lid})
        # o rascunho do resumo é montado com o pojo AINDA sem data (como no SPA);
        # a data entra só no save
        resumo = rest.post("julg_draft", "julgamento/automatico/resumo/draft",
                           {"cargaInicial": True, "jsonParent": json.dumps(julg)})
        julg["data"] = data_iso
        julg["resumoDraftTaskId"] = resumo["draftTaskId"]
        rest.post("julgar", "julgamento/automatico/save", julg)
        out["feito"].append("julgar")

    # --- 5. Adjudicação + homologação --------------------------------------
    if not ja_passou("Homologado"):
        adj = _form_pojo(rest, "adj_form", "assistente/adjudicacao",
                         "comprassecureassistenteadjudicacaoView", lid,
                         extra={"viewMode": "FORM_INCLUSAO_EDICAO"})
        adj["data"], adj["data_fmt"] = data_iso, data_br
        adj["dataHomologacao"] = data_iso
        adj["homologar"] = "S"
        desb = rest.post("adj_desb_draft", "assistente/adjudicacao/desbloqueio/draft",
                         {"cargaInicial": True, "jsonParent": json.dumps(adj)})
        itens_draft = rest.post("adj_item_draft", "assistente/adjudicacao/item/draft",
                                {"cargaInicial": True, "jsonParent": json.dumps(adj)})
        adj["draftTaskIdDesbloqueios"] = desb["draftTaskId"]
        adj["draftTaskIdItens"] = itens_draft["draftTaskId"]
        itens_adj = _exigir_linhas(
            "Itens da adjudicação",
            _select_listAll(rest, "adj_itens", "compraItem", adj,
                            "comprassecureassistenteadjudicacaoView"),
            f"o processo {numero} não tem itens julgados")
        rest.post("adj_merge", "assistente/adjudicacao/item/merge", {
            "webDraftPojo": itens_draft, "jsonParent": json.dumps(adj), "values": itens_adj,
        })
        rest.post("adjudicar", "assistente/adjudicacao/save", adj)
        out["feito"].append("adjudicar")

    return out


def _linhas_de(rest: Rest, nome: str, resource: str, parent) -> list:
    """Linhas de uma grid filha (contratos do processo, textos/publicações do contrato).

    É a base da idempotência: no caminho Playwright cada uma dessas telas era conferida
    antes de agir ("Contrato já existe — pulando"). Sem isso, re-rodar o Passo 6 depois de
    uma falha tardia reenviava o `gera` e podia duplicar contrato, texto e publicação.
    """
    body = copy.deepcopy(template(_trace(), "POST", f"{resource}/listAll"))
    body["idHeadParentAsLong"] = parent
    # ⚠️ O escopo REAL da consulta não é o `idHeadParentAsLong`: é o filtro
    # `searchBean.searchProperties.parent.value`, que o template traz preso ao registro
    # CAPTURADO. Trocar só o primeiro devolvia sempre os filhos do processo do trace —
    # e como esta função é a base da idempotência, TODO processo parecia já ter contrato,
    # texto e publicação. Resultado: o Passo 5 pulava a criação e "completava" o contrato
    # do trace. Mesmo padrão das lupas: o escopo mora no corpo, não no id de topo.
    prop = ((body.get("searchBean") or {}).get("searchProperties") or {}).get("parent")
    if isinstance(prop, dict) and "value" in prop:
        prop["value"] = parent
    resp = rest.post(nome, f"{resource}/listAll", body) or {}
    return [r for r in (resp.get("rows") or []) if r.get("id") is not None]


def _exigir_linhas(nome: str, linhas: list, contexto: str) -> list:
    """Falha alto quando uma lupa devolve zero linhas.

    O caminho Playwright levantava erro quando um "Relacionar" não selecionava nada
    ("Relacionar: nenhuma linha selecionada"). Mandar uma lista vazia ao `/merge` grava o
    conjunto vazio sem reclamar — o contrato sai sem itens ou sem documentos de
    habilitação, e isso só aparece na conferência manual ou lá no empenho.
    """
    if not linhas:
        raise RuntimeError(f"{nome}: nenhuma linha retornada — {contexto}")
    return linhas


def _select_listAll(rest: Rest, nome: str, resource: str, pojo: dict,
                    path: str | None = None) -> list:
    """listAll de uma lupa ESCOPADA pelo formulário atual (participante, itens, docs de
    habilitação). O escopo não vai em `idHeadParentAsLong`: vai serializado dentro de
    `selectBean.beanText` e `selectBean.searchParams.formPojo`. Reaproveitar o template
    sem trocar isso devolve as linhas do processo que foi CAPTURADO — foi como um
    participante de outra licitação chegou ao save e o servidor recusou com [RW-0004].
    """
    body = _select_template(resource, path)
    sb = body.setdefault("selectBean", {})
    sb["beanText"] = json.dumps(pojo)
    try:
        params = json.loads(sb.get("searchParams") or "{}")
    except json.JSONDecodeError:
        params = {}
    params["formPojo"] = json.dumps(pojo)
    sb["searchParams"] = json.dumps(params)
    return (rest.post(nome, f"{resource}/listAll", body) or {}).get("rows") or []


def _select_template(resource: str, path: str | None) -> dict:
    """Template de listAll de lupa, escolhido pelo `selectBean.currentPath` da tela."""
    for body, _resp in _trace_pairs(resource):
        if path and (body.get("selectBean") or {}).get("currentPath") != path:
            continue
        return copy.deepcopy(body)
    raise LookupError(f"{resource}/listAll: sem template no trace para a tela {path!r}")


def _template_com_draft(recs, resource, draft, pojo) -> dict:
    """Template de listAll de grid em rascunho: troca o draftPojo/jsonParent do trace
    pelos desta execução (as grids em rascunho não têm id — o servidor localiza os dados
    pelo par draftTaskId + pojo pai)."""
    body = copy.deepcopy(template(recs, "POST", resource))
    params = body.setdefault("params", {})
    params["draftPojo"] = json.dumps(draft)
    params["jsonParent"] = json.dumps(pojo)
    return body


# ---------------------------------------------------------------------------
# Passo 5 — Contratação
# ---------------------------------------------------------------------------

_TIPO_RESPONSAVEL = {
    "Responsável jurídico": ("RESPONSAVEL_JURIDICO", "advogado", "advogado"),
    "Gestor": ("GESTOR", "pessoa", "pessoa/fisica"),
    "Fiscal": ("FISCAL", "pessoa", "pessoa/fisica"),
}


def criar_contrato(
    client: EpublicaClient,
    *,
    processo_numero: str,
    contrato_numero: str,
    documento_credor: str,
    emissao: str,
    assinatura: str,
    publicacao: str,
    inicio_vigencia: str,
    fim_vigencia: str,
    despesas,
    valor_total,
    responsaveis: list[dict],
    num_parcelas: int = 1,
    texto_nome: str | None = None,
    texto_pdf=None,
    texto_pasta: str = "03.01",
    url_publicacao: str = "",
    tipo_veiculo: str = "9",
    veiculo: str = "10",
    commit: bool = False,
    steps_log: list | None = None,
) -> dict:
    """Gera o contrato do processo homologado, anexa o Texto e publica — via HTTP.

    O wizard de 5 etapas (Contrato · Execução/Entrega · Itens · Despesa · Programação
    Financeira) é, no backend, UM pojo com cinco grids em rascunho. O `novo/contrato/
    licitacao?parentId=` já devolve o pojo com a licitação vinculada, então os campos
    fixos da Etapa 2 (forma de pagamento, tipo de envio, entrega…) vêm prontos do
    servidor — é exatamente a etapa cujo LAYOUT mudou na v3.27 e quebrou o caminho
    Playwright.

      1  GET  contrato/movimento/novo/contrato/licitacao?parentId={licitacaoId}
      2  POST {subcontratadas,itens,despesas,documentos,parcelas}/draft  -> taskIds
      3  fornecedor/listAll + fornecedor/habilitacao/listAll -> documentos/merge
      4  por responsável: movimentoresponsaveis/form/form -> lupa -> PUT form/validate
      5  compraItem/listAll -> itens/merge
      6  despesa/listAll -> onSelectDespesa -> despesas/draft-update
      7  parcelas/draft-update  (1 linha por parcela, vencimento = fim de vigência)
      8  POST contrato/movimento/gera   -> 409 CONFIRM -> reenvio confirmado -> id
      9  upload + contrato/movimento/textos/save
     10  publicacao-contrato/save
    """
    rest = Rest(client, alias=client.alias, exercicio=client.exercicio, log=steps_log)
    recs = _trace()
    out: dict = {"contrato_id": None, "movimento_id": None, "numero": contrato_numero,
                 "committed": False, "ja_existia": False, "steps": rest.log}

    row = buscar_processo(rest, processo_numero)
    if not row:
        raise RuntimeError(f"Processo {processo_numero!r} não encontrado")
    lid = row["id"]

    # Idempotência: se o processo já tem contrato, não gera outro — segue para o Texto e a
    # Publicação, que podem ter ficado pendentes de um run interrompido.
    existentes = _linhas_de(rest, "contratos", "processo/licitatorio/contrato", lid)
    if existentes:
        out["contrato_id"] = existentes[0].get("id")
        out["ja_existia"] = True
        # O movimento é o parent do Texto e da Publicação. Sem buscá-lo aqui, este ramo
        # entrava no `_completar_contrato` com `movimento_id=None` — antes isso passava
        # despercebido porque a checagem de "já existe" respondia sempre "sim".
        mov = rest.get("contrato", f"contrato/movimento/{out['contrato_id']}")
        out["movimento_id"] = mov.get("id")
        return _completar_contrato(
            rest, client, out, publicacao=publicacao,
            texto_nome=texto_nome, texto_pdf=texto_pdf, texto_pasta=texto_pasta,
            url_publicacao=url_publicacao, tipo_veiculo=tipo_veiculo, veiculo=veiculo,
        )

    pojo = rest.get("novo", "contrato/movimento/novo/contrato/licitacao",
                    params={"parentId": lid})
    pojo["numero"] = contrato_numero
    pojo["emissao"] = to_iso(emissao)
    pojo["assinatura"] = to_iso(assinatura)
    pojo["inicioVigencia"] = to_iso(inicio_vigencia)
    pojo["vencimento"] = to_iso(fim_vigencia)
    pojo["permiteSubcontratacao"] = "N"
    pojo["fornecedor"] = _do_select(rest, "fornecedor", "fornecedor",
                                    documento_credor, campo="codigo")

    # Etapa 2 (Execução/Entrega): campos fixos do modelo, direto do trace. É a etapa
    # cujos LABELS mudaram na v3.27 — aqui são chaves de JSON, imunes a rename.
    gera_tpl = template(recs, "POST", "contrato/movimento/gera")
    for chave in ("formaPagamento", "condicaoPagamento", "tipoContrato", "formaEntrega",
                  "prazoEntrega", "localEntrega", "previsaoCessaoContratual",
                  "tipoControleSaldo", "formaExecucao", "regimeExecucao",
                  "formaContratacao"):
        if gera_tpl.get(chave) is not None:
            pojo[chave] = gera_tpl[chave]
    # Período de execução = período de VIGÊNCIA (é o que a aba Execução/Entrega mostra
    # como Início/Fim). O início vinha da assinatura: enquanto `inicio_vigencia` era
    # derivado dela, os dois valores coincidiam e o erro não aparecia — só surgiu quando
    # a vigência passou a poder ser informada à parte.
    pojo["inicioExecucao"] = to_iso(inicio_vigencia)
    pojo["vencimentoExecucao"] = to_iso(fim_vigencia)

    # 2. os cinco rascunhos de grid
    grids = {
        "subcontratadaTaskId": "subcontratadas",
        "itemTaskId": "itens",
        "despesaTaskId": "despesas",
        "documentoTaskId": "documentos",
        "parcelaTaskId": "parcelas",
    }
    drafts = {}
    for campo, grid in grids.items():
        drafts[grid] = rest.post(f"draft_{grid}", f"contrato/movimento/{grid}/draft", {})
        pojo[campo] = drafts[grid]["draftTaskId"]

    # 3. documentos de habilitação (era "Relacionar" + paginação 300 + checkAll)
    habilitacao = _exigir_linhas(
        "Documentos de habilitação do contrato",
        _select_listAll(rest, "habilitacao", "fornecedor/habilitacao", pojo,
                        "comprassecurecontratomovimentoCustom"),
        f"o credor {documento_credor} não tem documentos de habilitação")
    rest.post("doc_merge", "contrato/movimento/documentos/merge", {
        "webDraftPojo": drafts["documentos"], "jsonParent": json.dumps(pojo),
        "values": habilitacao,
    })

    # 4. responsáveis (era: Novo → select do tipo → lupa → data → Confirmar)
    pojo["responsaveis"] = []
    for n, resp in enumerate(responsaveis, 1):
        tipo_label = resp["tipo"]
        if tipo_label not in _TIPO_RESPONSAVEL:
            raise RuntimeError(f"Tipo de responsável desconhecido: {tipo_label!r}")
        tipo_enum, campo, recurso = _TIPO_RESPONSAVEL[tipo_label]
        rpojo = copy.deepcopy(template(recs, "PUT", "movimentoresponsaveis/form/validate")["pojo"])
        rpojo["tipo"] = tipo_enum
        rpojo["inicio"] = to_iso(inicio_vigencia)
        rpojo["advogado"] = None
        rpojo["pessoa"] = None
        rpojo[campo] = _buscar(rest, f"resp[{tipo_label}]", recurso, str(resp["codigo"]))
        validado = rest.put(f"resp_validate[{n}]", "contrato/movimentoresponsaveis/form/validate",
                            {"pojo": rpojo, "params": {"parentPojo": json.dumps(pojo)}})
        pojo["responsaveis"].append(validado)

    # 5. itens do processo
    itens = _exigir_linhas(
        "Itens do contrato",
        _select_listAll(rest, "itens", "compraItem", pojo,
                        "comprassecurecontratomovimentoCustom"),
        f"o processo {processo_numero} não tem itens adjudicados")
    rest.post("itens_merge", "contrato/movimento/itens/merge", {
        "webDraftPojo": drafts["itens"], "jsonParent": json.dumps(pojo), "values": itens,
    })

    # 6. despesas — a 1ª com o valor total, as demais com R$ 0,01 (ver _valores_despesas).
    # O `onSelectDespesa` é o handler de "escolheu na lupa": na tela ele dispara uma vez
    # por seleção, então vai dentro do laço.
    drow_tpl = copy.deepcopy(
        template(recs, "POST", "contrato/movimento/despesas/draft-update")["registers"][0])
    codigos = _despesas_lista(despesas)
    for n, (codigo, valor) in enumerate(
        zip(codigos, _valores_despesas(valor_total, len(codigos))), 1
    ):
        desp = _buscar_despesa(rest, f"despesa[{n}]", codigo)
        rest.post(f"onSelectDespesa[{n}]", "contrato/movimento/onSelectDespesa", desp)
        drow = copy.deepcopy(drow_tpl)
        drow.update({"pojo": pojo, "despesa": desp, "valor": valor,
                     "valor_fmt": None, "uniqueID": str(uuid.uuid4()), "dirty": True,
                     "editing": True, "isInserting": n > 1})
        rest.post(f"despesa_row[{n}]", "contrato/movimento/despesas/draft-update",
                  {"draftTaskId": drafts["despesas"]["draftTaskId"], "registers": [drow],
                   "operationFields": [], "pojoDraftIdProperty": "despesaTaskId"})

    # 7. programação financeira (vencimento da parcela = fim da vigência)
    valor_parcela = _num(valor_total) / max(1, num_parcelas)
    prow_tpl = template(recs, "POST", "contrato/movimento/parcelas/draft-update")["registers"][0]
    for n in range(1, max(1, num_parcelas) + 1):
        prow = copy.deepcopy(prow_tpl)
        prow.update({"numero": n, "valor": valor_parcela, "valor_fmt": None,
                     "data": to_iso(fim_vigencia), "data_fmt": None,
                     "uniqueID": str(uuid.uuid4()), "isInserting": True,
                     "editing": True, "dirty": True})
        rest.post(f"parcela[{n}]", "contrato/movimento/parcelas/draft-update",
                  {"draftTaskId": drafts["parcelas"]["draftTaskId"], "registers": [prow],
                   "operationFields": [], "pojoDraftIdProperty": "parcelaTaskId"})

    if not commit:
        return out

    # 8. gerar (dispara [RW-0004] de documentos vencidos — confirmado automaticamente)
    gerado = rest.post("gerar", "contrato/movimento/gera", pojo)
    contrato_id = ((gerado or {}).get("value") or {}).get("id")
    if not contrato_id:
        raise RuntimeError(f"Contrato: gera não devolveu id ({str(gerado)[:200]})")
    out["contrato_id"] = contrato_id
    out["committed"] = True

    mov = rest.get("contrato", f"contrato/movimento/{contrato_id}")
    out["movimento_id"] = mov.get("id")

    return _completar_contrato(
        rest, client, out, publicacao=publicacao, texto_nome=texto_nome,
        texto_pdf=texto_pdf, texto_pasta=texto_pasta, url_publicacao=url_publicacao,
        tipo_veiculo=tipo_veiculo, veiculo=veiculo,
    )


def _completar_contrato(rest: Rest, client: EpublicaClient, out: dict, *,
                        publicacao, texto_nome, texto_pdf, texto_pasta, url_publicacao,
                        tipo_veiculo, veiculo) -> dict:
    """Anexa o Texto (03.01) e publica o contrato — cada etapa com guarda própria.

    Separado do `criar_contrato` para poder rodar sozinho quando o contrato JÁ existe: um
    run interrompido entre o `gera` e a publicação deixava o contrato órfão, e re-rodar o
    Passo 6 não conseguia consertar (o `gera` batia em [RW-0003] e abortava o item).
    """
    contrato_id = out["contrato_id"]
    mov = rest.get("contrato", f"contrato/movimento/{contrato_id}")
    out["movimento_id"] = mov.get("id")

    # Texto (03.01)
    if texto_pdf:
        if _linhas_de(rest, "textos", "contrato/movimento/textos", out["movimento_id"]):
            out["texto"] = "ja_existia"
        else:
            file_id = upload_arquivo(client, texto_pdf)
            pasta = _do_select(rest, "pasta_contrato", "textopasta", texto_pasta)
            body = copy.deepcopy(template(_trace(), "POST", "contrato/movimento/textos/save"))
            body["texto"]["textoPasta"] = pasta
            body["texto"]["anexo"]["nome"] = texto_nome
            body["idMovimento"] = out["movimento_id"]
            body["anexoPublicacao"] = {"codeSessionFile": file_id}
            rest.post("texto", "contrato/movimento/textos/save", body)
            out["texto"] = "criado"
            out["anexos"] = [{"code": texto_pasta, "nome": texto_nome,
                              "arquivo": str(texto_pdf), "file_id": file_id}]

        # `publicacao` = publicacao_contrato: por padrão o selo gov.br mais recente do PDF
        # do contrato (quando ele passou a existir assinado por todas as partes), mas é
        # campo próprio e pode ser digitado. Não pode ser anterior à assinatura
        # ([CMP-0008]) nem futura ([RW-0004]).
        if _linhas_de(rest, "publicacoes", "publicacao-contrato", contrato_id):
            out["publicacao"] = "ja_existia"
            return out
        pub = rest.post("pub_form", "publicacao-contrato/form",
                        {"parent": contrato_id, "mode": "EDIT"})["pojo"]
        pub["data"] = to_iso(publicacao)
        pub["data_fmt"] = to_br(publicacao)
        textos_pub = _select_listAll(rest, "texto_pub", "select/texto", pub,
                                     "comprassecurepublicacao-contratoView")
        pub["texto"] = next((t for t in textos_pub if t.get("nome") == texto_nome),
                            textos_pub[0] if textos_pub else None)
        if pub["texto"] is None:
            raise RuntimeError(f"Publicação: texto {texto_nome!r} não encontrado no contrato")
        pub["tipo"] = _buscar(rest, "pub_tipo", "veiculocomunicacaotipo", tipo_veiculo)
        pub["veiculo"] = _buscar(rest, "pub_veiculo", "veiculocomunicacao", veiculo)
        pub["url"] = url_publicacao
        rest.post("publicar_contrato", "publicacao-contrato/save", pub)
        out["publicacao"] = "criada"
        out["publicacao_detalhe"] = {
            "data": to_br(publicacao), "texto": texto_nome,
            "tipo": pub["tipo"].get("desc", tipo_veiculo),
            "veiculo": pub["veiculo"].get("desc", veiculo),
        }
    return out
