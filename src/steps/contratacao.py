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
- Data da publicação = a mais recente entre emissão e assinatura: não pode ser anterior
  à assinatura ([CMP-0008]) nem futura ([RW-0004]).
- Nome do texto NÃO leva o test_prefix (é escopado ao contrato).
"""
from src.extract_inex import find_contrato_pdf, process_contrato
from src.inex_api import criar_contrato
from src.session import console, get_assinatura, get_emissao, get_vigencia

# inex.py pergunta `num_parcelas` (IntPrompt, default 1) antes de rodar este passo.
ASK_PARCELAS = True


def process_one(page, data, cfg, dates, *, client) -> str:  # noqa: ARG001 — page: assinatura comum do runner
    contrato_pdf = find_contrato_pdf(data["folder"])
    if not contrato_pdf:
        raise RuntimeError(f"Contrato: nenhum '03.01 *.pdf' em {data['folder']}")
    contrato = process_contrato(contrato_pdf)
    if not contrato["numero"]:
        raise RuntimeError(f"Número do contrato não extraído de {contrato_pdf.name}")

    if not cfg.responsaveis:
        raise RuntimeError("info.toml: nenhum 'responsaveis' configurado para a Contratação")

    emissao = get_emissao(data, cfg, dates)
    assinatura = get_assinatura(contrato, dates)
    inicio_vigencia, fim_vigencia = get_vigencia(assinatura, dates)
    numero = f"{cfg.test_prefix}{contrato['numero']}{cfg.contrato_sufixo}"
    texto_nome = f"{contrato['numero']}{cfg.contrato_sufixo}"

    console.print(
        f"  [dim]→ Contrato {numero} · {len(cfg.responsaveis)} responsáveis · "
        f"despesa {cfg.despesa} · {dates.get('num_parcelas', 1)} parcela(s)…[/dim]"
    )
    out = criar_contrato(
        client,
        processo_numero=f"{cfg.test_prefix}INEX-{data['numero_inex']}",
        contrato_numero=numero,
        documento_credor=data["documento"],
        emissao=emissao,
        assinatura=assinatura,
        inicio_vigencia=inicio_vigencia,
        fim_vigencia=fim_vigencia,
        despesa=cfg.despesa,
        valor_total=data["valor_total"],
        responsaveis=cfg.responsaveis,
        num_parcelas=dates.get("num_parcelas", 1),
        texto_nome=texto_nome,
        texto_pdf=contrato_pdf,
        url_publicacao=cfg.url_publicacao,
        commit=True,
    )

    detalhe = f"{numero}, id {out['contrato_id']}"
    if out.get("ja_existia"):
        detalhe += ", contrato já existia"
    for etapa in ("texto", "publicacao"):
        if out.get(etapa) == "ja_existia":
            detalhe += f", {etapa} já existia"
    console.print(f"  [green]✓ Contratação concluída[/green] [dim]({detalhe})[/dim]")
    return str(out["contrato_id"])
