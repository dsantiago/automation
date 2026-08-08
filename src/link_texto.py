"""
Link convênios to Textos on itajai.e-publica.net.

Searches for a convênio by número, opens it, navigates to
Dados Complementares > Textos, and creates a new Texto entry.
"""

import argparse
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright
from rich.console import Console
from rich.table import Table

from src.create_convenio import dismiss_blocking_dialogs, fill_ui_select, wait_ready
from src.login import ALIAS, login

console = Console()

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

EMISSAO_TABLE_URL = (
    f"https://itajai.e-publica.net/epublica/web/#/{ALIAS}"
    "/gru/secure/convenio/emissaoTable"
)

TEXTO_TIPO = "02.06.99"  # "02.06.99 Outros"


# ---------------------------------------------------------------------------
# Main automation
# ---------------------------------------------------------------------------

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

    row_idx = found["index"]
    table_row = page.locator("table tbody tr").nth(row_idx)
    table_row.locator("td").first.dblclick()

    for _ in range(30):
        page.wait_for_timeout(500)
        if "emissaoView" in page.url:
            break

    page.wait_for_timeout(1_000)
    return True


def navigate_to_textos(page):
    """Click Dados Complementares > Textos in the right menu."""
    page.locator("a.accordion-toggle").filter(has_text="Dados Complementares").click()
    page.wait_for_timeout(1_000)
    page.locator("li.action-item").filter(has_text="Textos").click()
    page.wait_for_timeout(1_500)


def create_texto(page, numero, pdf_path):
    """Click the + button, fill the Texto form, and upload the PDF.
    Returns 'ok', 'missing_file', or 'upload_failed'."""
    if not pdf_path.exists():
        console.print(f"  [red]PDF file missing on disk: {pdf_path}[/red]")
        return "missing_file"

    dismiss_blocking_dialogs(page)
    page.wait_for_selector("li.action-item-main", timeout=15_000)
    page.evaluate("() => document.querySelector('li.action-item-main').click()")

    for _ in range(30):
        page.wait_for_timeout(500)
        if "textoView" in page.url or "View" in page.url:
            break
    page.wait_for_timeout(1_000)

    # Fill Tipo
    ui_selects = page.locator(".ui-select-container")
    if ui_selects.count() > 0:
        fill_ui_select(page, ui_selects.first, TEXTO_TIPO)
    page.wait_for_timeout(500)

    # Fill Nome
    page.evaluate(f"""() => {{
        const el = document.querySelector("input[id*='nome'], input[id*='Nome']");
        if (el) {{
            el.focus();
            el.value = '';
            el.value = '{numero}';
            el.dispatchEvent(new Event('input', {{ bubbles: true }}));
        }}
    }}""")
    page.wait_for_timeout(500)

    # Upload PDF via the bootstrap-fileinput / AngularJS widget.
    # set_input_files() bypasses the widget's change handlers, leaving the
    # wrapper in fileinput-new state and ng-model unset. Instead, click the
    # visible "Selecionar" button and feed the file via the file chooser
    # event so the widget's own click handler runs and updates ng-model.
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

    # Verify the widget transitioned to the "has file" state.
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


def save_texto(page):
    """Save the Texto form."""
    dismiss_blocking_dialogs(page)
    page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
    page.wait_for_timeout(500)

    salvar = page.get_by_role("button", name="Salvar")
    salvar.last.click()
    page.wait_for_timeout(2_000)

    try:
        modal = page.locator(".modal-content").first
        if modal.is_visible(timeout=3_000):
            checkbox = modal.locator("input[type='checkbox']")
            if checkbox.count() > 0 and checkbox.first.is_visible():
                checkbox.first.check()
                page.wait_for_timeout(300)
            modal.get_by_role("button", name="Confirmar").click()
            page.wait_for_timeout(1_500)
    except Exception:
        pass


def has_existing_textos(page):
    """Check if the textoTable already has entries."""
    page.wait_for_timeout(1_000)

    info = page.evaluate("""() => {
        const text = document.body.innerText;
        return {
            semDados: text.includes('Sem dados para exibir'),
            facaPesquisa: text.includes('Faça uma pesquisa para começar'),
        };
    }""")

    # If "Faça uma pesquisa", trigger search first
    if info.get("facaPesquisa"):
        search_input = page.locator("input[placeholder*='Pesquisar']")
        if search_input.count() > 0:
            search_input.first.click()
            search_input.first.press("Enter")
            page.wait_for_timeout(2_000)
            info = page.evaluate("""() => {
                return { semDados: document.body.innerText.includes('Sem dados para exibir') };
            }""")

    if info.get("semDados"):
        return False
    return True


def abandon_dirty_form(page):
    """Navigate away from a dirty form, dismissing the AngularJS unsaved-changes guard."""
    page.evaluate("() => { window.onbeforeunload = null; }")
    page.goto(EMISSAO_TABLE_URL, wait_until="commit", timeout=60_000)
    # Server-side guard may still render the swal/modal even after we null onbeforeunload
    try:
        sim_btn = page.get_by_role("button", name="Sim")
        if sim_btn.count() > 0 and sim_btn.first.is_visible():
            sim_btn.first.click()
            page.wait_for_timeout(500)
    except Exception:
        pass
    dismiss_blocking_dialogs(page)
    page.wait_for_timeout(2_000)


