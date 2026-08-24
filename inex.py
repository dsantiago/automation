"""inex.py — entrada guiada do fluxo INEX (e-Publica).

  uv run inex.py [--workers N] [filtro]

TUI (rich) com menu de 6 passos. Após escolher, pergunta a(s) data(s) do passo,
mostra um painel de confirmação e roda o passo sobre os INEX de INEX/solicitacoes/.
Os passos são independentes — cada um localiza no sistema os artefatos do passo
anterior por chaves determinísticas.

  1 Fornecedor       cadastra o credor + habilitações (pasta CNDs)
  2 Solicitação      cria + libera a solicitação
  3 Inexigibilidade  cria o processo (documentos, participante, textos, configurações)
  4 Liberar Inex     libera o processo
  5 Homologação      publica + envelopes + julgar + adjudicar
  6 Contratação      contrato + texto + publicação

A escolha aceita **um passo** (`4`) ou uma **sequência contígua** (`1-6`, `2,3,4`), que
roda os passos em ordem por INEX. Não dá para pular etapa: cada passo procura no sistema
o que o anterior criou, então buraco no meio é recusado no menu (ver `parse_escolha`).
O antigo "Passo 6 — Tudo" virou simplesmente o intervalo `1-6`.

Todos os passos rodam por **HTTP direto** (`src/inex_api.py`, `src/fornecedor_api.py`);
o navegador só faz o login. Por isso `--workers N` distribui os INEX entre N threads —
inclusive numa sequência, em que cada worker leva um INEX inteiro.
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

from src.extract_inex import find_contrato_pdf, find_inex_pdfs, process_contrato, process_pdf
from src.config import load_cfg
from src.session import (
    DATAS_CONTRATO,
    DATAS_INEX,
    DATAS_VIGENCIA,
    FUTURO_OK,
    mais_um_ano,
    run_step,
)
from src.steps import (
    contratacao,
    fornecedor,
    homologacao,
    inexigibilidade,
    liberar,
    sequencia,
    solicitacao,
)

console = Console()

# label  : nome exibido
# module : módulo do passo (expõe process_one e, se stub, STUB=True)
# dates  : campos de data a perguntar (padrão = hoje); chegam em dates[campo]
# batch  : True se faz sentido rodar em lote/paralelo
# desc   : descrição curta para o menu
Step = namedtuple("Step", "label module dates batch desc")

STEPS = {
    "1": Step("Fornecedor", fornecedor, [], True, "cadastra o credor + habilitações (pasta CNDs)"),
    "2": Step("Solicitação", solicitacao, ["emissao_inex"], True, "cria e libera a solicitação"),
    "3": Step("Inexigibilidade", inexigibilidade, ["emissao_inex"], True, "cria o processo (sem liberar)"),
    "4": Step("Liberar Inex", liberar, [], True, "libera o processo (lento)"),
    "5": Step("Homologação", homologacao, ["assinatura_inex", "publicacao_inex"], True, "publica + envelope + julgar + adjudicar"),
    "6": Step("Contratação", contratacao, [*DATAS_CONTRATO, *DATAS_VIGENCIA], True, "contratar (wizard 5 etapas)"),
}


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


def parse_escolha(texto: str, validos: list[str]) -> tuple[list[str], str | None]:
    """'4' | '2-4' | '2,3,4' → ['2','3','4']. Devolve (passos, erro).

    Os passos são elos de uma corrente: cada um localiza no e-Publica o artefato do
    anterior (a solicitação LIBERADA, o processo pelo número). Rodar 2 e 4 sem o 3 faria
    o 4 procurar um processo que ninguém liberou — então buraco no meio é recusado aqui,
    com a mensagem dizendo qual passo falta, em vez de estourar lá na frente.

    O começo é livre: `4-6` é legítimo (retomar um lote que parou na liberação).
    """
    bruto = re.sub(r"\s+", "", texto or "")
    if not bruto:
        return [], "escolha vazia"

    if "-" in bruto:
        pontas = bruto.split("-")
        if len(pontas) != 2 or not all(p in validos for p in pontas):
            return [], f"intervalo inválido: {texto!r} — use algo como 2-4"
        ini, fim = int(pontas[0]), int(pontas[1])
        if ini > fim:
            return [], f"o intervalo {texto!r} está invertido — use {fim}-{ini}"
        return [str(n) for n in range(ini, fim + 1)], None

    partes = bruto.split(",")
    invalidos = [p for p in partes if p not in validos]
    if invalidos:
        return [], f"passo inexistente: {', '.join(invalidos)}"

    numeros = sorted({int(p) for p in partes})
    faltando = [n for n in range(numeros[0], numeros[-1] + 1) if n not in numeros]
    if faltando:
        nomes = ", ".join(f"{n} {STEPS[str(n)].label}" for n in faltando)
        return [], (f"não dá para pular etapa: falta {nomes}. Os passos são sequenciais "
                    f"— cada um procura no sistema o que o anterior criou")
    return [str(n) for n in numeros], None


def montar_plano(chaves: list[str]) -> Step:
    """Um Step só, representando a escolha — seja ela um passo ou um intervalo.

    Assim o resto do fluxo (datas, parcelas, resumo, runner) não precisa saber se o
    usuário pediu um passo ou seis.
    """
    if len(chaves) == 1:
        return STEPS[chaves[0]]

    passos = [(f"{k} · {STEPS[k].label}", STEPS[k].module) for k in chaves]
    titulo = f"{chaves[0]}→{chaves[-1]}"
    # União ORDENADA das datas de cada passo: a ordem das perguntas segue a ordem de
    # execução, e o dedup evita perguntar `emissao_inex` duas vezes (Solicitação e
    # Inexigibilidade usam a mesma).
    datas: list[str] = []
    for k in chaves:
        datas.extend(c for c in STEPS[k].dates if c not in datas)
    return Step(
        label=f"Passos {titulo}",
        module=sequencia.montar(passos, titulo),
        dates=datas,
        batch=all(STEPS[k].batch for k in chaves),
        desc=" → ".join(STEPS[k].label for k in chaves),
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
    console.print(
        "  [dim]Um passo ([/dim][cyan]4[/cyan][dim]) ou uma sequência contígua "
        "([/dim][cyan]1-6[/cyan][dim], [/dim][cyan]2,3,4[/cyan][dim]) — "
        "sem pular etapa.[/dim]"
    )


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

# No painel a data já vai ao lado, então a fonte pode vir mais curta que no prompt —
# lá "mais recente" é o que explica os DOIS selos do contrato (fornecedor + FCI).
_FONTES_CURTAS = {c: "selo do PDF do contrato" for c in DATAS_CONTRATO}

# As que dependem do PDF do INEX — já vêm resolvidas no `items` (process_pdf roda na
# abertura do menu), então o painel mostra o valor direto.
_DO_PDF_INEX = ("emissao_inex", "assinatura_inex", "publicacao_inex")

# As do contrato saem de OUTRO PDF, que o Passo 5 só lê quando roda. Para o painel não
# mostrar a regra onde já dá para mostrar o valor, ele faz uma pré-leitura — mas ler o
# selo custa ~0,5s por pasta, e num lote grande isso trava a confirmação. Acima deste
# número o resumo volta a exibir a regra.
MAX_PRELEITURA_CONTRATOS = 30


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


def _preler_contratos(items) -> list:
    """Data de assinatura do contrato de cada INEX (selo gov.br mais recente do PDF),
    ou None onde não der para ler. Só para o painel — o Passo 5 relê na hora de usar,
    então uma falha aqui não pode derrubar o menu."""
    assinaturas = []
    for d in items:
        try:
            pdf = find_contrato_pdf(d["folder"])
            assinaturas.append(process_contrato(pdf).get("assinatura") if pdf else None)
        except Exception:  # noqa: BLE001 — PDF só-imagem, sem selo, ilegível…
            assinaturas.append(None)
    return assinaturas


def _resumo_contrato(items, dates) -> dict:
    """{campo: valor} das datas que saem do PDF do contrato, para o painel. Dict vazio
    = não deu para resolver (lote grande, PDF faltando ou sem data), e o painel cai de
    volta na regra. Espelha `get_data_contrato`/`get_vigencia` de src/session.py: as
    três do contrato são a assinatura, o início da vigência é ela (ou o digitado) e o
    fim é o início + 1 ano."""
    if not items or len(items) > MAX_PRELEITURA_CONTRATOS:
        return {}
    with console.status("[dim]lendo o selo dos PDFs de contrato…[/dim]"):
        assinaturas = _preler_contratos(items)
    if any(a is None for a in assinaturas):
        return {}
    unicas = set(assinaturas)
    assinatura = unicas.pop() if len(unicas) == 1 else "varia por INEX"
    inicio = dates.get("inicio_vigencia") or assinatura
    fim = mais_um_ano(inicio) if inicio != "varia por INEX" else inicio
    return {
        "emissao_contrato": assinatura,
        "assinatura_contrato": assinatura,
        "publicacao_contrato": assinatura,
        "inicio_vigencia": inicio,
        "fim_vigencia": fim,
    }


def _origem_data(campo, items, dates, contrato) -> str:
    """Como esta data será resolvida, para o painel de confirmação.

    Ordem: digitada (mostra o valor), lida do PDF do INEX (já veio no `items`), lida do
    PDF do contrato (`contrato`, pré-lido por `_resumo_contrato`) e, se nada disso deu,
    a regra — que é como o Passo 5 vai resolvê-la na hora de rodar.
    """
    if campo in dates:
        return str(dates[campo])
    if campo in _DO_PDF_INEX:
        valores = {d["emissao"] for d in items}
        valor = valores.pop() if len(valores) == 1 else "varia por INEX"
        return f"{valor}  [dim](selo do PDF do INEX)[/dim]"
    if campo in contrato:
        fonte = _FONTES_CURTAS.get(campo, _FONTES_AUTO[campo])
        return f"{contrato[campo]}  [dim]({fonte})[/dim]"
    return f"[dim]{_FONTES_AUTO[campo]}[/dim]"


def show_summary(st, items, dates, cfg, workers):
    nums = ", ".join(d["numero_inex"] for d in items[:8])
    if len(items) > 8:
        nums += f" … (+{len(items) - 8})"
    linhas = [f"[bold]Passo[/bold]    {st.label} — [dim]{st.desc}[/dim]",
              f"[bold]INEX[/bold]     {len(items)}  [dim]({nums})[/dim]"]

    # As do contrato só valem a pré-leitura se o passo escolhido as usa (1–4 não usam).
    contrato = (
        _resumo_contrato(items, dates)
        if any(c in st.dates for c in (*DATAS_CONTRATO, *DATAS_VIGENCIA))
        else {}
    )

    # Uma linha por data — são até 8, e enfileiradas numa linha só nada se lê.
    rotulo = "[bold]Datas[/bold]   "
    for campo in st.dates:
        linhas.append(
            f"{rotulo} [cyan]{campo:21}[/cyan]{_origem_data(campo, items, dates, contrato)}"
        )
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
        choice = Prompt.ask("[bold]Escolha[/bold]", default="0", show_default=False)
        if re.sub(r"\s+", "", choice or "") in ("0", ""):
            console.print("[dim]Até logo.[/dim]")
            return

        chaves, erro = parse_escolha(choice, list(STEPS))
        if erro:
            console.print(f"  [red]{erro}[/red]")
            continue

        stubs = [k for k in chaves if getattr(STEPS[k].module, "STUB", False)]
        if stubs:
            nomes = ", ".join(STEPS[k].label for k in stubs)
            console.print(f"[yellow]⚠ {nomes}: ainda não implementado.[/yellow]")
            continue

        st = montar_plano(chaves)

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
