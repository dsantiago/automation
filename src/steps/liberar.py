"""Passo 3 — Liberar Inex: localiza o Processo pelo Número INEX-{n} e o LIBERA
(idempotente). Passo próprio porque o Liberar é lento no sistema e foge do nosso
controle. A Publicação foi movida para o Passo 4 (Homologação)."""
from src.lookup import find_processo_rid
from src.session import console
from src.ui import liberar_processo


def process_one(page, data, cfg, dates) -> str:
    numero_field = f"{cfg.test_prefix}INEX-{data['numero_inex']}"
    console.print(f"  [dim]→ Localizando processo {numero_field}…[/dim]")
    rid = find_processo_rid(page, numero_field)
    if not rid:
        raise RuntimeError(f"Processo {numero_field} não encontrado para liberar")

    console.print("  [dim]→ Liberar (processo)…[/dim]")
    liberar_processo(page, rid)

    console.print("  [green]✓ Liberado[/green]")
    return rid
