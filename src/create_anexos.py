"""
Add Anexos (attachments) to convênios on itajai.e-publica.net.

For every PDF in EMISSOES/, derives the convênio número, opens it,
navigates to Dados Complementares → Anexos, and creates a new anexo
with Nome = "PLANO DE TRABALHO <numero/ano>" (TEC-/TEC-TEST<N>- prefix
stripped). The uploaded file is the matching plano de trabalho PDF
from PLANO-TRABALHO/, located by filename prefix on the doc number
(e.g. "101" → PLANO-TRABALHO/101_TEC-PLANO_DE_TRABALHO_...pdf).
"""

import argparse
import re
import sys
import time
import tomllib
from pathlib import Path

from playwright.sync_api import sync_playwright
from rich.console import Console
from rich.table import Table

from src.create_convenio import dismiss_blocking_dialogs, save_form, wait_ready
from src.extract_pdf import process_pdf
from src.login import ALIAS, login

console = Console()

EMISSAO_TABLE_URL = (
    f"https://itajai.e-publica.net/epublica/web/#/{ALIAS}"
    "/gru/secure/convenio/emissaoTable"
)

PLANO_TRABALHO_DIR = Path("PLANO-TRABALHO")


def strip_prefix(numero: str) -> str:
    """TEC-TEST11-101/2026 → 101/2026, TEC-101/2026 → 101/2026."""
    return re.sub(r"^TEC-(?:TEST\d+-)?", "", numero)


def find_plano_trabalho_pdf(numero: str) -> Path | None:
    """Find a PDF in PLANO_TRABALHO_DIR whose leading digit run equals the
    doc number from `numero` (numeric match, so '90' matches '090_...pdf'
    and vice versa). Returns None if no match; if multiple match, logs a
    warning and returns the alphabetically first one."""
    doc_num = strip_prefix(numero).split("/", 1)[0].strip()
    try:
        target = int(doc_num)
    except ValueError:
        return None
    prefix_re = re.compile(r"^(\d+)(?:\D|$)")
    matches = sorted(
        p for p in PLANO_TRABALHO_DIR.iterdir()
        if p.is_file() and p.suffix.lower() == ".pdf"
        and (m := prefix_re.match(p.name)) and int(m.group(1)) == target
    )
    if not matches:
        return None
    if len(matches) > 1:
        names = ", ".join(p.name for p in matches)
        console.print(f"  [yellow]⚠ Multiple plano PDFs matched {doc_num}: {names}; using first[/yellow]")
    return matches[0]


def find_and_open_convenio(page, numero):
    """Search for a convênio by número and double-click to open it."""
    page.goto(EMISSAO_TABLE_URL, wait_until="commit", timeout=60_000)
    wait_ready(page)
    page.wait_for_selector("li.action-item-main", timeout=15_000)
    page.wait_for_timeout(1_000)

    search_input = page.locator("input[placeholder='Buscar em todos']")
    search_input.first.click(click_count=3)
    search_input.first.press("Backspace")
    page.wait_for_timeout(300)
    search_input.first.press_sequentially(numero, delay=50)
    search_input.first.press("Enter")
    page.wait_for_timeout(2_000)

    found = page.evaluate(f"""() => {{
        const rows = document.querySelectorAll('table tbody tr');
        for (let i = 0; i < rows.length; i++) {{
            if (rows[i].textContent.includes('{numero}')) {{
                return {{ found: true, index: i }};
            }}
        }}
        return {{ found: false }};
    }}""")

    if not found.get("found"):
        return False

    page.locator("table tbody tr").nth(found["index"]).locator("td").first.dblclick()
    for _ in range(30):
        page.wait_for_timeout(500)
        if "emissaoView" in page.url:
            break
    page.wait_for_timeout(1_000)
    return True


def navigate_to_anexos(page):
    """Click Anexos in the right-sidebar action panel."""
    clicked = page.evaluate("""() => {
        const items = [...document.querySelectorAll('li.action-item')];
        const target = items.find(el => el.innerText.trim() === 'Anexos');
        if (!target) return false;
        target.click();
        return true;
    }""")
    if not clicked:
        raise RuntimeError("Anexos sidebar item not found")
    for _ in range(30):
        page.wait_for_timeout(500)
        if "anexoTable" in page.url:
            break
    page.wait_for_timeout(1_000)


def has_existing_anexo(page):
    """Return True if the Anexos table already has at least one row."""
    page.wait_for_timeout(500)
    return page.evaluate("""() => {
        const body = document.body.innerText;
        if (body.includes('Sem dados para exibir')) return false;
        if (body.includes('Faça uma pesquisa')) return false;
        const rows = [...document.querySelectorAll('table tbody tr')]
            .filter(r => r.querySelectorAll('td').length > 0 && r.innerText.trim().length > 0);
        return rows.length > 0;
    }""")


