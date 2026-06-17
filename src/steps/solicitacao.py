"""Passo 1 — Solicitação: cria a solicitação (Compra/Contratação) e a LIBERA.

A liberação fica aqui porque o Passo 2 (Inexigibilidade) só vincula itens de uma
solicitação LIBERADA — e a busca cross-step (find_solicitacao_numero) casa só
linhas LIBERADA.
"""
from src.session import console
from src.ui import (
    add_despesa,
    add_item,
    click_proximo,
    dismiss_blocking_dialogs,
    fill_step1,
    gerar_and_verify,
    liberar_solicitacao,
    open_new_compra,
    open_table,
    _read_solic_numero,
)


def process_one(page, data, cfg, dates) -> str:
    emissao = dates.get("emissao") or cfg.emissao
    dismiss_blocking_dialogs(page)

    console.print("  [dim]→ Abrindo tabela de Solicitações…[/dim]")
    open_table(page)

    console.print("  [dim]→ Novo → Compra/Contratação…[/dim]")
    open_new_compra(page)

    console.print(
        f"  [dim]→ Passo 1 — Centro {cfg.centro_custo} · Descrição ({data['documento']})…[/dim]"
    )
    fill_step1(page, data, emissao)

    console.print(f"  [dim]→ Próximo → Itens ({len(data['itens'])} itens)…[/dim]")
    click_proximo(page)
    for item in data["itens"]:
        add_item(page, item)

    console.print("  [dim]→ Próximo → Despesas…[/dim]")
    click_proximo(page)
    add_despesa(page, data["valor_total"])

    console.print("  [dim]→ Gerar…[/dim]")
    rid = gerar_and_verify(page, data["numero_inex"])

    console.print("  [dim]→ Liberar solicitação (Movimentos → Liberar)…[/dim]")
    liberar_solicitacao(page, rid, data)
    numero = _read_solic_numero(page)
    console.print(f"  [green]✓ Solicitação liberada[/green] [dim]({numero or '?'})[/dim]")
    return numero or "liberado"
