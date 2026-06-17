"""Runner genérico de passo: login-once, loop sobre os INEX, tabela de resumo,
screenshot em falha e paralelismo opcional por workers. Agnóstico de passo —
recebe o callable `process_one(page, data, cfg, dates)`."""
import importlib
import time

from playwright.sync_api import sync_playwright
from rich.console import Console
from rich.table import Table

from src.login import login
from src.ui import abandon_dirty_form, apply_config

console = Console()


def _login_with_retry(page) -> None:
    for attempt in range(3):
        try:
            login(page)
            return
        except Exception:
            if attempt == 2:
                raise
            page.wait_for_timeout(4_000)


def _process_chunk(process_one, items, cfg, dates, *, headless=True, tag=""):
    """Loga uma vez e processa uma lista de INEX em sequência. Retorna lista de
    (numero, ok: bool, detail: str, elapsed: float)."""
    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        page = browser.new_page()
        _login_with_retry(page)
        apply_config(cfg)  # empurra o info.toml aos globais (necessário por processo)
        for data in items:
            console.rule(
                f"[bold cyan]{tag}INEX {data['numero_inex']} · "
                f"{data['contratado']} · {data['valor_total']}[/bold cyan]"
            )
            t0 = time.time()
            try:
                process_one(page, data, cfg, dates)
                dt = time.time() - t0
                results.append((data["numero_inex"], True, "", dt))
                console.print(f"  [green]✓ {tag}OK[/green] [dim]({dt:.0f}s)[/dim]")
            except Exception as e:  # noqa: BLE001
                dt = time.time() - t0
                results.append((data["numero_inex"], False, str(e), dt))
                console.print(f"  [red]✗ {tag}Falhou: {e}[/red] [dim]({dt:.0f}s)[/dim]")
                slug = (data["numero_inex"] or "x").replace("/", "_")
                try:
                    page.screenshot(path=f"debug_{tag}{slug}.png".replace("·", ""), full_page=True)
                except Exception:
                    pass
                try:
                    abandon_dirty_form(page)
                except Exception:
                    pass
        browser.close()
    return results


def _worker(payload):
    """Entry point de cada processo paralelo (picklable + top-level). `process_one`
    chega como (módulo, nome) e é reimportado aqui."""
    ref, chunk, cfg, dates, wid = payload
    mod_name, fn_name = ref
    process_one = getattr(importlib.import_module(mod_name), fn_name)
    time.sleep(wid * 4)  # escalona os logins p/ não logar todos ao mesmo tempo
    return _process_chunk(process_one, chunk, cfg, dates, headless=True, tag=f"w{wid}·")


def run_step(process_one, items, cfg, *, dates, label, workers=1, headless=True):
    workers = max(1, workers)
    total_start = time.time()
    results: list[tuple] = []
    if workers > 1 and len(items) > 1:
        from concurrent.futures import ProcessPoolExecutor

        ref = (process_one.__module__, process_one.__name__)
        chunks = [items[i::workers] for i in range(workers)]
        chunks = [c for c in chunks if c]
        with ProcessPoolExecutor(max_workers=len(chunks)) as ex:
            futs = [ex.submit(_worker, (ref, chunk, cfg, dates, i)) for i, chunk in enumerate(chunks)]
            for f in futs:
                results.extend(f.result())
    else:
        results = _process_chunk(process_one, items, cfg, dates, headless=headless)
    _print_summary(label, results, time.time() - total_start, workers)
    return results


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