def open_new_form(page):
    """Click Novo (+) in the right sidebar."""
    clicked = page.evaluate("""() => {
        const btn = document.querySelector('li.action-item-main[uib-tooltip="Novo"]');
        if (!btn) return false;
        btn.click();
        return true;
    }""")
    if not clicked:
        raise RuntimeError("Novo action not found in right sidebar")
    for _ in range(30):
        page.wait_for_timeout(500)
        if "anexoView" in page.url:
            break
    page.wait_for_timeout(1_000)


def fill_and_upload(page, nome, pdf_path):
    """Fill Nome and upload the PDF via bootstrap-fileinput.
    Returns 'ok' or 'upload_failed'."""
    nome_escaped = nome.replace("'", "\\'")
    page.evaluate(f"""() => {{
        const el = document.querySelector("input[ng-model='model.anexo.nome']");
        if (el) {{
            el.focus();
            el.value = '';
            el.value = '{nome_escaped}';
            el.dispatchEvent(new Event('input', {{ bubbles: true }}));
        }}
    }}""")
    page.wait_for_timeout(500)

    # Upload via the visible "Selecionar" button so the widget's change handlers run
    # (set_input_files() bypasses the wrapper and ng-model stays unset).
    page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
    page.wait_for_timeout(300)
    try:
        with page.expect_file_chooser(timeout=10_000) as fc_info:
            page.locator(".epublica-fileinput .btn-file, .fileinput .btn-file").first.click()
        fc_info.value.set_files(str(pdf_path.resolve()))
    except Exception as e:
        console.print(f"  [red]Upload failed: file chooser did not open ({e})[/red]")
        return "upload_failed"
    page.wait_for_timeout(2_000)

    uploaded = page.evaluate("""() => {
        const widget = document.querySelector('.epublica-fileinput, .fileinput');
        if (!widget) return false;
        const fnEl = widget.querySelector('.fileinput-filename');
        const filenameShown = fnEl && fnEl.innerText.trim().length > 0;
        const widgetExists = widget.classList.contains('fileinput-exists');
        const input = widget.querySelector('input[type="file"]');
        const ngFilled = input && input.classList.contains('ng-not-empty');
        return filenameShown || widgetExists || ngFilled;
    }""")
    if not uploaded:
        console.print(f"  [red]Upload failed: {pdf_path.name} did not register in widget[/red]")
        return "upload_failed"
    return "ok"


def abandon_dirty_form(page):
    """Navigate away from a dirty form, dismissing the unsaved-changes guard."""
    page.evaluate("() => { window.onbeforeunload = null; }")
    page.goto(EMISSAO_TABLE_URL, wait_until="commit", timeout=60_000)
    try:
        sim_btn = page.get_by_role("button", name="Sim")
        if sim_btn.count() > 0 and sim_btn.first.is_visible():
            sim_btn.first.click()
            page.wait_for_timeout(500)
    except Exception:
        pass
    dismiss_blocking_dialogs(page)
    page.wait_for_timeout(1_500)


