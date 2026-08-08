"""inex.py — entrada guiada do fluxo INEX (e-Publica).

  uv run inex.py [--workers N] [filtro]

TUI (rich) com menu de 6 passos. Após escolher, pergunta a(s) data(s) do passo,
mostra um painel de confirmação e roda o passo sobre os INEX de INEX/solicitacoes/.
Os passos são independentes — cada um localiza no sistema os artefatos do passo
anterior por chaves determinísticas.

  1 Solicitação      cria + libera a solicitação
  2 Inexigibilidade  cria o processo (documentos, participante, textos, configurações)
  3 Liberar Inex     libera o processo
  4 Homologação      publica + envelopes + julgar + adjudicar
  5 Contratação      contrato + texto + publicação
  6 Tudo             1→5 por INEX

Os 5 passos rodam por **HTTP direto** (`src/inex_api.py`); o navegador só faz o login.
Por isso `--workers N` distribui os INEX entre N threads — inclusive no Passo 6, em que
cada worker leva um INEX inteiro.
"""
import argparse
import re
from collections import namedtuple
from datetime import date, datetime

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, IntPrompt, Prompt
from rich.table import Table

from src.extract_inex import find_inex_pdfs, process_pdf
from src.config import load_cfg
from src.session import DATAS_CONTRATO, DATAS_INEX, DATAS_VIGENCIA, FUTURO_OK, run_step
from src.steps import contratacao, homologacao, inexigibilidade, liberar, solicitacao, tudo

console = Console()

# label  : nome exibido
# module : módulo do passo (expõe process_one e, se stub, STUB=True)
# dates  : campos de data a perguntar (padrão = hoje); chegam em dates[campo]
# batch  : True se faz sentido rodar em lote/paralelo
# desc   : descrição curta para o menu
Step = namedtuple("Step", "label module dates batch desc")

STEPS = {
    "1": Step("Solicitação", solicitacao, ["emissao_inex"], True, "cria e libera a solicitação"),
    "2": Step("Inexigibilidade", inexigibilidade, ["emissao_inex"], True, "cria o processo (sem liberar)"),
    "3": Step("Liberar Inex", liberar, [], True, "libera o processo (lento)"),
    "4": Step("Homologação", homologacao, ["assinatura_inex", "publicacao_inex"], True, "publica + envelope + julgar + adjudicar"),
    "5": Step("Contratação", contratacao, [*DATAS_CONTRATO, *DATAS_VIGENCIA], True, "contratar (wizard 5 etapas)"),
}

# Passo 6 — Tudo: pergunta as 8 datas do modelo; cada passo pega as suas.
# batch=True: com tudo em HTTP, cada worker leva um INEX inteiro (1→5).
STEPS["6"] = Step("Tudo (1→5)", tudo, [*DATAS_INEX, *DATAS_CONTRATO, *DATAS_VIGENCIA],
                  True, "roda todos os passos por INEX")


def banner():
    console.print(
        Panel.fit(
            "[bold cyan]e-Publica · INEX[/bold cyan]\n"
            "[dim]Automação de Inexigibilidade de Licitação[/dim]",
            border_style="cyan",
            box=box.ROUNDED,
            padding=(0, 2),
        )
    )


def render_menu():
    t = Table(box=box.SIMPLE_HEAVY, show_header=True, header_style="bold", padding=(0, 2, 0, 0))
    t.add_column("#", justify="right", style="bold cyan", no_wrap=True)
    t.add_column("Passo", no_wrap=True)
    t.add_column("Descrição", style="dim")
    for k, st in STEPS.items():
        stub = getattr(st.module, "STUB", False)
        label = f"[dim]{st.label}[/dim]" if stub else f"[bold]{st.label}[/bold]"
        desc = f"[yellow]⋯ {st.desc}[/yellow]" if stub else st.desc
        t.add_row(k, label, desc)
    t.add_row("[bold red]0[/bold red]", "[dim]Sair[/dim]", "")
    console.print(t)


# Uma data por ATO. Cada uma pode ser obtida do selo gov.br do PDF do próprio ato ou
# digitada. Ver get_data_inex/get_data_contrato/get_vigencia (src/session.py).
_FONTES_AUTO = {
    "emissao_inex": "selo do PDF do INEX",
    "assinatura_inex": "selo do PDF do INEX",
    "publicacao_inex": "selo do PDF do INEX",
    "emissao_contrato": "selo mais recente do PDF do contrato",
    "assinatura_contrato": "selo mais recente do PDF do contrato",
    "publicacao_contrato": "selo mais recente do PDF do contrato",
    "inicio_vigencia": "= assinatura do contrato",
    "fim_vigencia": "= início da vigência + 1 ano",
}

