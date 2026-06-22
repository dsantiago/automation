"""Passo 2 — Inexigibilidade: cria o Processo de Compra a partir da solicitação
LIBERADA, parando após Configurações. NÃO libera nem publica (isso é o Passo 3).
"""
from src.lookup import find_solicitacao_numero
from src.session import console
from src.ui import (
    add_despesa,
    click_proximo,
    configuracoes,
    documentos_exigidos,
    fill_edital,
    fill_execucao,
    gerar_itens,
    gerar_processo,
    open_new_inexigibilidade,
    open_processos_table,
    participantes,
    textos,
)


def process_one(page, data, cfg, dates) -> str:
    emissao = dates.get("emissao") or cfg.emissao

    console.print("  [dim]→ Localizando solicitação liberada…[/dim]")
    res = find_solicitacao_numero(page, data, cfg)
    if res is None:
        solic_numero = None
        console.print(
            "  [yellow]  solicitação não localizada — gerar_itens cai para o CNPJ[/yellow]"
        )
    elif res["exato"]:
        solic_numero = res["numero"]
        console.print(f"  [dim]  solicitação = {solic_numero}[/dim]")
    else:
        solic_numero = res["numero"]
        console.print(
            f"  [yellow]  solicitação = {solic_numero} (sem casar o prefixo "
            f"{cfg.test_prefix or '∅'} — usando a LIBERADA mais recente do CNPJ)[/yellow]"
        )

    console.print("  [dim]→ Processos de compra → Novo → Inexigibilidade…[/dim]")
    open_processos_table(page)
    open_new_inexigibilidade(page)

    console.print(f"  [dim]→ Edital — Número INEX-{data['numero_inex']}…[/dim]")
    fill_edital(page, data, emissao)

    console.print("  [dim]→ Próximo → Execução/Entrega…[/dim]")
    click_proximo(page)
    fill_execucao(page, emissao)

    console.print(
        f"  [dim]→ Próximo → Itens (gerar de {solic_numero or data['documento']})…[/dim]"
    )
    click_proximo(page)
    gerar_itens(page, solic_numero, data["documento"], len(data["itens"]))

    console.print(f"  [dim]→ Próximo → Despesas ({cfg.despesa})…[/dim]")
    click_proximo(page)
    add_despesa(page, data["valor_total"])

    console.print("  [dim]→ Gerar (processo)…[/dim]")
    rid = gerar_processo(page)

    console.print("  [dim]→ Documentos exigidos…[/dim]")
    documentos_exigidos(page, rid)
    console.print("  [dim]→ Participantes credenciados (CNPJ)…[/dim]")
    participantes(page, rid, data["documento"])
    console.print("  [dim]→ Textos (uploads)…[/dim]")
    textos(page, rid, data)
    console.print("  [dim]→ Configurações (04.01 = 8 Serviços)…[/dim]")
    configuracoes(page, rid)

    console.print("  [green]✓ Inexigibilidade criada (não liberada)[/green]")
    return rid
