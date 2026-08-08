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
from collections import namedtuple
from datetime import date, datetime, timedelta

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, IntPrompt, Prompt
from rich.table import Table

from src.extract_inex import find_inex_pdfs, process_pdf
from src.config import load_cfg
from src.session import run_step
from src.steps import contratacao, homologacao, inexigibilidade, liberar, solicitacao, tudo

console = Console()

# label  : nome exibido
# module : módulo do passo (expõe process_one e, se stub, STUB=True)
# dates  : campos de data a perguntar (padrão = hoje); chegam em dates[campo]
# batch  : True se faz sentido rodar em lote/paralelo
# desc   : descrição curta para o menu
Step = namedtuple("Step", "label module dates batch desc")

STEPS = {
    "1": Step("Solicitação", solicitacao, ["emissao"], True, "cria e libera a solicitação"),
    "2": Step("Inexigibilidade", inexigibilidade, ["emissao"], True, "cria o processo (sem liberar)"),
    "3": Step("Liberar Inex", liberar, [], True, "libera o processo (lento)"),
    "4": Step("Homologação", homologacao, ["data_publicacao", "data"], True, "publica + envelope + julgar + adjudicar"),
    "5": Step("Contratação", contratacao, ["emissao", "assinatura", "inicio_vigencia", "fim_vigencia"], True, "contratar (wizard 5 etapas)"),
}

# Passo 6 — Tudo: pergunta a emissão (vale p/ os passos 1–4 e a emissão do
# contrato; o venc. da 1ª parcela deriva dela) + as datas do contrato (assinatura,
# início e fim de vigência); o tudo.py expande p/ os campos de cada passo.
# batch=True: com tudo em HTTP, cada worker leva um INEX inteiro (1→5).
STEPS["6"] = Step("Tudo (1→5)", tudo, ["emissao", "assinatura", "inicio_vigencia", "fim_vigencia"], True, "roda todos os passos por INEX")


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


def _mais_um_ano(d: date) -> date:
    try:
        return d.replace(year=d.year + 1)
    except ValueError:  # 29/02
        return d.replace(year=d.year + 1, day=28)


def _date_default(campo: str) -> str:
    """Padrão por campo: 'fim_vigencia' (do contrato) = hoje + 1 ano; demais = hoje − 1
    (data RETROATIVA — é o que faz aparecer as caixas de validação do e-Publica; data
    de hoje não traz a soft-validation)."""
    hoje = date.today()
    base = _mais_um_ano(hoje) if campo == "fim_vigencia" else hoje - timedelta(days=1)
    return base.strftime("%d/%m/%Y")


# Campos de data que PODEM ser futuros: só o fim da vigência (default +1 ano; o
# vencimento da parcela = fim da vigência). Todos os demais (emissao, assinatura,
# inicio_vigencia, data, data_publicacao) precisam ser ≤ hoje — senão a publicação
# falha com [RW-0004] "data não pode ser superior a data atual".
_FUTURO_OK = {"fim_vigencia"}


def _ask_date(campo: str, default: str) -> str:
    """Pergunta uma data e VALIDA o formato dd/mm/aaaa (re-pergunta se inválida);
    normaliza zero à esquerda (ex.: 1/6/2026 → 01/06/2026). Para os campos que não
    podem ser futuros (ver _FUTURO_OK), rejeita data > hoje e re-pergunta."""
    hoje = date.today()
    while True:
        raw = Prompt.ask(f"  [cyan]{campo}[/cyan]", default=default).strip()
        try:
            d = datetime.strptime(raw, "%d/%m/%Y").date()
        except ValueError:
            console.print("  [red]Data inválida — use dd/mm/aaaa.[/red]")
            continue
        if campo not in _FUTURO_OK and d > hoje:
            console.print(
                f"  [red]'{campo}' não pode ser futura (≤ hoje, {hoje:%d/%m/%Y}) — "
                f"a publicação não aceita data futura ([RW-0004]).[/red]"
            )
            continue
        return d.strftime("%d/%m/%Y")


def prompt_dates(campos, do_pdf):
    """Pergunta cada data do passo (Enter = padrão; ver _date_default), validando
    o formato dd/mm/aaaa. As datas marcadas como 'do PDF' não são perguntadas —
    saem do PDF de cada INEX/contrato (ver get_emissao/get_assinatura)."""
    campos = [c for c in campos if not do_pdf.get(c)]
    return {c: _ask_date(c, _date_default(c)) for c in campos}


# Datas que o sistema sabe obter sozinho — do PDF ou derivadas da assinatura.
# Ver get_emissao/get_assinatura/get_vigencia (src/session.py).
_FONTES_AUTO = {
    "emissao": "do PDF do INEX — “Itajaí SC, 13 de julho de 2026”",
    "assinatura": "do PDF do contrato — “Itajaí (SC), 2 de junho de 2026”",
    "inicio_vigencia": "= data de assinatura",
    "fim_vigencia": "= data de assinatura + 1 ano",
}


