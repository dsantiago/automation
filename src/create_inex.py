"""
Automate INEX registration as "Solicitação" (Compra/Contratação) on
itajai.e-publica.net — Gestão de Compras.

For every INEX PDF in INEX/solicitacoes/<pasta>/INEX*.pdf (via
extract_inex.process_pdf) drives the 3-step wizard end-to-end:

  Step 1 — Solicitação: Emissão (info.toml), Centro de custo = 0234,
           Descrição = "<CNPJ> <CONTRATADO> - <OBJETO>".
  Step 2 — Itens: one row per PDF table line. Material/Serviço = 101959
           (SERVIÇOS ARTÍSTICOS-CULTURAIS), Complemento = "<sub> - <modalidade>",
           Quantidade + Valor unitário from the PDF.
  Step 3 — Despesas: one row, Despesa = código do info.toml, Valor indicado = valor_total.
  Gerar  — verify success via URL transition to mode:"INFO".
  Liberar — reopen the record in mode:"INFO" and fire Movimentos → Liberar,
           flipping the badge NÃO LIBERADA → LIBERADA.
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
from src.create_convenio import dismiss_blocking_dialogs, wait_ready as _wait_ready_impl
from src.extract_inex import process_pdf, find_inex_pdfs

console = Console()


def wait_ready(page):
    """Tolerante ao timeout do overlay .pg-loading-screen (que sob carga/paralelo
    às vezes passa de 15s). Cada passo seguinte tem seu próprio poll/wait."""
    try:
        _wait_ready_impl(page)
    except Exception:
        pass

INEX_DIR = Path("INEX")

COMPRAS_BASE = f"https://itajai.e-publica.net/epublica/web/#/{ALIAS}/compras"

# Defaults — overridden by INEX/info.toml (centro_custo / material / despesa).
CENTRO_CUSTO = "0234"     # 0234 - FUNDAÇÃO CULTURAL DE ITAJAÍ
MATERIAL_CODE = "101959"  # 101959 - SERVIÇOS ARTÍSTICOS-CULTURAIS
DESPESA_CODE = ""         # vem do INEX/info.toml via _apply_config (sem fallback mockado)
DESPESA_CODES: list[str] = []   # idem; este caminho só sabe gravar a PRIMEIRA (ver add_despesa)

# Prefixo de teste (info.toml `test = N` → "TEST0N-"). Vazio = produção.
# Aplicado à Descrição da solicitação e ao Número da Inexigibilidade, para
# evitar colisão de valores únicos ([RW-0003]) durante os testes.
TEST_PREFIX = ""


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def brl_input(value: str) -> str:
    """'R$ 122.000,00' -> '122000,00' (strip R$, spaces, thousands dots)."""
    s = value.replace("R$", "").strip()
    return s.replace(".", "")


def build_descricao(data: dict) -> str:
    """'[TEST-prefix]<CNPJ> <CONTRATADO> - <OBJETO>' (objeto sem ':' final)."""
    objeto = (data.get("objeto") or "").rstrip().rstrip(":").rstrip()
    return f"{TEST_PREFIX}{data['documento']} {data['contratado']} - {objeto}"


def complemento(item: dict) -> str:
    """'<subcategoria> - <modalidade>'."""
    return f"{item['subcategoria']} - {item['modalidade']}".strip()


# ---------------------------------------------------------------------------
# Modal wait helpers
# ---------------------------------------------------------------------------

def wait_modal(page, modal_id: str, timeout: float = 20) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if page.evaluate(f"() => !!document.querySelector('#{modal_id}.in')"):
            return True
        page.wait_for_timeout(250)
    return False


def wait_modal_gone(page, modal_id: str, timeout: float = 20) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not page.evaluate(f"() => !!document.querySelector('#{modal_id}.in')"):
            return True
        page.wait_for_timeout(250)
    return False


def wait_no_modal(page, timeout: float = 20) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if page.evaluate("() => document.querySelectorAll('.modal.in').length") == 0:
            return True
        page.wait_for_timeout(250)
    return False


def confirm_atencao_if_present(page, *, timeout_ms: int = 2_500) -> bool:
    """Tick + Confirmar an 'Atenção' soft-validation modal, if any."""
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
    page.wait_for_timeout(1_200)
    wait_ready(page)
    return True


# ---------------------------------------------------------------------------
# Lookup modal (Material/Serviço and Despesa share #tableModal)
# ---------------------------------------------------------------------------

def _tablemodal_row_count(page) -> int:
    return page.evaluate(
        "() => document.querySelectorAll('#tableModal.in table tbody tr').length"
    )


def lookup_search_pick(page, query: str) -> None:
    """Inside the open #tableModal, search `query` and click the row whose CÓDIGO
    == query (não a 1ª linha cega). A busca 'Despesas LOA' é flaky no Enter (às
    vezes não dispara o filtro) E às vezes retorna mais de uma linha — pegar a
    primeira pegava a despesa ERRADA (→ CMP-0003). Faz poll até a linha do código
    aparecer, marca e confirma."""
    s = page.locator(
        "#tableModal.in input[ng-model='$ctrl.search.searchProperties.simple.value']"
    )
    if s.count() == 0:
        s = page.locator("#tableModal.in input[placeholder^='Pesquisar em:']")
    s = s.first
    s.click()
    s.fill("")
    s.press_sequentially(query, delay=70)
    page.wait_for_timeout(300)

    # Fire the search; retry the Enter até a linha cujo Código == query aparecer.
    marked = False
    for _ in range(5):
        s.press("Enter")
        deadline = time.time() + 4
        while time.time() < deadline:
            marked = page.evaluate(
                """(code) => {
                    const m=document.querySelector('#tableModal.in'); if(!m) return false;
                    const tr=[...m.querySelectorAll('table tbody tr')].find(t=>{
                        const cod=t.querySelector('td[data-title="Código"]')||t.querySelector('td');
                        return cod && cod.innerText.trim()===code;
                    });
                    if(!tr) return false;
                    const td=tr.querySelector('td[ng-click*="clickLinha"]')||tr.querySelector('td');
                    td.setAttribute('data-pick','desppick'); return true;
                }""",
                query,
            )
            if marked:
                break
            page.wait_for_timeout(300)
        if marked:
            break
        s.click()  # re-focus and try again
        page.wait_for_timeout(300)
    if not marked:
        raise RuntimeError(f"Lookup {query!r}: linha com Código {query!r} não apareceu")

    page.locator('#tableModal.in td[data-pick="desppick"]').click()
    page.wait_for_timeout(600)
    page.evaluate(
        """() => {
            const m = document.querySelector('#tableModal.in');
            const b = [...m.querySelectorAll('button')]
                .find(x => x.classList.contains('btn-primary') && /Confirmar/i.test(x.innerText));
            if (b) b.click();
        }"""
    )
    if not wait_modal_gone(page, "tableModal"):
        raise RuntimeError(f"Lookup modal não fechou após escolher {query!r}")
    page.wait_for_timeout(700)


# ---------------------------------------------------------------------------
# Navigation
# ---------------------------------------------------------------------------

def _current_record_id(page) -> str | None:
    """Parse the solicitação id from the emissaoCustom URL params, if present."""
    return page.evaluate(
        """() => {
            const m = location.href.match(/params=([^&]+)/);
            if (!m) return null;
            try {
                const p = JSON.parse(decodeURIComponent(m[1]));
                return (p && p.id) ? String(p.id) : null;
            } catch (e) { return null; }
        }"""
    )


def _read_solic_numero(page) -> str | None:
    """Read the solicitação 'NN/YYYY' from the page title (INFO view)."""
    return page.evaluate(
        r"""() => { const m=(document.title||'').match(/(\d+\/\d{4})/); return m ? m[1] : null; }"""
    )


def open_table(page) -> None:
    """Go to compras home and open the Solicitações table via the favorite card."""
    page.goto(COMPRAS_BASE, wait_until="commit", timeout=60_000)
    wait_ready(page)
    page.wait_for_timeout(2_500)
    page.get_by_text("Solicitação", exact=True).first.click()
    deadline = time.time() + 20
    while time.time() < deadline and "solicitacaoTable" not in page.url:
        page.wait_for_timeout(300)
    wait_ready(page)
    page.wait_for_selector("li.action-item-main", timeout=20_000)
    page.wait_for_timeout(1_000)


def open_new_compra(page) -> None:
    """Click Novo (+) and pick the 'Compra/contratação' leaf type.

    The leaf <li> fires its ng-click even while Playwright considers it
    'not visible' (it lives in a hover/dropdown panel), so fire the handler
    via JS. Retry the open+click a couple of times in case the menu hasn't
    rendered yet."""
    for attempt in range(3):
        dismiss_blocking_dialogs(page)
        page.evaluate(
            """() => {
                const b = document.querySelector('li.action-item-main[uib-tooltip="Novo"]');
                if (b) b.click();
            }"""
        )
        page.wait_for_timeout(1_500)
        clicked = page.evaluate(
            r"""() => {
                const li = [...document.querySelectorAll('li.action-item[ng-click*="executeAction"]')]
                    .find(e => /Compra\/contrata/i.test((e.innerText || '').trim()));
                if (!li) return false;
                li.click();
                return true;
            }"""
        )
        if clicked:
            deadline = time.time() + 20
            while time.time() < deadline and "emissaoCustom" not in page.url:
                page.wait_for_timeout(300)
            if "emissaoCustom" in page.url:
                wait_ready(page)
                page.wait_for_timeout(2_500)
                return
        page.wait_for_timeout(1_000)
    raise RuntimeError(f"Wizard não abriu após Novo → Compra/contratação (url={page.url})")


def click_proximo(page) -> None:
    page.evaluate(
        """() => {
            const b = [...document.querySelectorAll('button')]
                .find(x => /Pr[óo]ximo/i.test(x.innerText) && !x.closest('.modal')
                       && x.getBoundingClientRect().width > 0);
            if (b) b.click();
        }"""
    )
    page.wait_for_timeout(2_500)
    wait_ready(page)


# ---------------------------------------------------------------------------
# Wizard steps
# ---------------------------------------------------------------------------

def fill_step1(page, data: dict, emissao: str | None) -> None:
    # Emissão (optional; field comes prefilled)
    if emissao:
        d = page.locator("input[ng-model='$ctrl.inputValue']:visible").first
        d.click(click_count=3)
        d.press("Backspace")
        d.press_sequentially(emissao, delay=30)
        d.press("Tab")
        page.wait_for_timeout(400)

    # Centro de custo (ui-select) — drive the inner search input directly.
    # Verify the choice stuck (the match label shows the code); retry if not,
    # because a too-fast click on the dropdown row sometimes doesn't commit
    # and Gerar then fails with "É necessário informar Centro de custo!".
    def centro_selecionado() -> bool:
        return page.evaluate(
            f"""() => {{
                const m = document.querySelector('.ui-select-match-text, .ui-select-match span');
                return !!m && m.innerText.includes('{CENTRO_CUSTO}');
            }}"""
        )

    for _ in range(3):
        search = page.locator("input[ng-model='$select.search']").first
        search.click()
        search.fill("")
        search.press_sequentially(CENTRO_CUSTO, delay=70)
        page.wait_for_timeout(2_000)
        row = page.locator(".ui-select-choices-row", has_text=CENTRO_CUSTO).first
        try:
            row.wait_for(state="visible", timeout=8_000)
        except Exception:
            continue
        row.click()
        page.wait_for_timeout(800)
        if centro_selecionado():
            break
    if not centro_selecionado():
        raise RuntimeError(f"Centro de custo {CENTRO_CUSTO} não fixou no ui-select")
    page.wait_for_timeout(300)

    # Descrição — first textarea[ng-model="$ctrl.inputValue"] (2nd is Observação).
    # The old #_textarea_descricao_solicitacao id no longer exists in this build.
    desc = page.locator("textarea[ng-model='$ctrl.inputValue']").first
    desc.click()
    desc.fill(build_descricao(data))
    page.wait_for_timeout(400)
    got = page.evaluate(
        "() => { const t=document.querySelector(\"textarea[ng-model='$ctrl.inputValue']\"); return t ? t.value.length : 0; }"
    )
    if not got:
        raise RuntimeError("Descrição não foi preenchida (textarea $ctrl.inputValue)")


def add_item(page, item: dict) -> None:
    dismiss_blocking_dialogs(page)
    # + Novo (opens #formModal "Adicionar item")
    page.evaluate(
        """() => {
            const b = [...document.querySelectorAll('button[action-type="TABLE_FORM_NEW"]')]
                .find(x => !x.closest('.modal') && x.getBoundingClientRect().width > 0);
            if (b) b.click();
        }"""
    )
    if not wait_modal(page, "formModal"):
        raise RuntimeError("formModal (item) não abriu")
    page.wait_for_timeout(700)

    # Material/Serviço via magnifying glass (JS click — Playwright click gets intercepted)
    page.evaluate(
        """() => {
            const b = document.querySelector('.modal.in #select_material button[aria-label="Help"]');
            if (b) { b.scrollIntoView({block:'center'}); b.click(); }
        }"""
    )
    if not wait_modal(page, "tableModal"):
        raise RuntimeError("tableModal (material) não abriu")
    page.wait_for_timeout(700)
    lookup_search_pick(page, MATERIAL_CODE)

    # Complemento
    comp = page.locator("#formModal.in textarea[ng-model='$ctrl.inputValue']").first
    comp.click()
    comp.press_sequentially(complemento(item), delay=4)
    page.wait_for_timeout(250)

    # Quantidade
    qtd = page.locator("#formModal.in input[id*='_monetary_quantidade_']").first
    qtd.click()
    qtd.press_sequentially(str(item["quantidade"]), delay=30)
    qtd.press("Tab")
    page.wait_for_timeout(250)

    # Valor unitário
    vu = page.locator("#formModal.in input[id*='_monetary_valorUnitario_']").first
    vu.click()
    vu.press_sequentially(brl_input(item["valor_unit"]), delay=30)
    vu.press("Tab")
    page.wait_for_timeout(500)

    # Confirmar
    page.evaluate(
        """() => {
            const m = document.querySelector('#formModal.in');
            const b = [...m.querySelectorAll('button')]
                .find(x => x.classList.contains('btn-primary') && /Confirmar/i.test(x.innerText));
            if (b) b.click();
        }"""
    )
    if not wait_no_modal(page):
        raise RuntimeError(f"Item não confirmou: {complemento(item)!r}")
    page.wait_for_timeout(600)


def add_despesa(page, valor_total: str) -> None:
    """Inline-grid row. CRITICAL ORDER: fill Valor FIRST, then pick Despesa.
    Any stray click on the cell collapses the row and loses the inputs.

    UMA linha só: a validação no fim olha a primeira `tbody tr`, e a ordem crítica
    valor→lupa não sobreviveria a um laço sem retrabalho. Múltiplas despesas existem
    apenas no caminho HTTP (`src/inex_api.py`), que é o que o `inex.py` roda.
    """
    if len(DESPESA_CODES) > 1:
        raise RuntimeError(
            f"este caminho (Playwright) grava uma despesa só, e o info.toml tem "
            f"{DESPESA_CODES} — use o pipeline HTTP: uv run inex.py"
        )
    dismiss_blocking_dialogs(page)
    # + Novo (DRAFT_NEW_ROW) creates an inline editable row
    page.evaluate(
        """() => {
            const b = [...document.querySelectorAll('button[action-type="DRAFT_NEW_ROW"]')]
                .find(x => x.getBoundingClientRect().width > 0);
            if (b) b.click();
        }"""
    )
    vi = page.locator("input[ng-model='$ctrl.row[$ctrl.head.key]']").first
    vi.wait_for(state="visible", timeout=10_000)
    page.wait_for_timeout(500)

    # 1) Valor indicado FIRST
    vi.click()
    vi.fill(brl_input(valor_total))
    page.wait_for_timeout(400)

    # 2) Despesa via lupa (no intermediate clicks!)
    page.evaluate(
        """() => {
            const b = document.querySelector('#select_despesa button[aria-label="Help"]');
            if (b) { b.scrollIntoView({block:'center'}); b.click(); }
        }"""
    )
    if not wait_modal(page, "tableModal"):
        raise RuntimeError("tableModal (despesa) não abriu")
    page.wait_for_timeout(800)
    lookup_search_pick(page, DESPESA_CODE)
    page.wait_for_timeout(800)

    # Verify the despesa landed in the row (else Gerar would fail with CMP-0003).
    ok = page.evaluate(
        f"""() => {{
            for (const t of document.querySelectorAll('table')) {{
                const h = t.querySelector('thead');
                if (h && /Valor indicado/i.test(h.innerText)) {{
                    const tr = t.querySelector('tbody tr');
                    return tr ? tr.innerText.includes('{DESPESA_CODE}') : false;
                }}
            }}
            return false;
        }}"""
    )
    if not ok:
        raise RuntimeError(f"Despesa {DESPESA_CODE} não fixou na linha após o lookup")


def gerar_and_verify(page, numero_inex: str) -> str | None:
    dismiss_blocking_dialogs(page)
    page.evaluate(
        """() => {
            const b = [...document.querySelectorAll('button')]
                .find(x => /Gerar/i.test(x.innerText) && !x.closest('.modal')
                       && x.getBoundingClientRect().width > 0);
            if (b) b.click();
        }"""
    )
    page.wait_for_timeout(2_000)
    confirm_atencao_if_present(page)
    wait_ready(page)

    # Success signals (observed across runs):
    #  - URL transitions to mode:"INFO" (manual path), OR
    #  - the status badge changes to "CADASTRADO" (script path; URL stays EDIT), OR
    #  - an [RW-0001] / "sucesso" banner appears.
    deadline = time.time() + 15
    while time.time() < deadline:
        if "INFO" in page.url and "emissaoCustom" in page.url:
            return _current_record_id(page)
        ok = page.evaluate(
            """() => {
                const body = document.body.innerText || '';
                return /\\bCADASTRADO\\b/.test(body) || /RW-0001/.test(body)
                    || /inserid[oa] com sucesso/i.test(body);
            }"""
        )
        if ok:
            return _current_record_id(page)
        page.wait_for_timeout(500)

    diag = page.evaluate(
        """() => {
            const parts = ['URL: ' + location.href];
            const seen = new Set();
            ['.alert:not(.ng-hide)', '.swal2-container', '.modal.in',
             '[role="alert"]', '.help-block:not(.ng-hide)', '.has-error']
              .forEach(sel => document.querySelectorAll(sel).forEach(el => {
                const t = (el.innerText || '').trim();
                if (t && !seen.has(t)) { seen.add(t); parts.push('[' + sel + '] ' + t.slice(0, 300)); }
              }));
            return parts.join('\\n---\\n');
        }"""
    )
    raise RuntimeError(f"Gerar não confirmou (sem mode:INFO).\n{diag}")


# ---------------------------------------------------------------------------
# Liberar (Movimentos → Liberar)
# ---------------------------------------------------------------------------

def _find_nao_liberada_id(page, documento: str) -> str | None:
    """Fallback: on the Solicitações table, search by CNPJ/CPF and open the
    highest-número 'Não liberada' row, returning its record id from the URL."""
    open_table(page)
    s = page.locator("input[placeholder='Buscar em todos']").first
    s.click()
    s.fill("")
    s.press_sequentially(documento, delay=40)
    s.press("Enter")
    page.wait_for_timeout(2_000)
    wait_ready(page)
    # Click the "Visualizar" (>) icon of the highest-número 'Não liberada' row.
    opened = page.evaluate(
        r"""() => {
            const rows = [...document.querySelectorAll('table tbody tr')]
                .filter(tr => tr.querySelectorAll('td').length);
            let best = null, bestNum = -1;
            for (const tr of rows) {
                if (!/N[ÃA]O\s+liberada/i.test(tr.innerText || '')) continue;
                const cell = (tr.querySelector('td')?.innerText || '');
                const m = cell.match(/(\d+)\/\d{4}/);
                const num = m ? parseInt(m[1], 10) : 0;
                if (num > bestNum) { bestNum = num; best = tr; }
            }
            if (!best) return false;
            const btn = best.querySelector('.btn.epublica-button');
            if (btn) { btn.click(); return true; }
            return false;
        }"""
    )
    if not opened:
        return None
    deadline = time.time() + 15
    while time.time() < deadline:
        rid = _current_record_id(page)
        if rid:
            return rid
        page.wait_for_timeout(400)
    return None


def _click_liberar(page, *, timeout: float = 15) -> bool:
    """Fire the Movimentos → Liberar action-item (enabled only in INFO mode).
    The leaf lives in a collapsed panel, so its ng-click is fired via JS."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        state = page.evaluate(
            """() => {
                const li = [...document.querySelectorAll('li.action-item')]
                    .find(e => (e.innerText || '').trim() === 'Liberar');
                if (!li) return 'NO_LI';
                if (li.className.includes('disabled')) return 'DISABLED';
                li.click();
                return 'CLICKED';
            }"""
        )
        if state == "CLICKED":
            return True
        page.wait_for_timeout(500)
    return False