# As que dependem do PDF do INEX — as únicas cujo valor já é conhecido antes de rodar
# (o PDF do contrato só é lido dentro do Passo 5).
_DO_PDF_INEX = ("emissao_inex", "assinatura_inex", "publicacao_inex")


def _ask_date(campo: str) -> str | None:
    """Pergunta uma data. Enter = automático (devolve None); dd/mm/aaaa = manual.

    Uma pergunta só por campo: digitar a data JÁ é dizer que o modo é manual. Antes
    eram duas rodadas — escolher 1/2 para os oito campos e depois digitar as datas dos
    que ficaram em 2 — o que fazia 16 perguntas para informar 8 datas.

    Valida o formato e normaliza o zero à esquerda (1/6/2026 → 01/06/2026). Para os
    campos que não podem ser futuros (FUTURO_OK, em src/session.py), rejeita > hoje.
    """
    hoje = date.today()
    rotulo = f"  [cyan]{campo:21}[/cyan][dim]({_FONTES_AUTO[campo]})[/dim]"
    while True:
        # Tira TODO espaço, não só das pontas: colar de uma tela ou de um PDF costuma
        # trazer "03 / 07 / 2026" e espaço inquebrável (\xa0), que o \s já cobre.
        raw = re.sub(r"\s+", "", Prompt.ask(rotulo, default="", show_default=False))
        if not raw:
            return None
        try:
            d = datetime.strptime(raw, "%d/%m/%Y").date()
        except ValueError:
            console.print("  [red]  Data inválida — use dd/mm/aaaa (ou Enter p/ automático).[/red]")
            continue
        if campo not in FUTURO_OK and d > hoje:
            console.print(
                f"  [red]  '{campo}' não pode ser futura (≤ hoje, {hoje:%d/%m/%Y}) — "
                f"a publicação não aceita data futura ([RW-0004]).[/red]"
            )
            continue
        return d.strftime("%d/%m/%Y")


def prompt_dates(campos) -> dict:
    """Pergunta as datas do passo. Só as DIGITADAS entram no dict — as demais ficam de
    fora e cada passo as resolve pelo selo do PDF do seu ato."""
    if not campos:
        return {}
    console.print()
    console.print("  [bold]Datas[/bold] [dim]— Enter usa o valor automático (à direita); "
                  "digite dd/mm/aaaa para informar[/dim]")
    informadas = {c: _ask_date(c) for c in campos}
    return {c: v for c, v in informadas.items() if v}


def prompt_parcelas() -> int:
    """Nº de parcelas da programação financeira do contrato (Passo 5).

    Bloco à parte: não é data e não segue a regra do Enter=automático, então vinha
    colado no fim das datas e parecia mais uma delas.
    """
    console.print()
    console.print("  [bold]Parcelas[/bold] [dim]— vencimento da última = fim da vigência[/dim]")
    return IntPrompt.ask(f"  [cyan]{'num_parcelas':20}[/cyan]", default=1)


def resolve_workers(args, st, n_items):
    """Workers = INEX processados em paralelo (threads sobre o mesmo cliente HTTP)."""
    workers = max(1, args.workers)
    if st.batch and workers == 1 and n_items > 1:
        console.print()
        console.print(
            f"  [bold]Paralelismo[/bold] [dim]— {n_items} INEX; cada worker é uma "
            f"thread com um INEX próprio[/dim]"
        )
        workers = IntPrompt.ask(f"  [cyan]{'workers':20}[/cyan]", default=1)
    return max(1, workers)


def _origem_data(campo, items, dates) -> str:
    """Como esta data será resolvida, para o painel de confirmação.

    Três casos: digitada (mostra o valor), lida do PDF do INEX (o valor JÁ foi extraído,
    então mostra), ou dependente do PDF do contrato / derivada — essas só são resolvidas
    dentro do Passo 5, por INEX, então mostra a regra.
    """
    if campo in dates:
        return str(dates[campo])
    if campo in _DO_PDF_INEX:
        valores = {d["emissao"] for d in items}
        valor = valores.pop() if len(valores) == 1 else "varia por INEX"
        return f"{valor}  [dim](selo do PDF do INEX)[/dim]"
    return f"[dim]{_FONTES_AUTO[campo]}[/dim]"


