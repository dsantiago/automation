"""Passo 5 — Contratação: gera o contrato do processo homologado, anexa o Texto
(03.01) e publica.

MIGRADO PARA HTTP — ver `src/inex_api.py::criar_contrato`. O wizard de 5 etapas
(Contrato · Execução/Entrega · Itens · Despesa · Programação Financeira) é, no backend,
UM pojo com cinco grids em rascunho.

O que sumiu: os 12 datepickers que só commitavam com Tab, as 6 lupas, o `_relacionar_todos`
(paginação 300 + checkbox-mestre), o upload por file-chooser e as 35 linhas de
`_ensure_no_modal` caçando modal zumbi que vazava do Passo 4 — o SPA é hash-route e não
recarregava o DOM entre passos. Nada disso existe em HTTP.

E foi a **Etapa Execução/Entrega** deste wizard que a v3.27.00 rearranjou (o label "Tipo"
migrou de `tipoContrato` para `formaEntrega`), quebrando o caminho Playwright. Aqui os
campos são chaves de JSON e vêm prontas do `novo/contrato/licitacao` — imunes a rename.

Regras de negócio preservadas:
- Número = `{test_prefix}{numero_do_PDF}{contrato_sufixo}` (o prefixo evita [RW-0003]).
- Vencimento da parcela = fim da vigência (fixo).
- Data da publicação = a data de assinatura, ou seja, o selo gov.br MAIS RECENTE do PDF
  do contrato (são dois: o do fornecedor e a contra-assinatura da FCI). Satisfaz
  [CMP-0008] (não é anterior à assinatura) e [RW-0004] (o selo é sempre passado).
- Nome do texto NÃO leva o test_prefix (é escopado ao contrato).
"""
from src.epublica_rest import to_iso
from src.extract_inex import find_contrato_pdf, process_contrato
from src.inex_api import criar_contrato
from src.session import console, get_data_contrato, get_data_inex, get_vigencia

# inex.py pergunta `num_parcelas` (IntPrompt, default 1) antes de rodar este passo.
ASK_PARCELAS = True


# (campo do contrato, campo da INEX, como o ato se chama na mensagem)
_PARES = (
    ("emissao", "emissao_inex", "emissão"),
    ("assinatura", "assinatura_inex", "assinatura"),
    ("publicacao", "publicacao_inex", "publicação"),
)


def _alerta_datas(data, cfg, dates, contrato_datas, contrato_pdf) -> None:
    """Avisa quando algum ato da INEX cai DEPOIS do mesmo ato no contrato.

    O contrato é filho do processo: nenhum ato dele deveria anteceder o ato equivalente
    da INEX. As duas metades vêm de selos gov.br DIFERENTES (o do PDF do INEX e o mais
    recente do PDF do contrato) e nada garante a ordem entre eles. Caso real: as INEX
    045–048/2026, com a INEX assinada em 21/06 e o contrato contra-assinado em 09/06 —
    doze dias ANTES.

    Confere os TRÊS pares, um alerta por inversão. Antes só olhava a publicação, então um
    run com as três datas da INEX à frente das três do contrato reclamava de uma só.

    É só ALERTA, não bloqueio: quem valida de verdade é o e-Publica, e a correção
    (refazer o ato, ou informar a data à mão) é decisão de quem opera.
    """
    for campo_contrato, campo_inex, ato in _PARES:
        d_inex = get_data_inex(campo_inex, data, cfg, dates)
        d_contrato = contrato_datas[campo_contrato]
        if to_iso(d_inex) <= to_iso(d_contrato):
            continue
        console.print(
            f"  [bold yellow]⚠ ATENÇÃO — a {ato} da INEX está posterior à data "
            f"de {ato} do contrato[/bold yellow]\n"
            f"  [yellow]    INEX {data['numero_inex']}: {ato} em {d_inex} "
            f"(selo do PDF do INEX)\n"
            f"    Contrato: {ato} em {d_contrato} "
            f"(selo mais recente de {contrato_pdf.name})[/yellow]"
        )


def process_one(page, data, cfg, dates, *, client) -> str:  # noqa: ARG001 — page: assinatura comum do runner
    contrato_pdf = find_contrato_pdf(data["folder"])
    if not contrato_pdf:
        raise RuntimeError(f"Contrato: nenhum '03.01 *.pdf' em {data['folder']}")
    contrato = process_contrato(contrato_pdf)
    if not contrato["numero"]:
        raise RuntimeError(f"Número do contrato não extraído de {contrato_pdf.name}")

    if not cfg.responsaveis:
        raise RuntimeError("info.toml: nenhum 'responsaveis' configurado para a Contratação")

    # TODAS as datas do contrato vêm do PDF do CONTRATO (selo gov.br mais recente), não
    # do PDF do INEX. Era daí que a emissão saía errada: o contrato 145/2026 nascia com
    # 10/07 (selo do INEX) em vez de 13/07 (contra-assinatura no PDF do contrato).
    emissao = get_data_contrato("emissao_contrato", contrato, dates)
    assinatura = get_data_contrato("assinatura_contrato", contrato, dates)
    publicacao = get_data_contrato("publicacao_contrato", contrato, dates)
    inicio_vigencia, fim_vigencia = get_vigencia(assinatura, dates)
    numero = f"{cfg.test_prefix}{contrato['numero']}{cfg.contrato_sufixo}"
    texto_nome = f"{contrato['numero']}{cfg.contrato_sufixo}"
    _alerta_datas(
        data, cfg, dates,
        {"emissao": emissao, "assinatura": assinatura, "publicacao": publicacao},
        contrato_pdf,
    )

    console.print(
        f"  [dim]→ Contrato {numero} · {len(cfg.responsaveis)} responsáveis · "
        f"despesa(s) {', '.join(cfg.despesas)} · {dates.get('num_parcelas', 1)} parcela(s)…[/dim]"
    )
    console.print(
        f"      [dim]emissão {emissao} · assinatura {assinatura} · "
        f"vigência {inicio_vigencia} → {fim_vigencia}[/dim]"
    )
    out = criar_contrato(
        client,
        processo_numero=f"{cfg.test_prefix}INEX-{data['numero_inex']}",
        contrato_numero=numero,
        documento_credor=data["documento"],
        emissao=emissao,
        assinatura=assinatura,
        publicacao=publicacao,
        inicio_vigencia=inicio_vigencia,
        fim_vigencia=fim_vigencia,
        despesas=cfg.despesas,
        valor_total=data["valor_total"],
        responsaveis=cfg.responsaveis,
        num_parcelas=dates.get("num_parcelas", 1),
        texto_nome=texto_nome,
        texto_pdf=contrato_pdf,
        url_publicacao=cfg.url_publicacao,
        commit=True,
    )

    for a in out.get("anexos") or []:
        console.print(f"      [dim]texto {a['code']} “{a['nome']}” ← {a['arquivo']}[/dim]")
    if out.get("texto") == "ja_existia":
        console.print("      [dim]texto já existia — arquivo não reenviado[/dim]")

    pub = out.get("publicacao_detalhe")
    if pub:
        console.print(
            f"      [dim]publicação {pub['data']} · texto “{pub['texto']}” · "
            f"{pub['tipo']} / {pub['veiculo']}[/dim]"
        )
    elif out.get("publicacao") == "ja_existia":
        console.print("      [dim]publicação já existia[/dim]")

    detalhe = f"{numero}, id {out['contrato_id']}"
    if out.get("ja_existia"):
        detalhe += ", contrato já existia"
    console.print(f"  [green]✓ Contratação concluída[/green] [dim]({detalhe})[/dim]")
    return str(out["contrato_id"])
