"""Cadastro de credor/fornecedor e suas habilitações no e-Publica — 100% HTTP.

Módulo do Cadastro Multifinalitário (`multifi`), não do Compras. Mapeado no navegador
em 2026-08-22 e validado criando a pessoa 118874 / credor 55249 / habilitações
155641–155644; o que ficou aqui é só HTTP — o navegador serve apenas ao login.

Sequência (cada etapa é pulada se o artefato já existe):

  1  fornecedor/listAll        já existe credor com esse CNPJ? -> pula 2..4
  2  pessoa/listAll            já existe a pessoa? -> reusa
  3  pessoa/juridica/form -> /importar/ -> /save
  4  fornecedor/form -> /save
  5  fornecedor/habilitacao/listAll   o que o credor já tem (não duplica)
  6  documentohabilitacao/listAll     a linha do catálogo de cada código
  7  fornecedor/habilitacao/form -> /save   uma por documento novo
  8  fornecedor/habilitacao/anexo/listAll   a habilitação já tem arquivo?
  9  file-server/upload -> .../anexo/form -> /save   o PDF, um por habilitação

**O `importar/` é o pulo do gato**: mandando o pojo com o CNPJ (só dígitos), o próprio
e-Publica devolve razão social, natureza jurídica, abertura, CEP, endereço, cidade,
estado, telefone e e-mail vindos da Receita. Não extraímos nada disso de PDF — e é por
isso que o cartão CNPJ vir digitalizado não atrapalha o cadastro.

**O PDF entra um nível abaixo da habilitação.** A tela da habilitação só tem Documento,
Número, Emissão e Validade; o arquivo vive em Dados Complementares → Anexos, uma grid
filha (`fornecedor/habilitacao/anexo`). Então cada PDF da pasta CNDs é usado duas vezes:
como FONTE dos metadados (ver `src/extract_cnd.py`) e como ANEXO da habilitação.
"""
from __future__ import annotations

import copy
import re
from pathlib import Path

from src.api import EpublicaClient
from src.epublica_rest import Rest, load_trace, template, to_iso
from src.inex_api import upload_arquivo

TRACE_PATH = Path(__file__).resolve().parent.parent / "INEX" / "fornecedor_trace.jsonl"

# Buscas cujo molde veio deste fluxo; o resto reusa o trace do INEX (é lá que estão
# `documentohabilitacao/listAll` e `fornecedor/doSelect`).
INEX_TRACE_PATH = Path(__file__).resolve().parent.parent / "INEX" / "inex_trace.jsonl"


def _trace() -> list[dict]:
    return load_trace(TRACE_PATH)


def _trace_inex() -> list[dict]:
    return load_trace(INEX_TRACE_PATH)


def so_digitos(documento: str) -> str:
    return re.sub(r"\D", "", documento or "")


# ---------------------------------------------------------------------------
# Buscas
# ---------------------------------------------------------------------------

def _busca_simples(rest: Rest, nome: str, recurso: str, molde: list[dict], termo: str) -> list[dict]:
    body = copy.deepcopy(template(molde, "POST", f"{recurso}/listAll"))
    body["searchBean"]["searchProperties"]["simple"] = {"value": termo, "keyActive": "all"}
    return ((rest.post(nome, f"{recurso}/listAll", body) or {}).get("rows")) or []


def _casa_documento(row: dict, documento: str) -> bool:
    """A grid devolve o CPF/CNPJ em colunas que mudam de nome entre telas (e às vezes
    embrulhadas em HTML). Comparar SÓ DÍGITOS sobre a linha inteira evita depender do
    nome da coluna e da pontuação."""
    return so_digitos(documento) in so_digitos(str(row))


def buscar_fornecedor(rest: Rest, documento: str) -> dict | None:
    """Credor pelo CPF/CNPJ, ou None.

    Sem fallback para `rows[0]`: a busca simples casa por código e nome também, e pegar
    "a única linha que veio" faria as habilitações irem parar no credor errado. É a
    mesma regra do `buscar_processo` (src/inex_api.py)."""
    for row in _busca_simples(rest, "buscar_fornecedor", "fornecedor", _trace(), documento):
        if _casa_documento(row, documento):
            return row
    return None


def buscar_pessoa(rest: Rest, documento: str) -> dict | None:
    """Pessoa pelo CPF/CNPJ, ou None. Existe pessoa sem credor (alguém cadastrado por
    outro módulo), e criar uma segunda duplicaria o CNPJ na base."""
    for row in _busca_simples(rest, "buscar_pessoa", "pessoa", _trace(), documento):
        if _casa_documento(row, documento):
            return row
    return None


