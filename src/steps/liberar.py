"""Passo 3 — Liberar Inex: localiza o Processo pelo Número INEX-{n} e o LIBERA
(idempotente). Passo próprio porque o Liberar é lento no sistema e foge do nosso
controle. A Publicação foi movida para o Passo 4 (Homologação).

MIGRADO PARA HTTP (httpx) — ver `src/inex_api.py`. O `client` chega pelo runner
(`src/session.py` injeta quando o `process_one` declara o parâmetro); a `page`
continua na assinatura só porque o runner é comum aos passos ainda em Playwright.

O que sumiu com a migração: a busca na grid com retry por Enter, os até 4 ciclos de
reload decidindo o estado pelo menu desabilitado, e os modais de "Atenção" — as
soft-validations agora são confirmadas pelo header `x-epublica-confirms`.
"""
from src.inex_api import liberar_processo
from src.session import console


def process_one(page, data, cfg, dates, *, client) -> str:  # noqa: ARG001 — page/dates: assinatura comum do runner
    numero = f"{cfg.test_prefix}INEX-{data['numero_inex']}"
    console.print(f"  [dim]→ Localizando processo {numero}…[/dim]")

    res = liberar_processo(client, numero=numero, commit=True)

    if res["ja_liberado"]:
        console.print(f"  [yellow]  Já liberado ({res['status']}) — pulando[/yellow]")
        return str(res["licitacao_id"])

    console.print("  [green]✓ Liberado[/green]")
    return str(res["licitacao_id"])
