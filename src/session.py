"""Runner genérico de passo: login-once, loop sobre os INEX, tabela de resumo e
paralelismo por workers. Agnóstico de passo — recebe `process_one(page, data, cfg,
dates, *, client)`.

**Os 5 passos do INEX rodam por HTTP** (`src/inex_api.py`). O navegador serve só para
o login: os endpoints de autenticação têm gate anti-bot que barra httpx, mas os
`/secure/` aceitam o JWT que o SPA guarda no localStorage. Então o runner loga uma vez
headless, exporta o token, **fecha o browser** e o resto é httpx puro.

Isso muda o paralelismo: antes cada worker era um PROCESSO com seu próprio Chromium e
seu próprio login (memória proibia mais que uns poucos); agora são THREADS dividindo um
`httpx.Client` (thread-safe), então dá para rodar dezenas de INEX ao mesmo tempo — o
mesmo desenho do `run_liquidacao.py`.

O parâmetro `page` continua na assinatura do `process_one` (hoje sempre `None`) para não
quebrar passos que ainda queiram um navegador.
"""
import contextvars
import inspect
import time
from datetime import date, datetime

from playwright.sync_api import sync_playwright
from rich.console import Console
from rich.table import Table

from src.api import make_client
from src.login import ALIAS, login
from src.ui import apply_config

console = Console()

# O cliente HTTP autenticado da execução. Em contextvar (e não em parâmetro) para que
# threads herdem sem mudar a assinatura pública do runner.
_CLIENT: contextvars.ContextVar = contextvars.ContextVar("epublica_client", default=None)


# ---------------------------------------------------------------------------
# Datas — modelo de 8 campos
# ---------------------------------------------------------------------------
#
# Cada ATO tem sua própria data, em vez de uma emissão servindo a tudo. Todas podem
# ser digitadas (o digitado sempre vence) ou obtidas do selo gov.br do PDF do ato:
#
#   emissao_inex        \
#   assinatura_inex      >  selo do PDF do INEX
#   publicacao_inex     /
#   emissao_contrato    \
#   assinatura_contrato  >  selo MAIS RECENTE do PDF do contrato (são 2: fornecedor
#   publicacao_contrato /   e a contra-assinatura da FCI — só a 2ª fecha o contrato)
#   inicio_vigencia     =  assinatura_contrato
#   fim_vigencia        =  assinatura_contrato + 1 ano
#
# Antes existiam só `emissao` (usada nos Passos 1–4 E como emissão do contrato) e
# `assinatura`. Era isso que fazia a emissão do contrato sair com a data do INEX.
DATAS_INEX = ("emissao_inex", "assinatura_inex", "publicacao_inex")
DATAS_CONTRATO = ("emissao_contrato", "assinatura_contrato", "publicacao_contrato")
DATAS_VIGENCIA = ("inicio_vigencia", "fim_vigencia")

# Só o fim da vigência pode ser futuro; os demais atos já aconteceram, e data futura
# faz a publicação falhar com [RW-0004].
FUTURO_OK = frozenset({"fim_vigencia"})


def _validar(campo: str, valor: str, origem: str) -> str:
    if campo in FUTURO_OK:
        return valor
    if datetime.strptime(valor, "%d/%m/%Y").date() > date.today():
        raise RuntimeError(
            f"{origem}: {campo} {valor} é futura — o e-Publica não aceita ([RW-0004])."
        )
    return valor


def get_data_inex(campo: str, data, cfg, dates) -> str:
    """Uma das datas do INEX, em ordem de precedência:

      dates[campo]    — o usuário optou por digitar (vale para o run todo)
      data['emissao'] — selo gov.br do PDF do INEX (varia por item)
      cfg.emissao     — fallback do info.toml

    O `dates` vale para o run inteiro; a data do PDF chega pelo `data`, que é por INEX.
    """
    valor = dates.get(campo) or data.get("emissao") or cfg.emissao
    if not valor:
        raise RuntimeError(f"INEX {data['numero_inex']}: sem data para {campo}")
    return _validar(campo, valor, f"INEX {data['numero_inex']}")


def get_data_contrato(campo: str, contrato, dates) -> str:
    """Uma das datas do contrato: a digitada vence; senão o selo gov.br mais recente do
    PDF do contrato (sem selo, o fecho 'Itajaí (SC), 2 de junho de 2026')."""
    valor = dates.get(campo) or contrato.get("assinatura")
    if not valor:
        raise RuntimeError(
            f"{contrato['filename']}: sem data para {campo} (nem selo gov.br, nem fecho "
            f"'Itajaí (SC), <dia> de <mês> de <ano>') — rode informando a data."
        )
    return _validar(campo, valor, contrato["filename"])


def mais_um_ano(valor: str) -> str:
    """'02/06/2026' → '02/06/2027' (29/02 cai em 28/02)."""
    d = datetime.strptime(valor, "%d/%m/%Y").date()
    try:
        return d.replace(year=d.year + 1).strftime("%d/%m/%Y")
    except ValueError:  # 29/02
        return d.replace(year=d.year + 1, day=28).strftime("%d/%m/%Y")


