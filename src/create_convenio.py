"""
Automate convênio creation on itajai.e-publica.net.

Reads PDF data + info.toml, logs in, fills the Emissão de Convênio form,
adds Participantes, and saves.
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
from src.extract_pdf import process_pdf

console = Console()


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

EMISSAO_TABLE_URL = (
    f"https://itajai.e-publica.net/epublica/web/#/{ALIAS}"
    "/gru/secure/convenio/emissaoTable"
)

# Fixed values
PAPEL_DA_UG = "Convenente"
TIPO = "9"           # "9 - Outros"
CATEGORIA = "7"      # "7 - Outros"
FUNDACAO_CODE = "7205"  # FUNDACAO CULTURAL DE ITAJAI

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def wait_ready(page, timeout=15_000):
    """Wait until the AngularJS loading overlay disappears."""
    page.locator(".pg-loading-screen").wait_for(state="hidden", timeout=timeout)


def fill_ui_select(page, container, search_text, timeout=5_000):
    """Fill a ui-select dropdown: clear existing value, type to search, pick first match."""
    # Clear existing value if present (click the × button)
    close_btn = container.locator(".ui-select-match-close, .select2-search-choice-close")
    if close_btn.count() > 0 and close_btn.first.is_visible():
        close_btn.first.click()
        page.wait_for_timeout(300)

    container.click()
    search_input = container.locator("input[type='search']")
    search_input.wait_for(state="visible", timeout=timeout)
    search_input.press_sequentially(search_text, delay=50)
    # Wait for and click the first matching option
    page.locator(".ui-select-choices-row").first.wait_for(state="visible", timeout=timeout)
    page.locator(".ui-select-choices-row").first.click()


def fill_date_field(page, field_locator, date_str):
    """Clear a date field and type a new value."""
    field_locator.click(click_count=3)  # triple-click to select all
    field_locator.press("Backspace")
    field_locator.press_sequentially(date_str, delay=30)
    field_locator.press("Tab")  # trigger validation


# ---------------------------------------------------------------------------
# Main automation
# ---------------------------------------------------------------------------

def extract_data(pdf_path: Path, info: dict, prefix: str) -> dict:
    """Extract all data needed from PDF and combine with info.toml data."""
    pdf_data = process_pdf(pdf_path)

    if pdf_data["extraction_errors"]:
        console.print(f"  [dim]Extraction warnings: {pdf_data['extraction_errors']}[/dim]")

    # Strip "R$ " prefix from value if present
    raw_value = pdf_data["value"] or ""
    clean_value = raw_value.replace("R$", "").strip()

    return {
        "numero": prefix + pdf_data["doc_number"],
        "cnpj": pdf_data["cnpj"],
        "value": clean_value,
        "objective": pdf_data["objective"] or "",
        "assinatura": info["assinatura"],
        "inicio_vigencia": info["inicio_vigencia"],
        "vencimento": info["vencimento"],
        "responsavel": str(info["responsavel_juridico"]),
    }


def convenio_exists(page, numero):
    """Search for an existing convênio by Número. Returns True if found."""
    page.goto(EMISSAO_TABLE_URL, wait_until="commit", timeout=60_000)
    page.locator(".pg-loading-screen").wait_for(state="hidden", timeout=15_000)
    page.wait_for_selector("li.action-item-main", timeout=15_000)
    page.wait_for_timeout(1_000)

    search_input = page.locator("input[placeholder='Buscar em todos']")
    if search_input.count() > 0:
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
                return true;
            }}
        }}
        return false;
    }}""")
    return found


def navigate_to_new_form(page):
    """Navigate to emissaoTable and click the Novo (+) button."""
    page.goto(EMISSAO_TABLE_URL, wait_until="commit", timeout=60_000)
    page.wait_for_selector("li.action-item-main", timeout=15_000)
    page.evaluate("() => document.querySelector('li.action-item-main').click()")
    for _ in range(30):
        page.wait_for_timeout(500)
        if "emissaoView" in page.url:
            break
    wait_ready(page)  # wait for Angular to finish rendering before filling
    page.wait_for_timeout(800)