def listar_habilitacoes(rest: Rest, credor_id: int) -> list[dict]:
    """Habilitações já cadastradas no credor. O escopo real é
    `searchBean.searchProperties.parent.value` — o `idHeadParentAsLong` sozinho não
    filtra (mesma pegadinha anotada em `inex_api._linhas_de`)."""
    body = copy.deepcopy(template(_trace(), "POST", "fornecedor/habilitacao/listAll"))
    body["searchBean"]["searchProperties"]["parent"]["value"] = credor_id
    body["idHeadParentAsLong"] = credor_id
    return ((rest.post("habilitacoes", "fornecedor/habilitacao/listAll", body) or {}).get("rows")) or []


def listar_anexos(rest: Rest, habilitacao_id: int) -> list[dict]:
    """Arquivos já anexados a uma habilitação (Dados Complementares → Anexos)."""
    body = copy.deepcopy(template(_trace(), "POST", "fornecedor/habilitacao/anexo/listAll"))
    body["searchBean"]["searchProperties"]["parent"]["value"] = habilitacao_id
    body["idHeadParentAsLong"] = habilitacao_id
    return ((rest.post(f"anexos[{habilitacao_id}]", "fornecedor/habilitacao/anexo/listAll",
                       body) or {}).get("rows")) or []


def codigo_da_habilitacao(row: dict) -> str | None:
    """O código do documento (90349…) de uma linha da grid de habilitações."""
    doc = row.get("documentoHabilitacao") or {}
    if doc.get("codigo"):
        return str(doc["codigo"])
    # a grid às vezes entrega só a denominação ("90349 - CERTIDÃO …")
    achado = re.search(r"\b(9\d{4})\b", str(row))
    return achado.group(1) if achado else None


def catalogo_documento(rest: Rest, codigo: str) -> dict:
    """A linha do catálogo `documentohabilitacao` do código (90349, 90375…). É ela
    INTEIRA que vai no campo `documentoHabilitacao` do save — não só o id."""
    body = copy.deepcopy(template(_trace_inex(), "POST", "documentohabilitacao/listAll", occurrence=1))
    body["searchBean"]["searchProperties"]["simple"] = {"value": codigo, "keyActive": "all"}
    rows = ((rest.post(f"doc[{codigo}]", "documentohabilitacao/listAll", body) or {}).get("rows")) or []
    exato = [r for r in rows if str(r.get("codigo")) == str(codigo)]
    if not exato:
        raise RuntimeError(f"documento de habilitação {codigo} não existe no catálogo")
    return exato[0]


# ---------------------------------------------------------------------------
# Criação
# ---------------------------------------------------------------------------

def _id_de(salvo, nome: str) -> int:
    """O `save` devolve {'value': {...}}; sem id significa que nada foi gravado."""
    valor = (salvo or {}).get("value") or {}
    if not valor.get("id"):
        raise RuntimeError(f"{nome}: o save não devolveu id — {str(salvo)[:200]}")
    return valor["id"]


def criar_pessoa_juridica(rest: Rest, cnpj: str) -> dict:
    """Cria a pessoa jurídica a partir do CNPJ e devolve a linha salva.

    Os dados cadastrais NÃO são montados aqui: o `importar/` devolve o pojo já
    preenchido pela Receita, e é ele que vai inteiro para o `save`."""
    pojo = rest.post("pessoa_form", "pessoa/juridica/form", {"mode": "EDIT"})["pojo"]
    pojo["cnpj"] = so_digitos(cnpj)
    pojo = rest.post("pessoa_importar", "pessoa/juridica/importar/", pojo)
    pojo = pojo.get("pojo", pojo) if isinstance(pojo, dict) else pojo
    if not pojo.get("nome"):
        raise RuntimeError(
            f"a consulta do CNPJ {cnpj} não devolveu razão social — confira o CNPJ "
            f"(a Receita pode estar fora do ar)"
        )
    salvo = rest.post("pessoa_save", "pessoa/juridica/save", pojo)
    return (salvo or {}).get("value") or {}


def criar_fornecedor(rest: Rest, pessoa: dict) -> int:
    """Cria o credor apontando para a pessoa e devolve o id."""
    pojo = rest.post("fornecedor_form", "fornecedor/form", {"mode": "EDIT"})["pojo"]
    pojo["pessoa"] = pessoa
    return _id_de(rest.post("fornecedor_save", "fornecedor/save", pojo), "fornecedor")


def criar_habilitacao(rest: Rest, credor_id: int, codigo: str, numero: str,
                      emissao: str, validade: str | None) -> int:
    """Uma linha de habilitação. Datas em ISO — a tela mostra dd/mm/aaaa, mas o corpo
    do save vai `2026-07-22`."""
    pojo = rest.post(f"hab_form[{codigo}]", "fornecedor/habilitacao/form",
                     {"parent": credor_id, "mode": "EDIT"})["pojo"]
    pojo["idFornecedor"] = credor_id
    pojo["numero"] = numero
    pojo["dataEmissao"] = to_iso(emissao)
    pojo["dataValidade"] = to_iso(validade) if validade else None
    pojo["documentoHabilitacao"] = catalogo_documento(rest, codigo)
    return _id_de(rest.post(f"hab_save[{codigo}]", "fornecedor/habilitacao/save", pojo),
                  f"habilitação {codigo}")