def liberar_solicitacao(page, rid: str | None, data: dict) -> None:
    """Reopen the just-created solicitação in INFO mode and click Movimentos →
    Liberar, flipping the badge NÃO LIBERADA → LIBERADA. No confirmation modal
    is shown — the status changes in place."""
    dismiss_blocking_dialogs(page)
    if not rid:
        rid = _find_nao_liberada_id(page, data["documento"])
    if not rid:
        raise RuntimeError("Liberar: não localizei o id da solicitação criada")

    # INFO mode enables the right-side action items (they are disabled in EDIT).
    page.evaluate("() => { window.onbeforeunload = null; }")
    info_url = (
        f"{COMPRAS_BASE}/secure/solicitacao/emissaoCustom"
        f"?params=%7B%22id%22:{rid},%22mode%22:%22INFO%22%7D"
    )
    page.goto(info_url, wait_until="commit", timeout=60_000)
    wait_ready(page)
    page.wait_for_timeout(1_500)

    if not _click_liberar(page):
        raise RuntimeError(f"Liberar: ação indisponível/não clicável (id={rid})")
    page.wait_for_timeout(1_500)
    confirm_atencao_if_present(page)  # harmless if none appears

    # Verify the status badge flipped to LIBERADA (exact, to exclude NÃO LIBERADA).
    deadline = time.time() + 12
    while time.time() < deadline:
        ok = page.evaluate(
            r"""() => {
                const els = [...document.querySelectorAll('.label,.badge,span')];
                const liberada = els.some(e => (e.innerText || '').trim().toUpperCase() === 'LIBERADA');
                const nao = els.some(e => /N[ÃA]O\s+LIBERADA/i.test((e.innerText || '').trim()));
                return liberada && !nao;
            }"""
        )
        if ok:
            return
        page.wait_for_timeout(500)
    raise RuntimeError(f"Liberar: status não mudou para LIBERADA (id={rid})")