def prompt_fontes() -> dict:
    """Uma vez por sessão: para cada data, deixar o sistema obter ou digitar.
    Devolve {campo: True se o sistema obtém sozinho}."""
    console.print()
    console.print("  [bold]Origem das datas[/bold]")
    for campo, origem in _FONTES_AUTO.items():
        console.print(f"    [cyan]{campo:16}[/cyan][dim]{origem}[/dim]")
    console.print("  [dim]1 = obter automaticamente · 2 = informar manualmente[/dim]")
    return {
        campo: Prompt.ask(f"  [cyan]{campo}[/cyan]", choices=["1", "2"], default="1") == "1"
        for campo in _FONTES_AUTO
    }


def resolve_workers(args, st, n_items):
    """Workers = INEX processados em paralelo (threads sobre o mesmo cliente HTTP)."""
    workers = max(1, args.workers)
    if st.batch and workers == 1 and n_items > 1:
        workers = IntPrompt.ask("  [cyan]workers[/cyan]", default=1)
    return max(1, workers)


def show_summary(st, items, dates, cfg, workers, show, fontes=None):
    fontes = fontes or {}
    nums = ", ".join(d["numero_inex"] for d in items[:8])
    if len(items) > 8:
        nums += f" … (+{len(items) - 8})"
    campos = [f"{c}={v}" for c, v in dates.items()]
    # Datas obtidas pelo sistema não estão no `dates` (variam por INEX): a emissão
    # já foi extraída e pode ser mostrada com o valor; assinatura e vigência só são
    # resolvidas dentro do Passo 5 (dependem do PDF do contrato) — vai a regra.
    if fontes.get("emissao") and "emissao" in st.dates:
        emissoes = ", ".join(f"{d['numero_inex']}={d['emissao']}" for d in items[:4])
        if len(items) > 4:
            emissoes += " …"
        campos.insert(0, f"emissao (do PDF) {emissoes}")
    for campo in ("assinatura", "inicio_vigencia", "fim_vigencia"):
        if fontes.get(campo) and campo in st.dates:
            campos.append(f"{campo} ({_FONTES_AUTO[campo].lstrip('= ')})")
    campos_txt = ", ".join(campos) or "—"
    prefixo = (
        f"[green]{cfg.test_prefix}[/green]" if cfg.test_prefix else "[bold red]PRODUÇÃO[/bold red]"
    )
    modo = "[yellow]visível (--show)[/yellow]" if show else "headless"
    body = (
        f"[bold]Passo[/bold]    {st.label} — [dim]{st.desc}[/dim]\n"
        f"[bold]INEX[/bold]     {len(items)}  [dim]({nums})[/dim]\n"
        f"[bold]Campos[/bold]   {campos_txt}\n"
        f"[bold]Prefixo[/bold]  {prefixo}\n"
        f"[bold]Workers[/bold]  {workers}    [bold]Modo[/bold]  {modo}"
    )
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
    """No modo 'emissão do PDF', o INEX só roda se o PDF trouxer a data no fecho
    ('Itajaí SC, 13 de julho de 2026') e ela não for futura ([RW-0004])."""
    if not data["emissao"]:
        console.print(
            f"[yellow]Pulando {pdf.name}: sem data de emissão no PDF "
            f"(esperado 'Itajaí SC, <dia> de <mês> de <ano>' no fecho).[/yellow]"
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
    # O navegador só faz o login (headless): não há mais nada para "assistir".
    parser.add_argument("--show", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "filtro", nargs="?", help="Processa só os INEX cujo número contém este texto (ex.: 012)"
    )
    args = parser.parse_args(argv)

    cfg = load_cfg("INEX/info.toml")

    console.print()
    banner()
    fontes = prompt_fontes()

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

        dates = prompt_dates(st.dates, fontes)
        if getattr(st.module, "ASK_PARCELAS", False):
            dates["num_parcelas"] = IntPrompt.ask("  [cyan]num_parcelas[/cyan]", default=1)
        # O filtro "emissão precisa estar no PDF e não ser futura" só faz sentido nos passos
        # que LEEM a emissão. Aplicá-lo aos Passos 3 e 4 descartava INEX prontos para
        # liberar/homologar por causa de um campo que eles nem usam.
        exige_emissao = fontes["emissao"] and "emissao" in st.dates
        items = load_items(args.filtro, exige_emissao)
        if not items:
            console.print("[red]Nenhum INEX encontrado em INEX/solicitacoes/[/red]")
            continue

        workers = resolve_workers(args, st, len(items))
        console.print()
        show_summary(st, items, dates, cfg, workers, args.show, fontes)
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
