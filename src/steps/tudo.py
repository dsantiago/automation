"""Passo 6 — Tudo: roda os 5 passos em sequência para cada INEX
(Solicitação → Inexigibilidade → Liberar → Homologação → Contratação).

Em vez de repetir a mesma data 5×, o Passo 6 pergunta só UMA data principal
(`data`) — que vale para emissão, publicação, homologação, assinatura e
vencimento da parcela — mais o `vencimento` do contrato (a exceção, default +1
ano) e `num_parcelas`. Aqui esses são EXPANDIDOS para os campos que cada passo
espera (emissao/data_publicacao/assinatura/…) e passados no mesmo dict. Cada
passo é idempotente — se um falhar, re-rodar o Passo 6 retoma de onde parou.

SEMPRE SEQUENCIAL: `FORCE_SERIAL` faz o inex.py ignorar `--workers` aqui — rodar
pipelines completos em paralelo causaria conflito (há passos lentos que prendem
a execução do sistema, ex.: Liberar).
"""
from src.session import console
from src.steps import contratacao, homologacao, inexigibilidade, liberar, solicitacao

# Inclui o Passo 5 → inex.py também pergunta num_parcelas.
ASK_PARCELAS = True
# inex.py força workers=1 neste passo (ignora --workers).
FORCE_SERIAL = True

_PASSOS = [
    ("1 · Solicitação", solicitacao),
    ("2 · Inexigibilidade", inexigibilidade),
    ("3 · Liberar", liberar),
    ("4 · Homologação", homologacao),
    ("5 · Contratação", contratacao),
]


def process_one(page, data, cfg, dates) -> str:
    # Expande a data principal para os campos que cada passo espera.
    d = dates["data"]
    campos = {
        "emissao": d,            # Passos 1, 2, 5
        "data_publicacao": d,    # Passo 4 (publicar)
        "data": d,               # Passo 4 (movimentos)
        "assinatura": d,         # Passo 5 (→ início vigência derivado)
        "vencimento_inicial": d,  # Passo 5 (parcela)
        "vencimento": dates.get("vencimento") or d,  # Passo 5 (fim do contrato)
        "num_parcelas": dates.get("num_parcelas", 1),
    }
    for label, mod in _PASSOS:
        console.print(f"  [bold cyan]── Passo {label} ──[/bold cyan]")
        mod.process_one(page, data, cfg, campos)
    console.print("  [green]✓ Pipeline completo (1→5)[/green]")
    return "completo"