def fill_convenio_form(page, data: dict):
    """Fill all fields in the Convênio section."""

    # --- Número (set via JS for speed) ---
    numero = data["numero"]
    page.evaluate(f"""() => {{
        const el = document.querySelector("input[id*='recursosConvenio'][id*='numero']");
        if (el) {{ el.focus(); el.value = ''; el.value = '{numero}'; el.dispatchEvent(new Event('input', {{ bubbles: true }})); }}
    }}""")

    # --- Papel da UG (select dropdown) ---
    page.evaluate(f"""() => {{
        const select = document.querySelector('select[ng-model="$ctrl.data"]');
        if (select) {{
            const opts = select.options;
            for (let i = 0; i < opts.length; i++) {{
                if (opts[i].text.includes('{PAPEL_DA_UG}')) {{
                    select.selectedIndex = i;
                    select.dispatchEvent(new Event('change'));
                    break;
                }}
            }}
        }}
    }}""")

    # --- Tipo (ui-select, index 0) ---
    ui_selects = page.locator(".ui-select-container")
    fill_ui_select(page, ui_selects.nth(0), TIPO)

    # --- Categoria (ui-select, index 1) ---
    fill_ui_select(page, ui_selects.nth(1), CATEGORIA)

    # --- Valor total (set via JS for speed) ---
    valor = data["value"]
    page.evaluate(f"""() => {{
        const el = document.querySelector("input[id*='recursosConvenio'][id*='valorTotal']");
        if (el) {{ el.focus(); el.value = ''; el.value = '{valor}'; el.dispatchEvent(new Event('input', {{ bubbles: true }})); }}
    }}""")

    # --- Objeto (set via JS for speed — avoids slow character-by-character typing) ---
    objective = data["objective"].replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n")
    page.evaluate(f"""() => {{
        const ta = document.querySelector('textarea');
        if (ta) {{ ta.focus(); ta.value = ''; ta.value = '{objective}'; ta.dispatchEvent(new Event('input', {{ bubbles: true }})); }}
    }}""")

    # --- Responsável jurídico (ui-select, index 2) ---
    fill_ui_select(page, ui_selects.nth(2), data["responsavel"])

    # --- Date fields ---
    # Date inputs have ng-model="$ctrl.inputValue" and are next to calendar icons
    date_fields = page.locator("input[ng-model='$ctrl.inputValue']")

    # Assinatura (first date field — index 0)
    fill_date_field(page, date_fields.nth(0), data["assinatura"])

    # Início vigência (second date field — index 1)
    fill_date_field(page, date_fields.nth(1), data["inicio_vigencia"])

    # Vencimento (third date field — index 2)
    fill_date_field(page, date_fields.nth(2), data["vencimento"])