def get_vigencia(assinatura_contrato: str, dates) -> tuple[str, str]:
    """(início, fim) da vigência: as digitadas vencem; senão o início = assinatura do
    CONTRATO e o fim = **início + 1 ano**.

    O fim deriva do INÍCIO, não da assinatura: a vigência é um período de um ano contado
    de quando ela começa. Enquanto o início era sempre a assinatura os dois davam no
    mesmo; com o início informável à parte, derivar da assinatura encurtava a vigência
    pela diferença entre as duas datas (início 14/07 e fim 13/07 do ano seguinte).
    """
    inicio = _validar("inicio_vigencia", dates.get("inicio_vigencia") or assinatura_contrato,
                      "contrato")
    fim = dates.get("fim_vigencia") or mais_um_ano(inicio)
    return inicio, fim


def call_step(process_one, page, data, cfg, dates, client=None):
    """Chama um `process_one` passando `client` só se ele declarar esse parâmetro.

    É o que permite os dois mundos coexistirem durante a migração: passos já em HTTP
    (ex.: `src/steps/liberar.py`) pedem `client`; os que ainda dirigem o navegador
    mantêm a assinatura `(page, data, cfg, dates)`. Usado pelo runner e pelo Passo 6,
    que encadeia os passos por conta própria.
    """
    kwargs = {}
    if "client" in inspect.signature(process_one).parameters:
        kwargs["client"] = client
    return process_one(page, data, cfg, dates, **kwargs)


def _login_with_retry(page) -> None:
    for attempt in range(3):
        try:
            login(page)
            return
        except Exception:
            if attempt == 2:
                raise
            page.wait_for_timeout(4_000)


def _process_chunk(process_one, items, cfg, dates, *, tag=""):
    """Loga uma vez e processa uma lista de INEX em sequência. Retorna lista de
    (numero, ok: bool, detail: str, elapsed: float)."""
    results = []
    for data in items:
        console.rule(
            f"[bold cyan]{tag}INEX {data['numero_inex']} · "
            f"{data['contratado']} · {data['valor_total']}[/bold cyan]"
        )
        t0 = time.time()
        try:
            call_step(process_one, None, data, cfg, dates, _CLIENT.get())
            dt = time.time() - t0
            results.append((data["numero_inex"], True, "", dt))
            console.print(f"  [green]✓ {tag}OK[/green] [dim]({dt:.0f}s)[/dim]")
        except Exception as e:  # noqa: BLE001
            dt = time.time() - t0
            results.append((data["numero_inex"], False, str(e), dt))
            console.print(f"  [red]✗ {tag}Falhou: {e}[/red] [dim]({dt:.0f}s)[/dim]")
    return results


def run_step(process_one, items, cfg, *, dates, label, workers=1, headless=True):
    workers = max(1, workers)
    total_start = time.time()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        page = browser.new_page()
        _login_with_retry(page)
        client = make_client(page, alias=ALIAS)
        apply_config(cfg)  # empurra o info.toml aos globais dos módulos legados
        browser.close()  # o resto é 100% HTTP

        _CLIENT.set(client)
        results: list[tuple] = []
        if workers > 1 and len(items) > 1:
            from concurrent.futures import ThreadPoolExecutor

            chunks = [items[i::workers] for i in range(workers)]
            chunks = [c for c in chunks if c]
            with ThreadPoolExecutor(max_workers=len(chunks)) as ex:
                futs = [
                    ex.submit(_thread_chunk, process_one, chunk, cfg, dates, client, i)
                    for i, chunk in enumerate(chunks)
                ]
                for f in futs:
                    results.extend(f.result())
        else:
            results = _process_chunk(process_one, items, cfg, dates)


    _print_summary(label, results, time.time() - total_start, workers)
    return results


def _thread_chunk(process_one, chunk, cfg, dates, client, wid):
    """Um worker = uma thread compartilhando o mesmo cliente HTTP autenticado."""
    _CLIENT.set(client)
    return _process_chunk(process_one, chunk, cfg, dates, tag=f"w{wid}·")


def _print_summary(label, results, total, workers):
    n_ok = sum(1 for _, ok, _, _ in results if ok)
    n_fail = len(results) - n_ok
    table = Table(title=f"{label} — Resumo")
    table.add_column("INEX", style="bold")
    table.add_column("Status")
    table.add_column("Detalhe")
    for numero, ok, detail, _ in results:
        if ok:
            table.add_row(numero, "[green]OK[/green]", "")
        else:
            table.add_row(numero, "[red]Falhou[/red]", detail[:60])
    console.print()
    console.print(table)
    if results:
        console.print(
            f"\n[dim]Total: {total:.1f}s · {len(results)} INEX "
            f"({n_ok} ok, {n_fail} falhou) · workers={workers}[/dim]"
        )
