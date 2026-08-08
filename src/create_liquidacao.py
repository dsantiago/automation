"""
Automate Liquidação de Empenho creation on itajai.e-publica.net.

For every PDF in EMPENHOS/, derives:
  - empenho número      (e.g. "354/2026")  from the PDF (extract_empenho)
  - parcela value       (valor_liquido ÷ num_parcelas)
  - parcela index       (from info.toml diversos_numero, e.g. "PARCELA 02/2026" → 2)
  - diversos data       (info.toml `data`, e.g. "04/04/2026")

Walks the 3-step Liquidação wizard end-to-end:
  Step 1 — pick Empenho, set Data, pick Parcela (auto-fills Valor + Previsão)
  Step 2 — Incorporação de ativos = "Não" (auto, Próximo pass-through)
  Step 3 — Documentos fiscais → + Diversos (Número = bare empenho, Emissão = info.toml data) → attach
  Gerar  — verify success via URL transition to mode:"INFO" or "RW-0001" banner
"""

import argparse
import sys
import time
import tomllib
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from playwright.sync_api import sync_playwright
from rich.console import Console
from rich.table import Table

from src.create_convenio import dismiss_blocking_dialogs, wait_ready
from src.extract_empenho import process_pdf
from src.login import ALIAS, login

console = Console()

EMPENHOS_DIR = Path("EMPENHOS")

