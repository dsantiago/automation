"""Passo 1 — Solicitação: cria a solicitação (Compra/Contratação) e a LIBERA.

A liberação fica aqui porque o Passo 2 (Inexigibilidade) só vincula itens de uma
solicitação LIBERADA — e a busca cross-step (find_solicitacao_numero) casa só
linhas LIBERADA.

MIGRADO PARA HTTP — ver `src/inex_api.py::criar_solicitacao`. As duas grids (itens e
despesas) viraram rascunhos server-side (`draft` → `draft-update`), e as duas lupas
(material, despesa) viraram `listAll` com match pelo código.
"""
from src.create_inex import brl_input, build_descricao, complemento
from src.inex_api import criar_solicitacao
from src.session import console, get_emissao


def process_one(page, data, cfg, dates, *, client) -> str:  # noqa: ARG001 — page: assinatura comum do runner
    emissao = get_emissao(data, cfg, dates)
    itens = [
        {
            "complemento": complemento(item),
            "quantidade": item["quantidade"],
            "valor_unit": brl_input(item["valor_unit"]),
        }
        for item in data["itens"]
    ]

    console.print(
        f"  [dim]→ Solicitação · centro {cfg.centro_custo} · {len(itens)} itens · "
        f"despesa {cfg.despesa}…[/dim]"
    )
    res = criar_solicitacao(
        client,
        descricao=build_descricao(data),
        emissao=emissao,
        centro_custo=cfg.centro_custo,
        material=cfg.material,
        despesa=cfg.despesa,
        itens=itens,
        valor_total=data["valor_total"],
        commit=True,
        liberar=True,
    )

    console.print(f"  [green]✓ Solicitação liberada[/green] [dim]({res['numero']})[/dim]")
    return res["numero"] or "liberado"