# ---------------------------------------------------------------------------
# Recovery
# ---------------------------------------------------------------------------

def abandon_dirty_form(page) -> None:
    page.evaluate("() => { window.onbeforeunload = null; }")
    page.goto(COMPRAS_BASE, wait_until="commit", timeout=60_000)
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
# Per-INEX orchestration
# ---------------------------------------------------------------------------

def process_inex(page, data: dict, emissao: str | None, cfg: dict, resume: bool = False) -> str:
    """Cria a Solicitação (+libera) e, em seguida, o Processo de Compra
    (Inexigibilidade). Com resume=True, se o Processo já existir, só completa o
    que falta (liberar/publicar) em vez de recriar. Returns 'created'."""
    import src.create_processo as cp  # lazy: evita import circular

    if resume:
        numero_field = f"{TEST_PREFIX}INEX-{data['numero_inex']}"
        existing = cp.find_existing_processo(page, numero_field)
        if existing:
            console.print(
                f"  [yellow]→ Processo {numero_field} já existe (id {existing}) — completando…[/yellow]"
            )
            cp.complete_processo(page, existing, data, emissao, cfg, TEST_PREFIX)
            return "created"

    dismiss_blocking_dialogs(page)

    console.print("  [dim]→ Abrindo tabela de Solicitações…[/dim]")
    open_table(page)

    console.print("  [dim]→ Novo → Compra/Contratação…[/dim]")
    open_new_compra(page)

    console.print(
        f"  [dim]→ Passo 1 — Centro {CENTRO_CUSTO} · Descrição ({data['documento']})…[/dim]"
    )
    fill_step1(page, data, emissao)

    console.print(f"  [dim]→ Próximo → Itens ({len(data['itens'])} itens)…[/dim]")
    click_proximo(page)
    for i, item in enumerate(data["itens"], 1):
        console.print(f"     [dim]· item {i}/{len(data['itens'])}: {complemento(item)}[/dim]")
        add_item(page, item)

    console.print(f"  [dim]→ Próximo → Despesas ({DESPESA_CODE})…[/dim]")
    click_proximo(page)
    add_despesa(page, data["valor_total"])

    console.print("  [dim]→ Gerar…[/dim]")
    rid = gerar_and_verify(page, data["numero_inex"])

    console.print("  [dim]→ Liberar solicitação (Movimentos → Liberar)…[/dim]")
    liberar_solicitacao(page, rid, data)
    solic_numero = _read_solic_numero(page)
    console.print(f"  [green]✓ Solicitação liberada[/green] [dim]({solic_numero or '?'})[/dim]")

    # --- Etapa 2: Processo de Compra (Inexigibilidade) ---
    cp.process_compra(page, data, cfg, emissao, TEST_PREFIX, solic_numero)
    return "created"


