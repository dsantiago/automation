"""
Publish convênio Textos on itajai.e-publica.net.

Searches for a convênio by número, navigates to Movimentos > Publicação,
creates a new Publicação entry, links the Texto, and fills publication details.
"""

import argparse
import sys
import time
import tomllib
from pathlib import Path

from playwright.sync_api import sync_playwright
from rich.console import Console
from rich.table import Table

from src.login import ALIAS, login

console = Console()

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

EMISSAO_TABLE_URL = (
    f"https://itajai.e-publica.net/epublica/web/#/{ALIAS}"
    "/gru/secure/convenio/emissaoTable"
)

TIPO_VEICULO = "9"   # "9 - Internet"
VEICULO = "10"       # "10 - Site da Prefeitura de Itajaí"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def dismiss_blocking_dialogs(page):
    """Dismiss any swal2 or modal dialogs that might be blocking the page."""
    page.evaluate("""() => {
        document.querySelectorAll('.swal2-container').forEach(el => el.remove());
        document.querySelectorAll('.modal').forEach(el => {
            if (el.style.display === 'none' || !el.classList.contains('in')) {
                el.remove();
            }
        });
        document.querySelectorAll('.modal-backdrop').forEach(el => el.remove());
        document.body.classList.remove('modal-open', 'swal2-shown');
        document.body.style.overflow = '';
    }""")
    page.wait_for_timeout(300)


def fill_ui_select(page, container, search_text, timeout=5_000):
    """Fill a ui-select dropdown: clear existing value, type to search, pick first match."""
    close_btn = container.locator(".ui-select-match-close, .select2-search-choice-close")
    if close_btn.count() > 0 and close_btn.first.is_visible():
        close_btn.first.click()
        page.wait_for_timeout(300)
    container.click()
    search_input = container.locator("input[type='search']")
    search_input.wait_for(state="visible", timeout=timeout)
    search_input.press_sequentially(search_text, delay=50)
    page.locator(".ui-select-choices-row").first.wait_for(state="visible", timeout=timeout)
    page.locator(".ui-select-choices-row").first.click()


# ---------------------------------------------------------------------------
# Main automation
# ---------------------------------------------------------------------------

def find_and_open_convenio(page, numero):
    """Search for a convênio by número and double-click to open it."""
    page.goto(EMISSAO_TABLE_URL, wait_until="commit", timeout=60_000)
    page.locator(".pg-loading-screen").wait_for(state="hidden", timeout=15_000)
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


def navigate_to_publicacao(page):
    """Click Movimentos > Publicação in the right sidebar."""
    page.locator("a.accordion-toggle").filter(has_text="Movimentos").click()
    page.wait_for_timeout(1_000)
    page.locator("li.action-item").filter(has_text="Publicação").click()
    page.wait_for_timeout(1_500)


def create_publicacao(page, numero, pub_data):
    """Click + and fill the Publicação form."""
    page.wait_for_selector("li.action-item-main", timeout=15_000)
    page.evaluate("() => document.querySelector('li.action-item-main').click()")

    for _ in range(30):
        page.wait_for_timeout(500)
        if "View" in page.url and "publicacao" in page.url.lower():
            break
    page.wait_for_timeout(1_000)

    # Fill Publicação date
    date_fields = page.locator("input[ng-model='$ctrl.inputValue']")
    if date_fields.count() > 0:
        date_fields.first.click(click_count=3)
        date_fields.first.press("Backspace")
        date_fields.first.press_sequentially(pub_data["data_publicacao"], delay=30)
        date_fields.first.press("Tab")
    page.wait_for_timeout(500)

    # Fill Texto (ui-select index 1), Tipo de veículo (index 2), Veículo (index 3)
    ui_selects = page.locator(".ui-select-container")
    fill_ui_select(page, ui_selects.nth(1), numero)
    page.wait_for_timeout(500)
    fill_ui_select(page, ui_selects.nth(2), TIPO_VEICULO)
    page.wait_for_timeout(500)
    fill_ui_select(page, ui_selects.nth(3), VEICULO)
    page.wait_for_timeout(500)

    # Fill Número
    page.evaluate(f"""() => {{
        const inputs = document.querySelectorAll("input[id*='numero'], input[id*='Numero']");
        for (const el of inputs) {{
            if (el.offsetParent !== null && el.type !== 'hidden') {{
                el.focus();
                el.value = '';
                el.value = '{pub_data["numero_publicacao"]}';
                el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                break;
            }}
        }}
    }}""")
    page.wait_for_timeout(500)

    # Fill URL
    url_value = pub_data["url"].replace("'", "\\'")
    page.evaluate(f"""() => {{
        const inputs = document.querySelectorAll("input[id*='url'], input[id*='Url'], input[id*='URL']");
        for (const el of inputs) {{
            if (el.offsetParent !== null && el.type !== 'hidden') {{
                el.focus();
                el.value = '';
                el.value = '{url_value}';
                el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                break;
            }}
        }}
    }}""")
    page.wait_for_timeout(500)


def save_publicacao(page):
    """Save the Publicação form."""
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