def process_texto(page, numero, pdf_path):
    """Process a single convênio: open, navigate to Textos, create if needed.
    Returns: 'created', 'skipped_exists', 'skipped_not_found',
    'skipped_pdf_missing', or 'skipped_upload_failed'."""
    dismiss_blocking_dialogs(page)

    console.print("  [dim]→ Searching for convênio…[/dim]")
    if not find_and_open_convenio(page, numero):
        return "skipped_not_found"

    console.print("  [dim]→ Navigating to Dados Complementares > Textos…[/dim]")
    navigate_to_textos(page)

    console.print("  [dim]→ Checking for existing textos…[/dim]")
    if has_existing_textos(page):
        return "skipped_exists"

    console.print(f"  [dim]→ Creating texto (tipo, nome, uploading {pdf_path.name})…[/dim]")
    result = create_texto(page, numero, pdf_path)
    if result != "ok":
        abandon_dirty_form(page)
        return "skipped_pdf_missing" if result == "missing_file" else "skipped_upload_failed"

    console.print("  [dim]→ Saving…[/dim]")
    save_texto(page)
    return "created"


def main(argv=None) -> None:
    from src.extract_pdf import process_pdf
    import tomllib

    parser = argparse.ArgumentParser(description="Link Textos to convênios")
    parser.add_argument("--show", action="store_true", help="Show browser window")
    args = parser.parse_args(argv)

    emissoes_dir = Path("EMISSOES")
    info_path = emissoes_dir / "info.toml"

    with open(info_path, "rb") as f:
        info = tomllib.load(f)

    test_num = info.get("test")
    prefix = f'TEC-TEST{test_num}-' if test_num else 'TEC-'

    pdf_files = sorted(emissoes_dir.glob("*.pdf"))

    if not pdf_files:
        print(f"No PDF files found in {emissoes_dir}")
        sys.exit(1)

    # Build list of (numero, pdf_path) from PDFs
    items = []
    for pdf_path in pdf_files:
        pdf_data = process_pdf(pdf_path)
        numero = prefix + pdf_data["doc_number"]
        items.append((numero, pdf_path))

    console.print(f"Found [bold]{len(items)}[/bold] convênio(s) to process (prefix: [bold]{prefix}[/bold])\n")

    created = []
    skipped_exists = []
    skipped_not_found = []
    skipped_pdf_missing = []
    skipped_upload_failed = []
    failed = []
    timings = []

    total_start = time.time()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.show)
        page = browser.new_page()

        login(page)

        for i, (numero, pdf_path) in enumerate(items, 1):
            console.rule(f"[bold cyan]\\[{i}/{len(items)}] {numero}[/bold cyan]")
            item_start = time.time()

            try:
                result = process_texto(page, numero, pdf_path)
                elapsed = time.time() - item_start
                timings.append(elapsed)
                if result == "created":
                    created.append(numero)
                    console.print(f"  [green]✓ Created[/green] [dim]({elapsed:.1f}s)[/dim]")
                elif result == "skipped_exists":
                    skipped_exists.append(numero)
                    console.print(f"  [yellow]⏭ Skipped — Texto already exists[/yellow] [dim]({elapsed:.1f}s)[/dim]")
                elif result == "skipped_not_found":
                    skipped_not_found.append(numero)
                    console.print(f"  [yellow]⏭ Skipped — convênio not found[/yellow] [dim]({elapsed:.1f}s)[/dim]")
                elif result == "skipped_pdf_missing":
                    skipped_pdf_missing.append(numero)
                    console.print(f"  [yellow]⏭ Skipped — PDF file missing on disk[/yellow] [dim]({elapsed:.1f}s)[/dim]")
                elif result == "skipped_upload_failed":
                    skipped_upload_failed.append(numero)
                    console.print(f"  [yellow]⏭ Skipped — upload widget verification failed[/yellow] [dim]({elapsed:.1f}s)[/dim]")
            except Exception as e:
                elapsed = time.time() - item_start
                timings.append(elapsed)
                failed.append((numero, str(e)))
                console.print(f"  [red]✗ Failed: {e}[/red] [dim]({elapsed:.1f}s)[/dim]")
                try:
                    page.screenshot(path=f"debug_error_texto_{numero.replace('/', '_')}.png")
                except Exception:
                    pass
                # Reset page state for next iteration — defuse any unsaved-changes modal
                try:
                    abandon_dirty_form(page)
                except Exception:
                    pass

        browser.close()

    total_elapsed = time.time() - total_start

    # Print summary
    table = Table(title="Link Texto — Summary")
    table.add_column("Convênio", style="bold")
    table.add_column("Status")
    table.add_column("Details")
    for n in created:
        table.add_row(n, "[green]Created[/green]", "")
    for n in skipped_exists:
        table.add_row(n, "[yellow]Skipped[/yellow]", "Texto already exists")
    for n in skipped_not_found:
        table.add_row(n, "[yellow]Skipped[/yellow]", "Convênio not found")
    for n in skipped_pdf_missing:
        table.add_row(n, "[yellow]Skipped[/yellow]", "PDF file missing on disk")
    for n in skipped_upload_failed:
        table.add_row(n, "[yellow]Skipped[/yellow]", "Upload widget verification failed")
    for n, err in failed:
        table.add_row(n, "[red]Failed[/red]", err)
    console.print()
    console.print(table)
    console.print(f"\n[dim]Total: {total_elapsed:.1f}s · {len(items)} items · avg {total_elapsed / len(items):.1f}s/item[/dim]")


if __name__ == "__main__":
    main()
