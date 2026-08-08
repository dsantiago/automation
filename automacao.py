"""automacao.py — launcher TUI das automações do e-Publica (Fundação Cultural de Itajaí).

  uv run automacao.py

Menu (rich) das automações. Cada uma é INDEPENDENTE — lê sua própria pasta/info.toml e
roda sozinha, exatamente como `uv run <script>`. O launcher pergunta os parâmetros na
própria TUI (você não precisa lembrar nenhuma flag) e chama, in-process, o `main(argv)`
de cada script. O INEX NÃO entra aqui — é fluxo guiado próprio (`uv run inex.py`).

  1 Liquidação de Empenho   EMPENHOS/                    run_liquidacao.py (HTTP)
  2 Convênio                EMISSOES/                    create_convenio.py
  3 Anexos                  EMISSOES/ + PLANO-TRABALHO/  create_anexos.py
  4 Vincular Texto          EMISSOES/                    link_texto.py
  5 Publicar Texto          EMISSOES/                    publish_texto.py
  6 Recapturar trace        INEX/ ou EMPENHOS/           captura + anonimiza num passo
"""
import importlib
import tomllib
from collections import namedtuple
from pathlib import Path

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, IntPrompt, Prompt
from rich.table import Table

console = Console()

# Param: um parâmetro perguntado na TUI (substitui a flag do argparse).
#   arg    : flag CLI ("--show", "--limit", …) ou "" para argumento posicional
#   kind   : "flag" (sim/não) | "int" | "str"
#   prompt : texto da pergunta
#   default: valor padrão (Enter). Para "int", value == default → parâmetro OMITIDO
#            (ex.: limit=0 "todos", workers=1 "sem paralelismo").
Param = namedtuple("Param", "arg kind prompt default")

# module : nome do módulo (importado sob demanda) cujo main(argv) é chamado
# guided : True → o próprio script tem menu/confirmação (INEX); o launcher só repassa
# params : parâmetros a perguntar na TUI (montam o argv)
Automation = namedtuple("Automation", "label desc folder info_toml module guided params")

SHOW = Param("--show", "flag", "Mostrar o navegador?", False)

AUTOMATIONS = {
    "1": Automation(
        # Migrada p/ HTTP direto (httpx), em paralelo — sem navegador (headless sempre).
        "Liquidação de Empenho", "cria liquidação por parcela (HTTP, paralelo)", "EMPENHOS", "EMPENHOS/info.toml",
        "src.run_liquidacao", False,
        [Param("--limit", "int", "Processar quantos empenhos (0 = todos)", 0),
         Param("--workers", "int", "Quantos em paralelo (1 = sequencial)", 1)],
    ),
    "2": Automation(
        "Convênio", "cria convênios a partir dos PDFs", "EMISSOES", "EMISSOES/info.toml",
        "src.create_convenio", False, [SHOW],
    ),
    "3": Automation(
        "Anexos", "anexa o plano de trabalho ao convênio", "EMISSOES", "EMISSOES/info.toml",
        "src.create_anexos", False, [SHOW],
    ),
    "4": Automation(
        "Vincular Texto", "vincula Texto + PDF ao convênio", "EMISSOES", "EMISSOES/info.toml",
        "src.link_texto", False, [SHOW],
    ),
    "5": Automation(
        "Publicar Texto", "cria a Publicação do Texto", "EMISSOES", "EMISSOES/info.toml",
        "src.publish_texto", False, [SHOW],
    ),
    "6": Automation(
        # Manutenção: os fluxos HTTP montam os payloads a partir de TEMPLATES tirados de um
        # trace. Quando o e-Publica muda o contrato de algum payload, o trace precisa ser
        # regravado — e a anonimização vem junto, encadeada, para ninguém esquecer dela.
        "Recapturar trace", "regrava o trace de um fluxo, já anonimizado", ".", "",
        "src.recapturar_trace", False,
        [Param("--fluxo", "str", "Qual fluxo (INEX ou EMPENHOS)", "INEX")],
    ),
}
# INEX é isolado (fluxo guiado próprio com dependência entre passos) — roda por `uv run inex.py`,
# fora deste launcher, a pedido do usuário.


def banner():
    console.print(
        Panel.fit(
            "[bold cyan]e-Publica · Abilio[/bold cyan]\n"
            "[dim]Automações da Fundação Cultural de Itajaí[/dim]",
            border_style="cyan",
            box=box.ROUNDED,
            padding=(0, 2),
        )
    )


