"""recapturar_trace.py — regrava o trace de um fluxo, já anonimizado, em um passo só.

Chamado pelo launcher (`automacao.py`). Encadeia as duas metades que antes eram comandos
soltos, porque separá-las era um convite ao erro: a captura crua traz listas inteiras de
fornecedores e pessoas do município nas respostas de `listAll`, e quem esquecesse de rodar
a anonimização versionaria tudo isso.

  1. abre o navegador logado com o gravador ligado (`src.capture_trace`);
  2. você executa o fluxo NA TELA — é preciso ser tráfego do SPA, porque os fluxos já
     migrados falam HTTP direto e não passam pelo navegador;
  3. poda e anonimiza o resultado (`src.slim_trace`);
  4. mostra o que sobrou e só então pergunta se substitui o trace em uso.

Quando usar: quando o e-Publica mudar o contrato de algum payload e os templates ficarem
velhos (sintoma: `LookupError: template not found` ou o servidor recusando um campo novo).

    uv run automacao.py   → opção "Recapturar trace"
"""
from __future__ import annotations

import argparse
import shutil
from collections import namedtuple
from pathlib import Path

from rich.console import Console
from rich.prompt import Confirm

from src import capture_trace, slim_trace

console = Console()

# Por fluxo: o trace em uso e o que precisa ser preservado na anonimização.
# `keep_response` lista as respostas que o CÓDIGO lê do trace — no INEX só a do
# `tiporegistro/listAll`, usada para desambiguar as três lupas que dividem o mesmo
# `idTable`; na liquidação, nenhuma.
Fluxo = namedtuple("Fluxo", "trace keep_response")

FLUXOS = {
    "INEX": Fluxo(Path("INEX/inex_trace.jsonl"), ["tiporegistro/listAll"]),
    "EMPENHOS": Fluxo(Path("EMPENHOS/create_trace.jsonl"), []),
}

# CNPJ e e-mail da própria entidade: institucionais, não são dado pessoal, e o CNPJ
# referencia a unidade gestora dentro dos payloads — mascarar quebraria o template.
KEEP_DOC = ["02.362.976/0001-30"]
KEEP_TEXT = ["fci@itajai.sc.gov.br"]


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--fluxo", choices=sorted(FLUXOS), default="INEX")
    args = p.parse_args(argv)

    fluxo = FLUXOS[args.fluxo]
    alvo = fluxo.trace
    novo = alvo.with_suffix(".novo.jsonl")
    if novo.exists():
        novo.unlink()

    console.print(f"\n[bold]1/3[/bold] Captura — o trace atual ([dim]{alvo}[/dim]) fica intacto")
    if capture_trace.main([str(novo)]) != 0:
        console.print("[red]Captura não produziu nada — nada foi alterado.[/red]")
        return

    console.print("\n[bold]2/3[/bold] Anonimização")
    argv_slim = [str(novo)]
    for r in fluxo.keep_response:
        argv_slim += ["--keep-response", r]
    for d in KEEP_DOC:
        argv_slim += ["--keep-doc", d]
    for t in KEEP_TEXT:
        argv_slim += ["--keep-text", t]
    slim_trace.main(argv_slim)

    console.print(f"\n[bold]3/3[/bold] Substituir [dim]{alvo}[/dim] pelo novo?")
    console.print("[dim]Confira acima se não sobrou dado pessoal antes de aceitar.[/dim]")
    if not Confirm.ask("  Substituir", default=False):
        console.print(f"[yellow]Mantido. O novo trace está em {novo}[/yellow]")
        return

    shutil.copy2(alvo, alvo.with_suffix(".anterior.jsonl"))
    shutil.move(str(novo), alvo)
    novo.with_suffix(".jsonl.orig").unlink(missing_ok=True)
    console.print(f"[green]✓ {alvo} atualizado[/green] "
                  f"[dim](anterior salvo em {alvo.with_suffix('.anterior.jsonl')})[/dim]")
    console.print("[yellow]Rode um lote de teste antes de confiar: template novo, "
                  "comportamento novo.[/yellow]")


if __name__ == "__main__":
    main()
