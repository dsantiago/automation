"""Passo 3 — Liberar Inex: localiza o Processo pelo Número INEX-{n} e faz
Liberar + Publicar (ambos idempotentes). Passo próprio porque o Liberar é lento
no sistema e costuma rodar em lote."""
from src.lookup import find_processo_rid
from src.session import console
from src.ui import liberar_processo, publicar


def process_one(page, data, cfg, dates) -> str:
    numero_field = f"{cfg.test_prefix}INEX-{data['numero_inex']}"
    console.print(f"  [dim]→ Localizando processo {numero_field}…[/dim]")
    rid = find_processo_rid(page, numero_field)
    if not rid:
        raise RuntimeError(f"Processo {numero_field} não encontrado para liberar")

    data_pub = dates.get("data_publicacao") or cfg.emissao
    console.print("  [dim]→ Liberar (processo)…[/dim]")
    liberar_processo(page, rid)
    console.print("  [dim]→ Publicar…[/dim]")
    publicar(page, rid, data_pub)

    console.print("  [green]✓ Liberado e publicado[/green]")
    return rid