def render_menu():
    t = Table(box=box.SIMPLE_HEAVY, show_header=True, header_style="bold", padding=(0, 2, 0, 0))
    t.add_column("#", justify="right", style="bold cyan", no_wrap=True)
    t.add_column("Automação", no_wrap=True)
    t.add_column("Descrição", style="dim")
    t.add_column("Pasta", style="dim")
    for k, a in AUTOMATIONS.items():
        t.add_row(k, f"[bold]{a.label}[/bold]", a.desc, f"{a.folder}/")
    t.add_row("[bold red]0[/bold red]", "[dim]Sair[/dim]", "", "")
    console.print(t)


def peek_mode(info_toml: str) -> str:
    """Lê `test` do info.toml só para rotular TEST/PRODUÇÃO no painel de confirmação."""
    if not info_toml:
        return "[dim]n/a[/dim]"  # automações de manutenção não têm lote
    p = Path(info_toml)
    if not p.exists():
        return "[red]info.toml ausente[/red]"
    try:
        with p.open("rb") as f:
            test = tomllib.load(f).get("test")
    except Exception:
        return "[dim]?[/dim]"
    return f"[yellow]TEST (test={test})[/yellow]" if test else "[bold red]PRODUÇÃO[/bold red]"


def prompt_params(params) -> list[str]:
    """Pergunta cada parâmetro na TUI e monta o argv (você não precisa lembrar flags)."""
    argv: list[str] = []
    for p in params:
        if p.kind == "flag":
            if Confirm.ask(f"  {p.prompt}", default=p.default):
                argv.append(p.arg)
        elif p.kind == "int":
            v = IntPrompt.ask(f"  [cyan]{p.prompt}[/cyan]", default=p.default)
            if v != p.default:  # default → omite (ex.: limit=0 "todos", workers=1)
                argv += [p.arg, str(v)]
        elif p.kind == "str":
            v = Prompt.ask(f"  [cyan]{p.prompt}[/cyan]", default=p.default or "").strip()
            if v:
                argv += ([p.arg, v] if p.arg else [v])  # arg vazio = posicional
    return argv


def run_automation(a: Automation, argv: list[str]) -> None:
    """Chama, in-process, o main(argv) do script. SystemExit (info.toml/pasta ausente ou
    fim normal) e exceções são contidos para não derrubar o menu."""
    try:
        mod = importlib.import_module(a.module)
        mod.main(argv)
    except SystemExit as e:
        if e.code:
            console.print(f"[yellow]'{a.label}' encerrada (código {e.code}).[/yellow]")
    except KeyboardInterrupt:
        console.print("[yellow]Interrompido.[/yellow]")
    except Exception as e:
        console.print(f"[red]Erro em '{a.label}': {e}[/red]")


def main():
    console.print()
    banner()

    while True:
        console.print()
        render_menu()
        choice = Prompt.ask(
            "[bold]Escolha[/bold]", choices=list(AUTOMATIONS) + ["0"], default="0", show_choices=False
        )
        if choice == "0":
            console.print("[dim]Até logo.[/dim]")
            return

        a = AUTOMATIONS[choice]
        if not Path(a.folder).is_dir():
            console.print(f"[red]Pasta {a.folder}/ não encontrada — automação indisponível.[/red]")
            continue

        argv = prompt_params(a.params)

        if a.guided:
            # O INEX tem menu + confirmação próprios; só repassa os parâmetros.
            console.print()
            run_automation(a, argv)
            continue

        show_txt = "[yellow]visível[/yellow]" if "--show" in argv else "headless"
        extra = " ".join(x for x in argv if x != "--show") or "—"
        mode = peek_mode(a.info_toml)
        body = (
            f"[bold]Automação[/bold]  {a.label} — [dim]{a.desc}[/dim]\n"
            f"[bold]Pasta[/bold]      {a.folder}/\n"
            f"[bold]Modo[/bold]       {mode}   ·   [bold]Navegador[/bold]  {show_txt}\n"
            f"[bold]Params[/bold]     {extra}"
        )
        border = "red" if "PRODUÇÃO" in mode else "cyan"
        console.print(Panel(body, title="Confirme", border_style=border, box=box.ROUNDED, padding=(0, 2)))
        if not Confirm.ask("Prosseguir?", default=True):
            console.print("[dim]Cancelado.[/dim]")
            continue

        console.print()
        run_automation(a, argv)


if __name__ == "__main__":
    main()