# ---------------------------------------------------------------------------
# Config + workers (paralelismo por processo)
# ---------------------------------------------------------------------------

def _apply_config(cfg: dict) -> None:
    """Aplica o info.toml aos globais do módulo (necessário em cada processo
    worker, pois o multiprocessing 'spawn' reimporta com os defaults)."""
    global CENTRO_CUSTO, MATERIAL_CODE, DESPESA_CODE, DESPESA_CODES, TEST_PREFIX
    CENTRO_CUSTO = cfg.get("centro_custo", CENTRO_CUSTO)
    MATERIAL_CODE = cfg.get("material", MATERIAL_CODE)
    # `despesas = [...]` é o formato de hoje; `despesa = "..."` continua valendo. Sem ler
    # a chave plural, um info.toml novo deixaria DESPESA_CODE vazio e o erro sairia lá na
    # tela, como "despesa '' não fixou na linha".
    codigos = cfg.get("despesas") or ([cfg["despesa"]] if cfg.get("despesa") else [])
    DESPESA_CODES = [str(d).strip() for d in codigos if str(d).strip()]
    DESPESA_CODE = DESPESA_CODES[0] if DESPESA_CODES else DESPESA_CODE
    test = cfg.get("test")
    TEST_PREFIX = f"TEST{int(test):02d}-" if test else ""