def enter_row_edit_mode(page, row_index):
    """Activate edit mode on a participante row so form widgets render."""
    page.evaluate("""() => {
        if (window.angular && window.angular.reloadWithDebugInfo) {
            const injector = window.angular.element(document.body).injector();
            if (injector) {
                try { injector.invoke(['$compileProvider', function(cp) { cp.debugInfoEnabled(true); }]); } catch(e) {}
            }
        }
    }""")

    participante_table = page.locator("table").filter(has_text="Tipo participante")
    row_el = participante_table.locator("tbody tr").nth(row_index)
    row_el.scroll_into_view_if_needed()
    page.wait_for_timeout(300)
    row_el.locator("td").first.dblclick()
    page.wait_for_timeout(800)

    result = page.evaluate(f"""() => {{
        const tables = document.querySelectorAll('table');
        for (const t of tables) {{
            const ths = t.querySelectorAll('th');
            for (const th of ths) {{
                if (th.textContent.includes('Tipo participante')) {{
                    const row = t.querySelectorAll('tbody tr')[{row_index}];
                    if (!row) return {{ error: 'no row' }};
                    return {{
                        hasVisibleUiSelect: !!row.querySelector('.ui-select-container:not(.ng-hide)'),
                        hiddenUiSelects: row.querySelectorAll('.ui-select-container.ng-hide').length,
                        allUiSelects: row.querySelectorAll('.ui-select-container').length,
                    }};
                }}
            }}
        }}
        return {{ error: 'not found' }};
    }}""")

    if isinstance(result, dict) and not result.get("hasVisibleUiSelect") and (result.get("hiddenUiSelects", 0) > 0 or result.get("allUiSelects", 0) > 0):
        page.evaluate(f"""() => {{
            const tables = document.querySelectorAll('table');
            for (const t of tables) {{
                const ths = t.querySelectorAll('th');
                for (const th of ths) {{
                    if (th.textContent.includes('Tipo participante')) {{
                        const row = t.querySelectorAll('tbody tr')[{row_index}];
                        if (!row) return;
                        row.querySelectorAll('.ng-hide').forEach(el => el.classList.remove('ng-hide'));
                        row.querySelectorAll('.ui-select-container, select').forEach(el => {{
                            el.style.display = '';
                            el.closest('[ng-show]')?.style && (el.closest('[ng-show]').style.display = 'block');
                        }});
                    }}
                }}
            }}
        }}""")
        page.wait_for_timeout(500)
    page.wait_for_timeout(1_500)

    has_widgets = page.evaluate(f"""() => {{
        const tables = document.querySelectorAll('table');
        for (const t of tables) {{
            const ths = t.querySelectorAll('th');
            for (const th of ths) {{
                if (th.textContent.includes('Tipo participante')) {{
                    const row = t.querySelectorAll('tbody tr')[{row_index}];
                    if (!row) return {{ error: 'no row' }};
                    return {{
                        hasUiSelect: !!row.querySelector('.ui-select-container'),
                        hasSelect: !!row.querySelector('select'),
                    }};
                }}
            }}
        }}
        return {{ error: 'not found' }};
    }}""")
    return has_widgets