def criar_anexo(client: EpublicaClient, rest: Rest, habilitacao_id: int, arquivo: Path) -> int:
    """Anexa o PDF à habilitação (é aqui que o arquivo entra no e-Publica — a tela da
    habilitação em si só tem os metadados).

    O upload vai antes, no file-server, e devolve um `codeSessionFile`; o save só amarra
    esse id ao registro. Sem o id, o anexo é criado VAZIO e ninguém percebe — por isso
    `upload_arquivo` estoura quando o file-server não devolve o código."""
    file_id = upload_arquivo(client, arquivo)
    pojo = rest.post(f"anexo_form[{habilitacao_id}]", "fornecedor/habilitacao/anexo/form",
                     {"parent": habilitacao_id, "mode": "EDIT"})["pojo"]
    pojo["idFornecedorHabilitacao"] = habilitacao_id
    # `anexo.nome` é obrigatório no schema do formly; o resto do objeto é o formato que
    # o `.../textos/save` do INEX já usa.
    pojo["anexo"] = {
        "id": None, "version": None, "_dataAtivacao": None, "_dataAtivacao_fmt": "-",
        "_motivo": None, "_entityClass": None, "inativo": "N",
        "nome": arquivo.stem, "observacao": None, "arquivo": None, "extensao": None,
        "tamanho": None, "codeSessionFile": file_id, "formattedName": "",
        "desc": "Ativo", "denominacaoInativo": "Ativo", "inativoLabel": None,
        "opcaoInativo": "Desativar",
    }
    return _id_de(rest.post(f"anexo_save[{habilitacao_id}]",
                            "fornecedor/habilitacao/anexo/save", pojo), "anexo")


# ---------------------------------------------------------------------------
# Orquestração
# ---------------------------------------------------------------------------

def cadastrar_fornecedor(client: EpublicaClient, *, documento: str, habilitacoes) -> dict:
    """Garante credor + habilitações para `documento`, sem duplicar nada.

    `habilitacoes`: lista de `src.extract_cnd.Habilitacao` já extraídas (só as `ok`
    entram; quem tem `erro` é problema do chamador reportar).

    Devolve o que foi feito, para o passo logar: ids e listas de criados/pulados.
    """
    rest = Rest(client, alias=client.alias, exercicio=client.exercicio)
    out: dict = {"pessoa": None, "credor": None, "nome": None, "criou_credor": False,
                 "criadas": [], "ja_existiam": [],
                 "anexados": [], "anexos_ja_existiam": [], "steps": rest.log}

    credor = buscar_fornecedor(rest, documento)
    if credor:
        # `id` é o que o save da habilitação usa em `idFornecedor`; `codigo` coincide
        # nas linhas vistas, mas serve só de reserva se a grid mudar de colunas.
        credor_id = credor.get("id") or credor.get("codigo")
        if not credor_id:
            raise RuntimeError(f"credor de {documento} veio sem id: {str(credor)[:200]}")
        out["credor"] = credor_id
        out["nome"] = (credor.get("pessoa") or {}).get("nome") or credor.get("desc")
    else:
        pessoa = buscar_pessoa(rest, documento)
        if pessoa is None:
            pessoa = criar_pessoa_juridica(rest, documento)
            out["pessoa"] = {"id": pessoa.get("id"), "nome": pessoa.get("nome"), "criada": True}
        else:
            out["pessoa"] = {"id": pessoa.get("id"), "nome": pessoa.get("nome"), "criada": False}
        out["credor"] = criar_fornecedor(rest, pessoa)
        out["nome"] = pessoa.get("nome")
        out["criou_credor"] = True

    # Idempotência por CÓDIGO do documento: renovar certidão vencida é outra decisão
    # (o e-Publica aceita duas linhas do mesmo tipo), então aqui só não duplicamos o
    # que já está lá.
    existentes = {c: row["id"] for row in listar_habilitacoes(rest, out["credor"])
                  if (c := codigo_da_habilitacao(row))}

    for h in habilitacoes:
        if not h.ok:
            continue
        hid = existentes.get(h.codigo)
        if hid:
            out["ja_existiam"].append(h.codigo)
        else:
            hid = criar_habilitacao(rest, out["credor"], h.codigo, h.numero, h.emissao, h.validade)
            out["criadas"].append({"codigo": h.codigo, "id": hid})

        # O anexo é conferido mesmo quando a habilitação já existia: ela pode ter sido
        # cadastrada à mão, sem o PDF. Um anexo por habilitação basta — havendo
        # qualquer um, não subimos de novo (o servidor aceitaria duplicata calado).
        if listar_anexos(rest, hid):
            out["anexos_ja_existiam"].append(h.codigo)
        elif h.arquivo:
            criar_anexo(client, rest, hid, h.arquivo)
            out["anexados"].append({"codigo": h.codigo, "arquivo": h.arquivo.name})
    return out