def _process_items(items, emissao, cfg, *, headless=True, tag="", resume=False):
    """Loga uma vez e processa uma lista de INEX em sequência (solicitação +
    processo). Retorna lista de (numero, ok: bool, detail: str, elapsed: float)."""
    _apply_config(cfg)
    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        page = browser.new_page()
        for attempt in range(3):
            try:
                login(page)
                break
            except Exception:
                if attempt == 2:
                    raise
                page.wait_for_timeout(4_000)
        for data in items:
            console.rule(
                f"[bold cyan]{tag}INEX {data['numero_inex']} · "
                f"{data['contratado']} · {data['valor_total']}[/bold cyan]"
            )
            t0 = time.time()
            try:
                process_inex(page, data, emissao, cfg, resume=resume)
                dt = time.time() - t0
                results.append((data["numero_inex"], True, "", dt))
                console.print(f"  [green]✓ {tag}Criado[/green] [dim]({dt:.0f}s)[/dim]")
            except Exception as e:  # noqa: BLE001
                dt = time.time() - t0
                results.append((data["numero_inex"], False, str(e), dt))
                console.print(f"  [red]✗ {tag}Falhou: {e}[/red] [dim]({dt:.0f}s)[/dim]")
                slug = (data["numero_inex"] or "x").replace("/", "_")
                try:
                    page.screenshot(path=f"debug_inex_{tag}{slug}.png".replace("·", ""), full_page=True)
                except Exception:
                    pass
                try:
                    abandon_dirty_form(page)
                except Exception:
                    pass
        browser.close()
    return results


