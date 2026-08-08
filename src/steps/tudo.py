"""Passo 6 — Tudo: roda os 5 passos em sequência para cada INEX
(Solicitação → Inexigibilidade → Liberar → Homologação → Contratação).

O Passo 6 pergunta a **emissão** — que vale para os passos 1–4 (emissão,
publicação, homologação) e como emissão do contrato — mais as datas do contrato
(**assinatura**, **início** e **fim de vigência**; o vencimento da parcela = fim
da vigência) e `num_parcelas`. Aqui esses são EXPANDIDOS para os campos
que cada passo espera (emissao/data_publicacao/assinatura/inicio_vigencia/…) e
passados no mesmo dict. Cada passo é idempotente — se um falhar, re-rodar o Passo
6 retoma de onde parou.

PARALELIZÁVEL POR INEX: com os 5 passos em HTTP, cada worker é uma thread com um
INEX próprio (os passos DENTRO de um INEX continuam sequenciais, porque dependem uns
dos outros). Antes isso era proibido (`FORCE_SERIAL`) porque cada worker exigia um
Chromium inteiro e o Liberar prendia a sessão do navegador.
"""
from src.session import call_step, console, get_emissao
from src.steps import contratacao, homologacao, inexigibilidade, liberar, solicitacao

# Inclui o Passo 5 → inex.py também pergunta num_parcelas.
ASK_PARCELAS = True

_PASSOS = [
    ("1 · Solicitação", solicitacao),
    ("2 · Inexigibilidade", inexigibilidade),
    ("3 · Liberar", liberar),
    ("4 · Homologação", homologacao),
    ("5 · Contratação", contratacao),
]


def process_one(page, data, cfg, dates, *, client=None) -> str:
    # A emissão vale para os passos 1–4 (e é a emissão do contrato); as datas do
    # contrato (assinatura, início/fim de vigência) são perguntadas à parte. O
    # vencimento da parcela = fim da vigência (fixado no contratacao.py).
    emissao = get_emissao(data, cfg, dates)
    campos = {
        "emissao": emissao,            # Passos 1, 2 e emissão do contrato (5)
        "data_publicacao": emissao,    # Passo 4 (publicar)
        "data": emissao,               # Passo 4 (movimentos)
        "assinatura": dates.get("assinatura"),        # Passo 5 (None = lê do PDF do contrato)
        "inicio_vigencia": dates.get("inicio_vigencia"),  # Passo 5 (None = assinatura)
        "fim_vigencia": dates.get("fim_vigencia"),        # Passo 5 (None = assinatura + 1 ano)
        "num_parcelas": dates.get("num_parcelas", 1),
    }
    for label, mod in _PASSOS:
        console.print(f"  [bold cyan]── Passo {label} ──[/bold cyan]")
        # call_step repassa o `client` só aos passos já migrados para HTTP.
        call_step(mod.process_one, page, data, cfg, campos, client)
    console.print("  [green]✓ Pipeline completo (1→5)[/green]")
    return "completo"