def add_participante(page, search_text, tipo_participante, ente_federativo, row_index):
    """Add a participante: click Relacionar, search, select, confirm, set tipo/ente.
    Returns False if the search yields no results (participant not found)."""
    dismiss_blocking_dialogs(page)

    # Scroll to top so the modal renders in viewport
    page.evaluate("() => window.scrollTo(0, 0)")
    page.wait_for_timeout(500)

    # Click "Relacionar" button
    page.get_by_role("button", name="Relacionar").scroll_into_view_if_needed()
    page.get_by_role("button", name="Relacionar").click()

    # Wait for modal to fully open — wait for the modal search input specifically
    page.locator(".modal-content").first.wait_for(state="visible", timeout=10_000)
    page.locator(".modal-content input[placeholder='Buscar em todos']").first.wait_for(state="visible", timeout=10_000)
    page.wait_for_timeout(800)

    # Type into the "Buscar em todos" search input in the modal and press Enter
    modal_search = page.locator(".modal-content input[placeholder='Buscar em todos']").first
    modal_search.click()
    modal_search.press_sequentially(search_text, delay=80)
    modal_search.press("Enter")

    # Wait for results to filter
    page.wait_for_timeout(2_000)

    # Check if any results were found
    has_results = page.locator(".modal-content table tbody tr").first.locator("input[type='checkbox']").count() > 0
    if not has_results:
        # Close the modal
        close_btn = page.locator(".modal-content").first.locator("button").filter(has_text="Fechar")
        if close_btn.count() > 0:
            close_btn.first.click()
        else:
            page.locator(".modal-content").first.locator(".close, [aria-label='Close']").first.click()
        page.wait_for_timeout(500)
        return False

    # Check the checkbox for the first visible row in the filtered results
    first_row_checkbox = page.locator(".modal-content table tbody tr").first.locator("input[type='checkbox']")
    first_row_checkbox.check()

    # Click Confirmar
    page.locator(".modal-content").first.get_by_role("button", name="Confirmar").click()
    page.wait_for_timeout(1_000)

    # Scroll Participantes into view and wait for Angular to render the row
    page.get_by_text("Participantes", exact=True).first.scroll_into_view_if_needed()
    page.wait_for_timeout(1_000)

    widgets = enter_row_edit_mode(page, row_index)

    if isinstance(widgets, dict) and not widgets.get("hasUiSelect"):
        participante_table = page.locator("table").filter(has_text="Tipo participante")
        row = participante_table.locator("tbody tr").nth(row_index)
        # Try clicking on the Tipo participante cell directly
        row.locator("td").nth(1).click()
        page.wait_for_timeout(1_000)
        # Re-check
        widgets = enter_row_edit_mode(page, row_index)

    if isinstance(widgets, dict) and not widgets.get("hasUiSelect"):
        page.screenshot(path=f"debug_no_widgets_{row_index}.png")
        return  # Skip — widgets did not render

    # Find the participantes table row
    participante_table = page.locator("table").filter(has_text="Tipo participante")
    row = participante_table.locator("tbody tr").nth(row_index)
    row.scroll_into_view_if_needed()
    page.wait_for_timeout(300)

    # Set Tipo participante — ui-select in the row
    tipo_ui_select = row.locator(".ui-select-container")
    fill_ui_select(page, tipo_ui_select, tipo_participante)
    page.wait_for_timeout(500)

    # Set Ente federativo — uses "chosen" plugin (native select is hidden)
    # Click the chosen container to open its dropdown, then select the option
    chosen_container = row.locator(".chosen-container")
    if chosen_container.count() > 0:
        chosen_container.first.click()
        page.wait_for_timeout(500)
        # Type to search in chosen dropdown
        chosen_search = page.locator(".chosen-search input:visible, .chosen-container .chosen-search input")
        if chosen_search.count() > 0:
            chosen_search.first.press_sequentially(ente_federativo, delay=50)
            page.wait_for_timeout(500)
        # Click the matching result
        page.locator(".chosen-results .active-result").filter(has_text=ente_federativo).first.click()
    else:
        # Fallback: try setting via evaluate on the native select + trigger change
        page.evaluate(f"""() => {{
            const tables = document.querySelectorAll('table');
            for (const t of tables) {{
                const ths = t.querySelectorAll('th');
                for (const th of ths) {{
                    if (th.textContent.includes('Tipo participante')) {{
                        const row = t.querySelectorAll('tbody tr')[{row_index}];
                        if (!row) return;
                        const select = row.querySelector('select');
                        if (!select) return;
                        const opts = select.options;
                        for (let i = 0; i < opts.length; i++) {{
                            if (opts[i].text.includes('{ente_federativo}')) {{
                                select.selectedIndex = i;
                                select.dispatchEvent(new Event('change'));
                                // Trigger chosen update
                                const evt = document.createEvent('HTMLEvents');
                                evt.initEvent('chosen:updated', true, true);
                                select.dispatchEvent(evt);
                                break;
                            }}
                        }}
                    }}
                }}
            }}
        }}""")

    page.wait_for_timeout(500)
    return True