def show_summary(st, items, dates, cfg, workers):
    nums = ", ".join(d["numero_inex"] for d in items[:8])
    if len(items) > 8:
        nums += f" … (+{len(items) - 8})"
    linhas = [f"[bold]Passo[/bold]    {st.label} — [dim]{st.desc}[/dim]",
              f"[bold]INEX[/bold]     {len(items)}  [dim]({nums})[/dim]"]

    # Uma linha por data — são até 8, e enfileiradas numa linha só nada se lê.
    rotulo = "[bold]Datas[/bold]   "
    for campo in st.dates:
        linhas.append(f"{rotulo} [cyan]{campo:21}[/cyan]{_origem_data(campo, items, dates)}")
        rotulo = "        "  # só a 1ª linha do bloco leva o rótulo
    if "num_parcelas" in dates:
        linhas.append(f"[bold]Parcelas[/bold] {dates['num_parcelas']}")

    prefixo = (
        f"[green]{cfg.test_prefix}[/green]" if cfg.test_prefix else "[bold red]PRODUÇÃO[/bold red]"
    )
    linhas.append(f"[bold]Prefixo[/bold]  {prefixo}")
    linhas.append(f"[bold]Workers[/bold]  {workers}")
    body = "\n".join(linhas)
    border = "red" if not cfg.test_prefix else "cyan"
    console.print(Panel(body, title="Confirme", border_style=border, box=box.ROUNDED, padding=(0, 2)))


def load_items(filtro=None, emissao_do_pdf=False):
    items = []
    for pdf in find_inex_pdfs():
        data = process_pdf(pdf)
        if data["extraction_errors"]:
            console.print(f"[yellow]Pulando {pdf.name}: {data['extraction_errors']}[/yellow]")
            continue
        if filtro and filtro not in (data["numero_inex"] or ""):
            continue
        if emissao_do_pdf and not _emissao_valida(pdf, data):
            continue
        items.append(data)
    return items


def _emissao_valida(pdf, data) -> bool:
    """No modo 'emissão do PDF', o INEX só roda se o PDF trouxer a data — no selo gov.br
    ou no fecho ('Itajaí SC, 13 de julho de 2026') — e ela não for futura ([RW-0004])."""
    if not data["emissao"]:
        console.print(
            f"[yellow]Pulando {pdf.name}: sem data de emissão no PDF (nem selo gov.br, "
            f"nem fecho 'Itajaí SC, <dia> de <mês> de <ano>').[/yellow]"
        )
        return False
    hoje = date.today()
    d = datetime.strptime(data["emissao"], "%d/%m/%Y").date()
    if d > hoje:
        console.print(
            f"[yellow]Pulando {pdf.name}: emissão {data['emissao']} é futura "
            f"(hoje é {hoje:%d/%m/%Y}) — a publicação não aceita ([RW-0004]).[/yellow]"
        )
        return False
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description="Fluxo guiado de INEX (e-Publica)")
    parser.add_argument(
        "--workers", type=int, default=1, help="INEX processados em paralelo (threads)"
    )
    # O navegador só faz o login e fecha — não há passo para "assistir". A flag fica
    # (oculta) só para depurar o próprio login, que é a única parte ainda em Playwright.
    parser.add_argument("--show", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "filtro", nargs="?", help="Processa só os INEX cujo número contém este texto (ex.: 012)"
    )
    args = parser.parse_args(argv)

    cfg = load_cfg("INEX/info.toml")

    console.print()
    banner()

    while True:
        console.print()
        render_menu()
        choice = Prompt.ask(
            "[bold]Escolha[/bold]", choices=list(STEPS) + ["0"], default="0", show_choices=False
        )
        if choice == "0":
            console.print("[dim]Até logo.[/dim]")
            return

        st = STEPS[choice]
        if getattr(st.module, "STUB", False):
            console.print(f"[yellow]⚠ {st.label}: ainda não implementado.[/yellow]")
            continue

        dates = prompt_dates(st.dates)
        if getattr(st.module, "ASK_PARCELAS", False):
            dates["num_parcelas"] = prompt_parcelas()
        # O filtro "o selo precisa estar no PDF do INEX e não ser futuro" só se aplica
        # quando alguma data do INEX vai SAIR do PDF: se o passo não usa nenhuma (Passo 3)
        # ou se todas foram digitadas, o selo é irrelevante e filtrar descartaria INEX
        # prontos por causa de um campo que ninguém vai ler.
        exige_emissao = any(c in st.dates and c not in dates for c in _DO_PDF_INEX)
        items = load_items(args.filtro, exige_emissao)
        if not items:
            console.print("[red]Nenhum INEX encontrado em INEX/solicitacoes/[/red]")
            continue

        workers = resolve_workers(args, st, len(items))
        console.print()
        show_summary(st, items, dates, cfg, workers)
        if not Confirm.ask("Prosseguir?", default=True):
            console.print("[dim]Cancelado.[/dim]")
            continue

        console.print()
        run_step(
            st.module.process_one,
            items,
            cfg,
            dates=dates,
            label=st.label,
            workers=workers,
            headless=not args.show,
        )


if __name__ == "__main__":
    main()