def _worker(payload):
    """Entry point de cada processo paralelo (precisa ser picklable e top-level)."""
    chunk, emissao, cfg, wid, resume = payload
    time.sleep(wid * 4)  # escalona os logins p/ não logar todos ao mesmo tempo
    return _process_items(chunk, emissao, cfg, headless=True, tag=f"w{wid}·", resume=resume)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Cria Solicitações (INEX) em Gestão de Compras a partir dos PDFs"
    )
    parser.add_argument("--show", action="store_true", help="Mostra o navegador (só serial)")
    parser.add_argument(
        "--workers", type=int, default=1,
        help="Processos paralelos (cada um com seu browser/login). >1 força headless.",
    )
    parser.add_argument(
        "--resume", action="store_true",
        help="Se o Processo já existir, completa o que falta (liberar/publicar) "
             "em vez de recriar. Use para re-rodar falhas sem bumpar `test`.",
    )
    parser.add_argument(
        "filtro", nargs="?",
        help="Opcional: processa só os INEX cujo número contém este texto (ex.: 012)",
    )
    args = parser.parse_args()

    info_path = INEX_DIR / "info.toml"
    cfg: dict = {}
    if info_path.exists():
        with open(info_path, "rb") as f:
            cfg = tomllib.load(f)
    emissao = cfg.get("emissao")
    _apply_config(cfg)

    pdfs = find_inex_pdfs()
    if not pdfs:
        console.print("[red]Nenhum PDF de INEX encontrado em INEX/solicitacoes/[/red]")
        sys.exit(1)

    items: list[dict] = []
    for pdf in pdfs:
        data = process_pdf(pdf)
        if data["extraction_errors"]:
            console.print(f"[yellow]Pulando {pdf.name}: {data['extraction_errors']}[/yellow]")
            continue
        if args.filtro and args.filtro not in (data["numero_inex"] or ""):
            continue
        items.append(data)

    workers = max(1, args.workers)
    if workers > 1 and args.show:
        console.print("[yellow]--show ignorado: paralelo roda sempre headless.[/yellow]")
    console.print(
        f"Encontrados [bold]{len(items)}[/bold] INEX para cadastrar "
        f"· emissão=[bold]{emissao or '(padrão do sistema)'}[/bold] "
        f"· centro=[bold]{CENTRO_CUSTO}[/bold] · material=[bold]{MATERIAL_CODE}[/bold] "
        f"· despesa(s)=[bold]{', '.join(DESPESA_CODES) or DESPESA_CODE}[/bold] "
        f"· prefixo=[bold]{TEST_PREFIX or '(produção)'}[/bold] "
        f"· workers=[bold]{workers}[/bold]\n"
    )

    total_start = time.time()
    results: list[tuple] = []

    if workers > 1 and len(items) > 1:
        from concurrent.futures import ProcessPoolExecutor

        chunks = [items[i::workers] for i in range(workers)]
        chunks = [c for c in chunks if c]
        with ProcessPoolExecutor(max_workers=len(chunks)) as ex:
            futs = [ex.submit(_worker, (chunk, emissao, cfg, i, args.resume)) for i, chunk in enumerate(chunks)]
            for f in futs:
                results.extend(f.result())
    else:
        results = _process_items(items, emissao, cfg, headless=not args.show, resume=args.resume)

    total = time.time() - total_start
    n_ok = sum(1 for _, ok, _, _ in results if ok)
    n_fail = len(results) - n_ok
    table = Table(title="Criação de INEX (Solicitação + Processo) — Resumo")
    table.add_column("INEX", style="bold")
    table.add_column("Status")
    table.add_column("Detalhe")
    for numero, ok, detail, _ in results:
        if ok:
            table.add_row(numero, "[green]Criado[/green]", "")
        else:
            table.add_row(numero, "[red]Falhou[/red]", detail[:60])
    console.print()
    console.print(table)
    if results:
        console.print(
            f"\n[dim]Total: {total:.1f}s · {len(results)} INEX "
            f"({n_ok} ok, {n_fail} falhou) · workers={workers}[/dim]"
        )


if __name__ == "__main__":
    main()