def has_existing_publicacao(page):
    """Check if the publicação table already has entries.
    The publicação table requires a search to show results,
    so we trigger an empty search first."""
    page.wait_for_timeout(500)

    # Trigger search to load all results (press Enter in search field)
    search_input = page.locator("input[placeholder='Pesquisar em: Código']")
    if search_input.count() == 0:
        search_input = page.locator("input[placeholder*='Pesquisar']")
    if search_input.count() > 0:
        search_input.first.click()
        search_input.first.press("Enter")
        page.wait_for_timeout(2_000)

    info = page.evaluate("""() => {
        const text = document.body.innerText;
        return {
            semDados: text.includes('Sem dados para exibir'),
        };
    }""")
    if info.get("semDados"):
        return False
    return True


def process_publicacao(page, numero, pub_data):
    """Process a single convênio: open, navigate to Publicação, create if needed.
    Returns: 'created', 'skipped_exists', or 'skipped_not_found'."""
    dismiss_blocking_dialogs(page)

    console.print("  [dim]→ Searching for convênio…[/dim]")
    if not find_and_open_convenio(page, numero):
        return "skipped_not_found"

    console.print("  [dim]→ Navigating to Movimentos > Publicação…[/dim]")
    navigate_to_publicacao(page)

    console.print("  [dim]→ Checking for existing publicação…[/dim]")
    if has_existing_publicacao(page):
        return "skipped_exists"

    console.print(f"  [dim]→ Creating publicação (data: {pub_data['data_publicacao']}, nº {pub_data['numero_publicacao']})…[/dim]")
    create_publicacao(page, numero, pub_data)

    console.print("  [dim]→ Saving…[/dim]")
    save_publicacao(page)
    return "created"


def main(argv=None) -> None:
    from src.extract_pdf import process_pdf

    parser = argparse.ArgumentParser(description="Publish Textos for convênios")
    parser.add_argument("--show", action="store_true", help="Show browser window")
    args = parser.parse_args(argv)

    info_path = Path("EMISSOES/info.toml")
    emissoes_dir = Path("EMISSOES")

    with open(info_path, "rb") as f:
        info = tomllib.load(f)

    pub_data = {
        "data_publicacao": info["data_publicacao"],
        "numero_publicacao": info["numero_publicao"],
        "url": info["site_url"],
    }

    pdf_files = sorted(emissoes_dir.glob("*.pdf"))
    if not pdf_files:
        console.print("[red]No PDF files found in EMISSOES[/red]")
        sys.exit(1)

    test_num = info.get("test")
    prefix = f'TEC-TEST{test_num}-' if test_num else 'TEC-'

    numeros = []
    for pdf_path in pdf_files:
        pdf_data = process_pdf(pdf_path)
        numero = prefix + pdf_data["doc_number"]
        numeros.append(numero)

    console.print(f"Found [bold]{len(numeros)}[/bold] convênio(s) to process (prefix: [bold]{prefix}[/bold])\n")

    created = []
    skipped_exists = []
    skipped_not_found = []
    failed = []
    timings = []

    total_start = time.time()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.show)
        page = browser.new_page()

        login(page)

        for i, numero in enumerate(numeros, 1):
            console.rule(f"[bold cyan]\\[{i}/{len(numeros)}] {numero}[/bold cyan]")
            item_start = time.time()

            try:
                result = process_publicacao(page, numero, pub_data)
                elapsed = time.time() - item_start
                timings.append(elapsed)
                if result == "created":
                    created.append(numero)
                    console.print(f"  [green]✓ Created[/green] [dim]({elapsed:.1f}s)[/dim]")
                elif result == "skipped_exists":
                    skipped_exists.append(numero)
                    console.print(f"  [yellow]⏭ Skipped — Publicação already exists[/yellow] [dim]({elapsed:.1f}s)[/dim]")
                elif result == "skipped_not_found":
                    skipped_not_found.append(numero)
                    console.print(f"  [yellow]⏭ Skipped — convênio not found[/yellow] [dim]({elapsed:.1f}s)[/dim]")
            except Exception as e:
                elapsed = time.time() - item_start
                timings.append(elapsed)
                failed.append((numero, str(e)))
                console.print(f"  [red]✗ Failed: {e}[/red] [dim]({elapsed:.1f}s)[/dim]")
                try:
                    page.screenshot(path=f"debug_error_pub_{numero.replace('/', '_')}.png")
                except Exception:
                    pass
                # Reset page state for next iteration
                try:
                    page.goto(EMISSAO_TABLE_URL, wait_until="commit", timeout=60_000)
                    page.wait_for_timeout(2_000)
                except Exception:
                    pass

        browser.close()

    total_elapsed = time.time() - total_start

    # Print summary
    table = Table(title="Publish Texto — Summary")
    table.add_column("Convênio", style="bold")
    table.add_column("Status")
    table.add_column("Details")
    for n in created:
        table.add_row(n, "[green]Created[/green]", "")
    for n in skipped_exists:
        table.add_row(n, "[yellow]Skipped[/yellow]", "Publicação already exists")
    for n in skipped_not_found:
        table.add_row(n, "[yellow]Skipped[/yellow]", "Convênio not found")
    for n, err in failed:
        table.add_row(n, "[red]Failed[/red]", err)
    console.print()
    console.print(table)
    console.print(f"\n[dim]Total: {total_elapsed:.1f}s · {len(numeros)} items · avg {total_elapsed / len(numeros):.1f}s/item[/dim]")


if __name__ == "__main__":
    main()