def save_form(page, numero=""):
    """Click Salvar, handle the TCE dialog, and verify the save actually landed.
    Raises RuntimeError with a diagnostic dump if no success signal appears."""
    dismiss_blocking_dialogs(page)
    page.get_by_role("button", name="Salvar").click()
    page.wait_for_timeout(1_500)

    try:
        # Use .modal.in to target only the currently visible modal,
        # avoiding stale participante search modals still in the DOM.
        modal = page.locator(".modal.in .modal-content").first
        if modal.is_visible(timeout=3_000):
            checkbox = modal.locator("input[type='checkbox']")
            if checkbox.count() > 0 and checkbox.first.is_visible():
                checkbox.first.check()
                page.wait_for_timeout(300)
            modal.get_by_role("button", name="Confirmar").click()
            page.wait_for_timeout(2_000)
    except Exception:
        pass

    wait_ready(page)  # wait for the server response / loading overlay to clear

    # Verify success: EM-0003 banner OR URL transitions away from INSERT mode.
    deadline = time.time() + 12
    while time.time() < deadline:
        url = page.url
        if "QUERY" in url and "INSERT" not in url:
            return
        try:
            if page.locator("text=EM-0003").count() > 0:
                return
        except Exception:
            pass
        page.wait_for_timeout(500)

    # No success signal — collect everything visible on screen that could explain it.
    diag = page.evaluate("""() => {
        const parts = ['URL: ' + location.href];
        const seen = new Set();
        const sels = [
            '.alert:not(.ng-hide)',
            '.swal2-container',
            '.modal.in',
            '.toast, .toast-message',
            '[role="alert"]',
            '.growl-item',
            '.help-block.ng-active, .help-block:not(.ng-hide)',
            '.has-error',
            '.label, .badge',
        ];
        sels.forEach(sel => {
            document.querySelectorAll(sel).forEach(el => {
                const text = (el.innerText || '').trim();
                if (text && !seen.has(text)) {
                    seen.add(text);
                    parts.push('[' + sel + '] ' + text.slice(0, 600));
                }
            });
        });
        return parts.join('\\n---\\n');
    }""")
    slug = (numero or "unknown").replace("/", "_")
    try:
        page.screenshot(path=f"debug_save_failed_{slug}.png", full_page=True)
    except Exception:
        pass
    raise RuntimeError(
        f"Save did not land (no EM-0003 banner, URL still in INSERT).\n{diag}"
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def dismiss_blocking_dialogs(page):
    """Dismiss any swal2 or modal dialogs that might be blocking the page."""
    page.evaluate("""() => {
        window.onbeforeunload = null;
        // Dismiss SweetAlert2 dialogs
        document.querySelectorAll('.swal2-container').forEach(el => el.remove());
        // Remove ALL hidden/inactive Bootstrap modals from DOM entirely
        // (prevents stale .modal-content from being picked by .first)
        document.querySelectorAll('.modal').forEach(el => {
            if (el.style.display === 'none' || !el.classList.contains('in')) {
                el.remove();
            }
        });
        // Remove backdrops
        document.querySelectorAll('.modal-backdrop').forEach(el => el.remove());
        document.body.classList.remove('modal-open', 'swal2-shown');
        document.body.style.overflow = '';
    }""")
    # Dismiss any visible Angular navigation guard ("Confirme a Operação")
    try:
        guard = page.locator(".modal.in").filter(has_text="Confirme")
        if guard.count() > 0 and guard.first.is_visible(timeout=500):
            guard.first.get_by_role("button", name="Sim").click()
            page.wait_for_timeout(500)
    except Exception:
        pass
    page.wait_for_timeout(300)


def process_convenio(page, data: dict):
    """Create a single convênio.
    Returns: 'created', 'skipped_exists', or 'skipped_no_participant'."""
    dismiss_blocking_dialogs(page)

    # Check if convênio already exists → skip
    console.print("  [dim]→ Checking if convênio exists…[/dim]")
    if convenio_exists(page, data["numero"]):
        return "skipped_exists"

    # Create new convênio
    console.print("  [dim]→ Opening new form…[/dim]")
    navigate_to_new_form(page)
    dismiss_blocking_dialogs(page)

    console.print("  [dim]→ Filling form (número, tipo, categoria, valor, objeto, datas)…[/dim]")
    fill_convenio_form(page, data)

    # Add Participantes
    page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
    page.wait_for_timeout(500)

    console.print("  [dim]→ Adding participante: Fundação Cultural de Itajaí…[/dim]")
    # Note: each data row has a spacer <tr> after it, so DOM indices are 0, 2, 4...
    add_participante(page, FUNDACAO_CODE, "1", "Município", row_index=0)

    console.print(f"  [dim]→ Adding participante: CNPJ {data['cnpj']}…[/dim]")
    cnpj_found = add_participante(page, data["cnpj"], "2", "Outros", row_index=2)
    if not cnpj_found:
        return "skipped_no_participant"

    # Save
    console.print("  [dim]→ Saving…[/dim]")
    save_form(page, data["numero"])
    return "created"


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="Create convênios from PDFs")
    parser.add_argument("--show", action="store_true", help="Show browser window")
    args = parser.parse_args(argv)

    emissoes_dir = Path("EMISSOES")
    info_path = emissoes_dir / "info.toml"

    if not info_path.exists():
        print(f"info.toml not found: {info_path}")
        sys.exit(1)

    with open(info_path, "rb") as f:
        info = tomllib.load(f)

    test_num = info.get("test")
    prefix = f'TEC-TEST{test_num}-' if test_num else 'TEC-'

    pdf_files = sorted(emissoes_dir.glob("*.pdf"))
    if not pdf_files:
        print(f"No PDF files found in {emissoes_dir}")
        sys.exit(1)

    console.print(f"Found [bold]{len(pdf_files)}[/bold] PDF(s) to process (prefix: [bold]{prefix}[/bold])\n")

    created = []
    skipped_exists = []
    skipped_no_participant = []
    failed = []
    timings = []

    total_start = time.time()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.show)
        page = browser.new_page()

        login(page)

        for i, pdf_path in enumerate(pdf_files, 1):
            data = extract_data(pdf_path, info, prefix)
            console.rule(f"[bold cyan]\\[{i}/{len(pdf_files)}] {data['numero']}[/bold cyan]")
            console.print(f"  CNPJ: [bold]{data['cnpj']}[/bold]  Value: [bold]{data['value']}[/bold]  Dates: {data['assinatura']} / {data['inicio_vigencia']} / {data['vencimento']}")

            item_start = time.time()
            try:
                result = process_convenio(page, data)
                elapsed = time.time() - item_start
                timings.append(elapsed)
                if result == "created":
                    created.append(data["numero"])
                    console.print(f"  [green]✓ Created[/green] [dim]({elapsed:.1f}s)[/dim]")
                elif result == "skipped_exists":
                    skipped_exists.append(data["numero"])
                    console.print(f"  [yellow]⏭ Skipped — already exists[/yellow] [dim]({elapsed:.1f}s)[/dim]")
                elif result == "skipped_no_participant":
                    skipped_no_participant.append((data["numero"], data["cnpj"]))
                    console.print(f"  [yellow]⏭ Skipped — CNPJ {data['cnpj']} not found[/yellow] [dim]({elapsed:.1f}s)[/dim]")
            except Exception as e:
                elapsed = time.time() - item_start
                timings.append(elapsed)
                failed.append((data["numero"], str(e)))
                console.print(f"  [red]✗ Failed: {e}[/red] [dim]({elapsed:.1f}s)[/dim]")
                try:
                    page.screenshot(path=f"debug_error_{pdf_path.stem}.png")
                except Exception:
                    pass

        browser.close()

    total_elapsed = time.time() - total_start

    # Print summary
    table = Table(title="Create Convênio — Summary")
    table.add_column("Convênio", style="bold")
    table.add_column("Status")
    table.add_column("Details")
    for n in created:
        table.add_row(n, "[green]Created[/green]", "")
    for n in skipped_exists:
        table.add_row(n, "[yellow]Skipped[/yellow]", "Already exists")
    for n, cnpj in skipped_no_participant:
        table.add_row(n, "[yellow]Skipped[/yellow]", f"No participant with CNPJ {cnpj} — add manually")
    for n, err in failed:
        table.add_row(n, "[red]Failed[/red]", err)
    console.print()
    console.print(table)
    console.print(f"\n[dim]Total: {total_elapsed:.1f}s · {len(pdf_files)} items · avg {total_elapsed / len(pdf_files):.1f}s/item[/dim]")


if __name__ == "__main__":
    main()
