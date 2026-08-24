"""Encadeia N passos do INEX em sequência, por INEX.

Antes isto era o "Passo 6 — Tudo", com a lista dos 5 passos fixa no módulo. Com o menu
aceitando intervalos (`1-6`, `2-4`), o que varia é justamente quais passos rodam — então
o módulo virou uma fábrica: `montar([...])` devolve um `process_one` com a assinatura
que o runner espera. "Tudo" passou a ser só o intervalo completo.

Cada passo recebe o dict de datas INTEIRO (com `None` no que não foi digitado) e pega os
campos que lhe dizem respeito; o que faltar, cada um resolve pelo selo gov.br do PDF do
seu próprio ato. Ver `get_data_inex`/`get_data_contrato`/`get_vigencia` em src/session.py.

⚠️ **A idempotência não é uniforme entre os passos.** Só Fornecedor, Liberar, Homologação
e Contratação conferem o que já existe antes de agir (credor/habilitações, situação do
processo, `labelStatusMovimento`, grid de contratos). Solicitação e Inexigibilidade criam
sempre:

  - Solicitação: o número é gerado pelo servidor, então re-rodar cria uma NOVA e a antiga
    fica órfã. A Inexigibilidade pega a LIBERADA mais recente, então o pipeline segue —
    mas sobra lixo.
  - Inexigibilidade: o número é determinístico (`{prefixo}INEX-nnn/aaaa`), então o
    servidor barra a segunda tentativa com [RW-0003] em vez de duplicar.

Ou seja: repetir uma sequência depois de falha nos passos finais é seguro; depois de
falha COM a inexigibilidade já criada, para em [RW-0003] — aí rode o intervalo seguinte
(ex.: `4-6`) em vez do completo.

PARALELIZÁVEL POR INEX: com tudo em HTTP, cada worker é uma thread com um INEX próprio
(os passos DENTRO de um INEX continuam sequenciais, porque dependem uns dos outros).
"""
from types import ModuleType, SimpleNamespace

from src.session import DATAS_CONTRATO, DATAS_INEX, DATAS_VIGENCIA, call_step, console


def montar(passos: list[tuple[str, ModuleType]], titulo: str):
    """`passos` = [(rótulo, módulo)] na ordem de execução. Devolve um objeto no formato
    que o `inex.py` espera de um módulo de passo: `.process_one` e `.ASK_PARCELAS`."""

    def process_one(page, data, cfg, dates, *, client=None) -> str:
        # Normaliza para as 8 chaves + parcelas: os passos usam `dates.get(x) or …`, então
        # chave ausente e chave None dão no mesmo — mas assim o contrato fica explícito.
        campos = {c: dates.get(c) for c in DATAS_INEX + DATAS_CONTRATO + DATAS_VIGENCIA}
        campos["num_parcelas"] = dates.get("num_parcelas", 1)
        for rotulo, mod in passos:
            console.print(f"  [bold cyan]── {rotulo} ──[/bold cyan]")
            # call_step repassa o `client` só aos passos que declaram esse parâmetro.
            call_step(mod.process_one, page, data, cfg, campos, client)
        console.print(f"  [green]✓ Sequência completa ({titulo})[/green]")
        return titulo

    return SimpleNamespace(
        process_one=process_one,
        ASK_PARCELAS=any(getattr(mod, "ASK_PARCELAS", False) for _, mod in passos),
    )