def process_anexo(page, numero):
    """Process a single convênio.
    Returns: 'created' | 'skipped_exists' | 'skipped_not_found' |
    'skipped_plano_missing' | 'skipped_upload_failed'."""
    dismiss_blocking_dialogs(page)

    plano_pdf = find_plano_trabalho_pdf(numero)
    if plano_pdf is None:
        console.print(f"  [red]No plano PDF found in {PLANO_TRABALHO_DIR}/ for {numero}[/red]")
        return "skipped_plano_missing"

    console.print("  [dim]→ Searching for convênio…[/dim]")
    if not find_and_open_convenio(page, numero):
        return "skipped_not_found"

    console.print("  [dim]→ Navigating to Dados Complementares > Anexos…[/dim]")
    navigate_to_anexos(page)

    console.print("  [dim]→ Checking for existing anexo…[/dim]")
    if has_existing_anexo(page):
        return "skipped_exists"

    console.print("  [dim]→ Opening new anexo form…[/dim]")
    open_new_form(page)

    nome = f"PLANO DE TRABALHO {strip_prefix(numero)}"
    console.print(f"  [dim]→ Filling Nome '{nome}' + uploading {plano_pdf.name}…[/dim]")
    result = fill_and_upload(page, nome, plano_pdf)
    if result != "ok":
        abandon_dirty_form(page)
        return "skipped_upload_failed"

    console.print("  [dim]→ Saving…[/dim]")
    save_form(page, numero)
    return "created"


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="Create Anexos for convênios")
    parser.add_argument("--show", action="store_true", help="Show browser window")
    args = parser.parse_args(argv)

    emissoes_dir = Path("EMISSOES")
    info_path = emissoes_dir / "info.toml"

    if not info_path.exists():
        console.print(f"[red]info.toml not found: {info_path}[/red]")
        sys.exit(1)

    with open(info_path, "rb") as f:
        info = tomllib.load(f)

    test_num = info.get("test")
    prefix = f'TEC-TEST{test_num}-' if test_num else 'TEC-'

    if not PLANO_TRABALHO_DIR.is_dir():
        console.print(f"[red]Folder not found: {PLANO_TRABALHO_DIR}/[/red]")
        sys.exit(1)

    pdf_files = sorted(emissoes_dir.glob("*.pdf"))
    if not pdf_files:
        console.print(f"[red]No PDF files found in {emissoes_dir}[/red]")
        sys.exit(1)

    numeros = [prefix + process_pdf(pdf_path)["doc_number"] for pdf_path in pdf_files]

    console.print(
        f"Found [bold]{len(numeros)}[/bold] convênio(s) to process "
        f"(prefix: [bold]{prefix}[/bold], planos from: [bold]{PLANO_TRABALHO_DIR}/[/bold])\n"
    )

    created = []
    skipped_exists = []
    skipped_not_found = []
    skipped_plano_missing = []
    skipped_upload_failed = []
    failed = []

    total_start = time.time()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.show)
        page = browser.new_page()

        login(page)

        for i, numero in enumerate(numeros, 1):
            console.rule(f"[bold cyan]\\[{i}/{len(numeros)}] {numero}[/bold cyan]")
            item_start = time.time()

            try:
                result = process_anexo(page, numero)
                elapsed = time.time() - item_start
                if result == "created":
                    created.append(numero)
                    console.print(f"  [green]✓ Created[/green] [dim]({elapsed:.1f}s)[/dim]")
                elif result == "skipped_exists":
                    skipped_exists.append(numero)
                    console.print(f"  [yellow]⏭ Skipped — Anexo already exists[/yellow] [dim]({elapsed:.1f}s)[/dim]")
                elif result == "skipped_not_found":
                    skipped_not_found.append(numero)
                    console.print(f"  [yellow]⏭ Skipped — convênio not found[/yellow] [dim]({elapsed:.1f}s)[/dim]")
                elif result == "skipped_plano_missing":
                    skipped_plano_missing.append(numero)
                    console.print(f"  [yellow]⏭ Skipped — plano PDF not found[/yellow] [dim]({elapsed:.1f}s)[/dim]")
                elif result == "skipped_upload_failed":
                    skipped_upload_failed.append(numero)
                    console.print(f"  [yellow]⏭ Skipped — upload widget verification failed[/yellow] [dim]({elapsed:.1f}s)[/dim]")
            except Exception as e:
                elapsed = time.time() - item_start
                failed.append((numero, str(e)))
                console.print(f"  [red]✗ Failed: {e}[/red] [dim]({elapsed:.1f}s)[/dim]")
                try:
                    page.screenshot(path=f"debug_error_anexo_{numero.replace('/', '_')}.png")
                except Exception:
                    pass
                try:
                    abandon_dirty_form(page)
                except Exception:
                    pass

        browser.close()

    total_elapsed = time.time() - total_start

    table = Table(title="Create Anexos — Summary")
    table.add_column("Convênio", style="bold")
    table.add_column("Status")
    table.add_column("Details")
    for n in created:
        table.add_row(n, "[green]Created[/green]", "")
    for n in skipped_exists:
        table.add_row(n, "[yellow]Skipped[/yellow]", "Anexo already exists")
    for n in skipped_not_found:
        table.add_row(n, "[yellow]Skipped[/yellow]", "Convênio not found")
    for n in skipped_plano_missing:
        table.add_row(n, "[yellow]Skipped[/yellow]", f"Plano PDF not found in {PLANO_TRABALHO_DIR}/")
    for n in skipped_upload_failed:
        table.add_row(n, "[yellow]Skipped[/yellow]", "Upload widget verification failed")
    for n, err in failed:
        table.add_row(n, "[red]Failed[/red]", err)

    console.print()
    console.print(table)
    console.print(
        f"\n[dim]Total: {total_elapsed:.1f}s · {len(numeros)} items · "
        f"avg {total_elapsed / len(numeros):.1f}s/item[/dim]"
    )


if __name__ == "__main__":
    main()
