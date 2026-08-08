"""Passo 6 — Tudo: roda os 5 passos em sequência para cada INEX
(Solicitação → Inexigibilidade → Liberar → Homologação → Contratação).

O Passo 6 pergunta as **8 datas** do modelo (3 do INEX, 3 do contrato, 2 de vigência)
mais `num_parcelas`, e repassa o dict inteiro: cada passo pega os campos que usa e
resolve os vazios pelo selo gov.br do PDF do seu próprio ato.

⚠️ **A idempotência não é uniforme.** Só os Passos 3, 4 e 5 conferem o que já existe
antes de agir (situação do processo, `labelStatusMovimento`, grid de contratos). Os
Passos 1 e 2 criam sempre:

  - Passo 1: a solicitação tem número gerado pelo servidor, então re-rodar cria uma
    NOVA e a antiga fica órfã. O Passo 2 pega a LIBERADA mais recente, então o
    pipeline segue funcionando — mas sobra lixo.
  - Passo 2: o número é determinístico (`{prefixo}INEX-nnn/aaaa`), então o servidor
    barra a segunda tentativa com [RW-0003] em vez de duplicar.

Ou seja: re-rodar o Passo 6 depois de uma falha no 3/4/5 é seguro; depois de uma falha
NO 2 (com o processo já criado) para em [RW-0003] e pede o passo avulso.

PARALELIZÁVEL POR INEX: com os 5 passos em HTTP, cada worker é uma thread com um
INEX próprio (os passos DENTRO de um INEX continuam sequenciais, porque dependem uns
dos outros). Antes isso era proibido (`FORCE_SERIAL`) porque cada worker exigia um
Chromium inteiro e o Liberar prendia a sessão do navegador.
"""
from src.session import DATAS_CONTRATO, DATAS_INEX, DATAS_VIGENCIA, call_step, console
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
    # Cada passo lê do `dates` só os campos que lhe dizem respeito, e cada campo cai no
    # selo do PDF do seu próprio ato quando não foi digitado. Não há mais expansão a
    # fazer aqui: o Passo 6 repassa o dict como veio — o que sobrou é `num_parcelas`.
    campos = {c: dates.get(c) for c in DATAS_INEX + DATAS_CONTRATO + DATAS_VIGENCIA}
    campos["num_parcelas"] = dates.get("num_parcelas", 1)
    for label, mod in _PASSOS:
        console.print(f"  [bold cyan]── Passo {label} ──[/bold cyan]")
        # call_step repassa o `client` só aos passos já migrados para HTTP.
        call_step(mod.process_one, page, data, cfg, campos, client)
    console.print("  [green]✓ Pipeline completo (1→5)[/green]")
    return "completo"