LIQUIDACAO_TABLE_URL = (
    f"https://itajai.e-publica.net/epublica/web/#/{ALIAS}"
    "/cont/secure/empenhoLiquidacaoTable"
)


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def parcela_value(valor_liquido_str: str, num_parcelas: int) -> str:
    """'28.800,00' / 9 → '3.200,00'  (Brazilian format, 2 decimals)."""
    raw = valor_liquido_str.replace(".", "").replace(",", ".")
    parcela = (Decimal(raw) / Decimal(num_parcelas)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    s = f"{parcela:,.2f}"  # → "3,200.00"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def parcela_index(diversos_numero: str) -> int:
    """'PARCELA 02/2026' → 2.  Raises ValueError if no leading int."""
    digits = "".join(c for c in diversos_numero.split("/", 1)[0] if c.isdigit())
    if not digits:
        raise ValueError(f"Cannot extract parcela index from {diversos_numero!r}")
    return int(digits)


def parcela_label(diversos_numero: str) -> str:
    """'PARCELA 02/2026' → '02' (zero-padded 2-digit, range 01-12)."""
    return f"{parcela_index(diversos_numero):02d}"


def diversos_numero_text(numero: str, diversos_numero: str) -> str:
    """Build the 'Número' field text for the Diversos document — must be
    unique per (empenho, parcela) so the system doesn't reject with
    [RW-0003] 'já existe'.

    Format: 'Empenho {numero} - Parcela {NN}'
    Example: 'Empenho 358/2026 - Parcela 02'"""
    return f"{numero} - P{parcela_label(diversos_numero)}"


def bare_numero(numero: str) -> str:
    """'354/2026' → '354'."""
    return numero.split("/", 1)[0]


# ---------------------------------------------------------------------------
# Lookup-modal interaction (reusable for Empenho and Parcela pickers)
# ---------------------------------------------------------------------------

def click_help_button(page, opener_js: str) -> None:
    """Run `opener_js` to click the magnifying-glass button.
    `opener_js` must be a JS expression that returns true on success.
    Cleans stale modals first (per feedback_stale_modals.md) and waits on
    the *visible* modal (`.modal.in`) only."""
    dismiss_blocking_dialogs(page)
    ok = page.evaluate(f"() => {{ {opener_js} }}")
    if not ok:
        raise RuntimeError(f"Lookup help-button click failed: {opener_js[:80]}")
    page.locator(".modal.in .modal-content").first.wait_for(state="visible", timeout=10_000)
    page.wait_for_timeout(800)


def lookup_search_and_pick(
    page, search_text: str, row_match: str | None = None
) -> None:
    """Inside an open lookup modal, type `search_text` into the Pesquisar input,
    press Enter, optionally pick the row whose first TD innerText equals
    `row_match` (only needed for multi-result modals; single-result rows
    are auto-active). Then click Confirmar."""
    search_input = page.locator(
        ".modal.in .modal-content input[placeholder^='Pesquisar em:']"
    ).first
    if search_input.count() > 0 and search_input.is_visible():
        search_input.click()
        search_input.press_sequentially(search_text, delay=50)
        search_input.press("Enter")
        page.wait_for_timeout(2_000)

    if row_match is not None:
        # Tag the target row so a real Playwright click can hit it
        # (JS .click() does NOT trigger Angular's ng-click on the TDs).
        tagged = page.evaluate(
            f"""() => {{
                const rows = [...document.querySelectorAll('.modal.in table tbody tr')]
                    .filter(r => r.querySelectorAll('td').length > 0);
                const row = rows.find(r => r.querySelector('td')?.innerText.trim() === {row_match!r});
                if (!row) return false;
                row.dataset.testTargetRow = '1';
                return true;
            }}"""
        )
        if not tagged:
            raise RuntimeError(f"Lookup row '{row_match}' not found")
        page.locator("tr[data-test-target-row='1'] td:first-child").click()
        page.wait_for_timeout(500)

    page.locator(
        ".modal.in button.btn-modal-action.btn-primary:has-text('Confirmar')"
    ).first.click()
    page.wait_for_timeout(1_500)
    wait_ready(page)


# ---------------------------------------------------------------------------
# Date field helper
# ---------------------------------------------------------------------------

def fill_visible_date(page, date_str: str, *, nth: int = 0) -> None:
    """Clear the nth visible input[ng-model='$ctrl.inputValue'] via JS, type
    `date_str` sequentially, Tab to commit (matches `feedback_no_hotkeys.md`)."""
    ok = page.evaluate(
        f"""() => {{
            const inputs = [...document.querySelectorAll('input[ng-model="$ctrl.inputValue"]')]
                .filter(i => {{ const r = i.getBoundingClientRect(); return r.width > 0 && r.height > 0; }});
            const el = inputs[{nth}];
            if (!el) return false;
            el.focus();
            el.value = '';
            el.dispatchEvent(new Event('input', {{ bubbles: true }}));
            return true;
        }}"""
    )
    if not ok:
        raise RuntimeError(f"Visible date input #{nth} not found")
    field = page.locator("input[ng-model='$ctrl.inputValue']:visible").nth(nth)
    field.press_sequentially(date_str, delay=30)
    field.press("Tab")
    page.wait_for_timeout(400)


# ---------------------------------------------------------------------------
# Wizard steps
# ---------------------------------------------------------------------------

def goto_table(page) -> None:
    """Navigate to the Liquidação table and wait for the right-sidebar to render."""
    page.goto(LIQUIDACAO_TABLE_URL, wait_until="commit", timeout=60_000)
    wait_ready(page)
    page.wait_for_selector("li.action-item-main", timeout=15_000)
    page.wait_for_timeout(800)


def has_liquidacao_for_date(page, numero: str, data_str: str) -> bool:
    """Filter the table by bare numero and return True if any row matches
    BOTH the full numero (e.g. '354/2026') AND the target date (e.g.
    '04/05/2026'). Used to skip empenhos that already have a Liquidação
    on the same date — different dates count as separate parcelas."""
    search_input = page.locator("input[placeholder='Buscar em todos']")
    search_input.first.click(click_count=3)
    search_input.first.press("Backspace")
    page.wait_for_timeout(300)
    search_input.first.press_sequentially(bare_numero(numero), delay=50)
    search_input.first.press("Enter")
    page.wait_for_timeout(2_000)
    return page.evaluate(
        f"""() => {{
            const rows = [...document.querySelectorAll('table tbody tr')]
                .filter(r => r.querySelectorAll('td').length > 0 && r.innerText.trim().length > 0);
            return rows.some(r =>
                r.textContent.includes({numero!r}) &&
                r.textContent.includes({data_str!r})
            );
        }}"""
    )


def click_novo(page) -> None:
    """Click Novo (+) in the right sidebar; wait for the wizardView URL."""
    clicked = page.evaluate(
        """() => {
            const btn = document.querySelector('li.action-item-main[uib-tooltip="Novo"]');
            if (!btn) return false;
            btn.click();
            return true;
        }"""
    )
    if not clicked:
        raise RuntimeError("Novo button not found in right sidebar")
    deadline = time.time() + 15
    while time.time() < deadline and "wizardView" not in page.url:
        page.wait_for_timeout(300)
    if "wizardView" not in page.url:
        raise RuntimeError(f"Wizard not reached after Novo (still at {page.url})")
    wait_ready(page)
    page.wait_for_timeout(1_000)


def fill_valor_input(page, valor: str) -> None:
    """Type the parcela value into the 'Valor *' monetary input.
    Required because we DON'T pick a parcela (would auto-fill Valor) — instead
    we compute valor_liquido / num_parcelas and type it directly. This also
    handles empenhos that have no available parcelas left in the picker
    (e.g. they were fully liquidated in a prior batch)."""
    field = page.locator("input[id*='_monetary_valor']:visible").first
    field.click()
    field.press_sequentially(valor, delay=30)
    field.press("Tab")
    page.wait_for_timeout(400)


def fill_step1(page, numero: str, data_str: str, valor: str) -> None:
    """Step 1 — minimal flow that works regardless of parcela availability:
       1. Empenho lookup (auto-fills Conta bancária + Objeto + Contabilização)
       2. Data
       3. Valor (typed manually; Previsão de pagamento auto-derives from Data)
    Parcela picker is intentionally skipped — it's empty for empenhos already
    fully liquidated, and not needed when Valor is supplied directly."""
    # --- Empenho ---
    click_help_button(
        page,
        """const b = document.querySelector('#select_empenho button[aria-label="Help"]');
           if (!b) return false; b.scrollIntoView({block:'center'}); b.click(); return true;""",
    )
    lookup_search_and_pick(page, bare_numero(numero), row_match=None)

    # --- Data ---
    fill_visible_date(page, data_str, nth=0)

    # --- Valor (typed directly; uses Brazilian "3200,00" — system reformats to "R$ 3.200,00") ---
    # Strip thousands separator since the formly monetary mask handles grouping.
    fill_valor_input(page, valor.replace(".", ""))


def click_proximo(page) -> None:
    """Click the visible bottom-bar Próximo button."""
    page.locator(
        "button.epublica-btn-form-action:visible:has-text('Próximo')"
    ).first.click()
    page.wait_for_timeout(1_500)
    wait_ready(page)


def confirm_atencao_if_present(page, *, timeout_ms: int = 3_000) -> bool:
    """If an 'Atenção' modal is up (RW-1002 or RW-0004 future-date warning),
    tick its checkbox and click Confirmar. Returns True if a modal was
    handled. Same checkbox-then-confirm shape as the TCE dialog handled by
    create_convenio.save_form."""
    try:
        modal = page.locator(".modal.in").filter(has_text="Atenção").first
        if modal.count() == 0 or not modal.is_visible(timeout=timeout_ms):
            return False
    except Exception:
        return False
    cb = modal.locator("input[type='checkbox']")
    if cb.count() > 0 and cb.first.is_visible():
        cb.first.check()
        page.wait_for_timeout(300)
    modal.locator("button:has-text('Confirmar')").first.click()
    page.wait_for_timeout(1_500)
    wait_ready(page)
    return True


class DuplicateDiversosError(Exception):
    """Raised when the system rejects Diversos creation with [RW-0003]
    because a Diversos document with the same Número already exists for
    this empenho. With the canonical Número format
    'Empenho {numero} - Parcela {NN}' this should only happen on a re-run
    against an empenho whose parcela was already created — i.e. the
    "skip-if-exists" case."""


def fill_step3_diversos(page, numero: str, data_str: str, diversos_text: str) -> None:
    """Click Relacionar → invoke +Diversos via dropdown-menu-item ng-click
    (the dropdown trigger is visibility:hidden in empty state, so we bypass
    it by firing the menu-item handler directly), fill Número with
    `diversos_text` + Emissão `data_str`, Confirmar, handle [RW-1002]
    future-date warning, then Confirmar the parent attach modal.

    Raises DuplicateDiversosError if the system reports [RW-0003]
    "Documento … já existe" — that means the parcela for this empenho was
    already registered in a prior run; the caller should skip this empenho."""
    # --- Relacionar ---
    dismiss_blocking_dialogs(page)
    page.locator("button:has-text('Relacionar')").first.click()
    page.locator(".modal.in .modal-content").first.wait_for(state="visible", timeout=10_000)
    page.wait_for_timeout(800)

    # --- + Diversos (bypass hidden dropdown) ---
    invoked = page.evaluate(
        """() => {
            const items = [...document.querySelectorAll('.dropdown-menu-item')];
            const div = items.find(li => li.innerText.trim() === 'Diversos');
            if (!div) return false;
            div.click();
            return true;
        }"""
    )
    if not invoked:
        raise RuntimeError("'Diversos' menu item not found")
    page.wait_for_timeout(1_500)
    wait_ready(page)

    # --- Adicionar diversos form fields ---
    # Número — canonical "Empenho {numero} - Parcela {NN}" so it's unique per parcela.
    numero_input = page.locator("input[id*='_input_numero_']").first
    numero_input.wait_for(state="visible", timeout=10_000)
    numero_input.click()
    numero_input.press_sequentially(diversos_text, delay=30)

    # Emissão (the only visible $ctrl.inputValue input is in this sub-form)
    fill_visible_date(page, data_str, nth=0)

    # Confirmar the Diversos form (returns to the Documentos fiscais picker)
    page.locator("button:has-text('Confirmar'):visible").first.click()
    page.wait_for_timeout(2_000)

    # Detect [RW-0003] "já existe" — Diversos with this Número already exists.
    # This is the authoritative skip signal: if the Diversos can't be created,
    # the parcela was already processed in a previous run.
    if page.locator("text=já existe").count() > 0:
        # Cancel the picker modal cleanly so abandon_dirty_form has less to clean up.
        try:
            page.locator(".modal.in button:has-text('Cancelar')").first.click()
            page.wait_for_timeout(500)
        except Exception:
            pass
        raise DuplicateDiversosError(
            f"Diversos {diversos_text!r} already exists for empenho {numero}"
        )

    # Future-date warning (RW-1002): "Data de emissão … é superior à data atual"
    confirm_atencao_if_present(page)
    wait_ready(page)

    # --- Confirmar the parent picker (newly-created doc is auto-checked) ---
    page.locator(
        ".modal.in button.btn-modal-action.btn-primary:has-text('Confirmar')"
    ).first.click()
    page.wait_for_timeout(1_500)
    wait_ready(page)


def gerar_and_verify(page, numero: str) -> None:
    """Click Gerar; handle the RW-0004 future-date warning if present;
    verify success via URL transition to mode:'INFO' or the RW-0001 banner.
    Same checkbox-then-Confirmar shape as create_convenio.save_form."""
    dismiss_blocking_dialogs(page)
    _ensure_no_modal(page)  # fecha picker (#tableModal) que não fechou, senão intercepta o Gerar
    page.locator("button:has-text('Gerar'):visible").first.click()
    page.wait_for_timeout(2_000)
    # Future-date warning (RW-0004): "Data do movimento … é superior a data atual"
    confirm_atencao_if_present(page)
    wait_ready(page)

    deadline = time.time() + 15
    while time.time() < deadline:
        url = page.url
        if 'mode:"INFO"' in url or "mode%22%3A%22INFO%22" in url:
            return
        try:
            if page.locator("text=RW-0001").count() > 0:
                return
        except Exception:
            pass
        page.wait_for_timeout(500)

    diag = page.evaluate(
        """() => {
            const seen = new Set();
            const parts = ['URL: ' + location.href];
            ['.alert:not(.ng-hide)', '.swal2-container', '.modal.in',
             '.has-error', '.help-block:not(.ng-hide)', '[role="alert"]']
              .forEach(sel => {
                document.querySelectorAll(sel).forEach(el => {
                    const t = (el.innerText || '').trim();
                    if (t && !seen.has(t)) { seen.add(t); parts.push('[' + sel + '] ' + t.slice(0, 400)); }
                });
              });
            return parts.join('\\n---\\n');
        }"""
    )
    slug = numero.replace("/", "_")
    try:
        page.screenshot(path=f"debug_gerar_failed_{slug}.png", full_page=True)
    except Exception:
        pass
    raise RuntimeError(
        f"Gerar did not land (no INFO mode, no RW-0001 banner).\n{diag}"
    )


# ---------------------------------------------------------------------------
# Recovery
# ---------------------------------------------------------------------------

def _ensure_no_modal(page) -> None:
    """Fecha qualquer modal VISÍVEL (`.modal.in`) pendurado antes de uma ação fora de modal.

    Modais zumbis sobrevivem cross-step nesta SPA AngularJS (hash-route não recarrega o DOM):
    um picker (`#tableModal`) que um Confirmar/skip anterior não fechou por completo fica no
    DOM e **intercepta o clique seguinte** (ex.: Gerar → "subtree intercepts pointer events",
    visto no lote). `dismiss_blocking_dialogs` só remove modal OCULTO, então não pega esse.

    Fecho mapeado ao vivo (Playwright): o `.modal.in` tem um botão Cancelar/Fechar
    (`ng-click="doClose(...)"`) — clicar nele fecha de forma Angular-aware (o modelo não
    re-renderiza); `Escape` como reforço. Depois limpa os restos que o Bootstrap deixa mesmo
    após fechar (backdrop, `.modal` ocultos e `body.modal-open`)."""
    for _ in range(3):
        if page.evaluate("() => document.querySelectorAll('.modal.in').length") == 0:
            break
        page.evaluate(
            """() => {
                for (const m of document.querySelectorAll('.modal.in')) {
                    const btn = [...m.querySelectorAll('button')].find(b =>
                        /Cancelar|Fechar/i.test(b.innerText || '') ||
                        /doClose/.test(b.getAttribute('ng-click') || ''));
                    if (btn) btn.click();
                }
            }"""
        )
        page.wait_for_timeout(400)
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
    page.evaluate(
        """() => {
            document.querySelectorAll('.modal-backdrop').forEach(el => el.remove());
            document.querySelectorAll('.modal:not(.in)').forEach(el => el.remove());
            document.body.classList.remove('modal-open', 'swal2-shown');
            document.body.style.overflow = '';
        }"""
    )


def abandon_dirty_form(page) -> None:
    """Navigate back to the Liquidação table, dismissing any unsaved-changes
    guard. Force-removes ALL .modal elements (not just hidden ones) so the
    next iteration starts with a guaranteed-clean DOM — without this, a
    parcela-picker failure on iteration N leaves a stale .modal-content
    that .first locators in iteration N+1 keep grabbing (per
    feedback_stale_modals.md)."""
    page.evaluate("() => { window.onbeforeunload = null; }")
    page.goto(LIQUIDACAO_TABLE_URL, wait_until="commit", timeout=60_000)
    try:
        sim = page.get_by_role("button", name="Sim")
        if sim.count() > 0 and sim.first.is_visible():
            sim.first.click()
            page.wait_for_timeout(500)
    except Exception:
        pass
    dismiss_blocking_dialogs(page)
    page.evaluate(
        """() => {
            document.querySelectorAll('.modal').forEach(el => el.remove());
            document.querySelectorAll('.modal-backdrop').forEach(el => el.remove());
            document.body.classList.remove('modal-open', 'swal2-shown');
            document.body.style.overflow = '';
        }"""
    )
    page.wait_for_timeout(1_500)


# ---------------------------------------------------------------------------
# Per-empenho orchestration
# ---------------------------------------------------------------------------

def process_empenho(page, item: dict, info: dict) -> str:
    """Returns 'created', 'skipped_exists', or raises."""
    dismiss_blocking_dialogs(page)
    _ensure_no_modal(page)  # varre modal zumbi deixado pelo item anterior (ex.: skip)
    numero = item["numero"]
    data_str = info["data"]
    valor = parcela_value(item["valor_liquido"], info["num_parcelas"])
    diversos_text = diversos_numero_text(numero, info["diversos_numero"])

    # Fast pre-check: if the Liquidação table already shows a row matching
    # both this empenho and this date, skip without opening the wizard.
    # Best-effort only — the authoritative skip is the [RW-0003] error
    # caught later in fill_step3_diversos (handles cases this filter misses).
    console.print(
        f"  [dim]→ Checking if Liquidação already exists for {numero} on {data_str}…[/dim]"
    )
    goto_table(page)
    if has_liquidacao_for_date(page, numero, data_str):
        return "skipped_exists"

    console.print("  [dim]→ Opening new Liquidação form…[/dim]")
    click_novo(page)

    console.print(
        f"  [dim]→ Step 1 — Empenho {numero} · Data {data_str} · Valor {valor}…[/dim]"
    )
    fill_step1(page, numero, data_str, valor)

    console.print("  [dim]→ Próximo (skips Incorporação de ativos)…[/dim]")
    click_proximo(page)
    if "wizardView" in page.url and "fiscais" not in (page.title() or "").lower():
        # Some renders need a second Próximo to skip step 2 explicitly.
        click_proximo(page)

    console.print(
        f"  [dim]→ Step 3 — Diversos {diversos_text!r} (Emissão {data_str})…[/dim]"
    )
    try:
        fill_step3_diversos(page, numero, data_str, diversos_text)
    except DuplicateDiversosError:
        # The Diversos already exists — by construction (unique per parcela)
        # this means we already processed this (empenho, parcela) before.
        return "skipped_exists"

    console.print("  [dim]→ Gerar…[/dim]")
    gerar_and_verify(page, numero)
    return "created"


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main(argv=None) -> None:
    parser = argparse.ArgumentParser(
        description="Create Liquidação de Empenho records from Nota de Empenho PDFs"
    )
    parser.add_argument(
        "--limit", type=int, default=None, metavar="N",
        help="Process only the first N empenhos (e.g. 1 for a single-item run)",
    )
    args = parser.parse_args(argv)

    if not EMPENHOS_DIR.is_dir():
        console.print(f"[red]Folder not found: {EMPENHOS_DIR}/[/red]")
        sys.exit(1)

    info_path = EMPENHOS_DIR / "info.toml"
    if not info_path.exists():
        console.print(f"[red]info.toml not found: {info_path}[/red]")
        sys.exit(1)

    with open(info_path, "rb") as f:
        info = tomllib.load(f)

    for key in ("data", "num_parcelas", "diversos_numero"):
        if not info.get(key):
            console.print(f"[red]{key} not set in EMPENHOS/info.toml[/red]")
            sys.exit(1)

    pdf_files = sorted(EMPENHOS_DIR.glob("*.pdf"))
    if not pdf_files:
        console.print(f"[red]No PDF files found in {EMPENHOS_DIR}/[/red]")
        sys.exit(1)

    items: list[dict] = []
    for pdf_path in pdf_files:
        result = process_pdf(pdf_path)
        if result["extraction_errors"]:
            console.print(
                f"[yellow]Skipping {pdf_path.name}: {result['extraction_errors']}[/yellow]"
            )
            continue
        items.append(result)

    if args.limit is not None:
        items = items[: args.limit]

    idx = parcela_index(info["diversos_numero"])
    console.print(
        f"Found [bold]{len(items)}[/bold] empenho(s) · "
        f"data=[bold]{info['data']}[/bold] · "
        f"num_parcelas=[bold]{info['num_parcelas']}[/bold] · "
        f"parcela=[bold]#{idx}[/bold] (from {info['diversos_numero']!r})\n"
    )

    created: list[str] = []
    skipped_exists: list[str] = []
    failed: list[tuple[str, str]] = []
    timings: list[float] = []

    total_start = time.time()

    with sync_playwright() as p:
        # Login-only Playwright (o create migrou p/ HTTP em run_liquidacao.py); nada a
        # "assistir", então sempre headless — sem --show. Migração p/ HTTP dos demais fluxos
        # vai remover o --show deles depois.
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()

        login(page)

        for i, item in enumerate(items, 1):
            valor = parcela_value(item["valor_liquido"], info["num_parcelas"])
            console.rule(
                f"[bold cyan]\\[{i}/{len(items)}] {item['filename']} · empenho {item['numero']} — "
                f"R$ {item['valor_liquido']} ÷ {info['num_parcelas']} = R$ {valor}[/bold cyan]"
            )
            item_start = time.time()
            try:
                result = process_empenho(page, item, info)
                elapsed = time.time() - item_start
                timings.append(elapsed)
                if result == "created":
                    created.append(item["numero"])
                    console.print(
                        f"  [green]✓ Created[/green] [dim]({elapsed:.1f}s)[/dim]"
                    )
                elif result == "skipped_exists":
                    skipped_exists.append(item["numero"])
                    console.print(
                        f"  [yellow]⏭ Skipped — Liquidação already exists for {item['numero']} on {info['data']}[/yellow] [dim]({elapsed:.1f}s)[/dim]"
                    )
            except Exception as e:
                elapsed = time.time() - item_start
                timings.append(elapsed)
                failed.append((item["numero"], str(e)))
                console.print(
                    f"  [red]✗ Failed: {e}[/red] [dim]({elapsed:.1f}s)[/dim]"
                )
                slug = item["numero"].replace("/", "_")
                try:
                    page.screenshot(
                        path=f"debug_error_empenho_{slug}.png", full_page=True
                    )
                except Exception:
                    pass
                try:
                    abandon_dirty_form(page)
                except Exception:
                    pass

        browser.close()

    total_elapsed = time.time() - total_start

    table = Table(title="Create Empenho Liquidação — Summary")
    table.add_column("Empenho", style="bold")
    table.add_column("Status")
    table.add_column("Details")
    for n in created:
        table.add_row(n, "[green]Created[/green]", "")
    for n in skipped_exists:
        table.add_row(n, "[yellow]Skipped[/yellow]", f"Already exists for {info['data']}")
    for n, err in failed:
        table.add_row(n, "[red]Failed[/red]", err)

    console.print()
    console.print(table)
    if items:
        avg = total_elapsed / len(items)
        console.print(
            f"\n[dim]Total: {total_elapsed:.1f}s · {len(items)} item(s) · "
            f"avg {avg:.1f}s/item[/dim]"
        )


if __name__ == "__main__":
    main()
