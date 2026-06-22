"""Passo 6 — Tudo: roda os 5 passos em sequência para cada INEX
(Solicitação → Inexigibilidade → Liberar → Homologação → Contratação).

O Passo 6 pergunta a **emissão** — que vale para os passos 1–4 (emissão,
publicação, homologação) e como emissão do contrato — mais as datas do contrato
(**assinatura**, **início** e **fim de vigência**; o vencimento da parcela = fim
da vigência) e `num_parcelas`. Aqui esses são EXPANDIDOS para os campos
que cada passo espera (emissao/data_publicacao/assinatura/inicio_vigencia/…) e
passados no mesmo dict. Cada passo é idempotente — se um falhar, re-rodar o Passo
6 retoma de onde parou.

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
    # A emissão vale para os passos 1–4 (e é a emissão do contrato); as datas do
    # contrato (assinatura, início/fim de vigência) são perguntadas à parte. O
    # vencimento da parcela = fim da vigência (fixado no contratacao.py).
    emissao = dates["emissao"]
    campos = {
        "emissao": emissao,            # Passos 1, 2 e emissão do contrato (5)
        "data_publicacao": emissao,    # Passo 4 (publicar)
        "data": emissao,               # Passo 4 (movimentos)
        "assinatura": dates["assinatura"],            # Passo 5
        "inicio_vigencia": dates["inicio_vigencia"],  # Passo 5
        "fim_vigencia": dates["fim_vigencia"],        # Passo 5 (fim vigência + venc. parcela)
        "num_parcelas": dates.get("num_parcelas", 1),
    }
    for label, mod in _PASSOS:
        console.print(f"  [bold cyan]── Passo {label} ──[/bold cyan]")
        mod.process_one(page, data, cfg, campos)
    console.print("  [green]✓ Pipeline completo (1→5)[/green]")
    return "completo"
