"""
Automate the Processo de Compra (Inexigibilidade) on itajai.e-publica.net,
created from an already-LIBERATED Solicitação. Imported by create_inex.py.

Pipeline (replicating reference id 10474, validated end-to-end via Playwright):

  Wizard (4 steps) + Gerar:
    Edital            — Emissão, Número (TEST-prefix + INEX-<n>), Finalidade=8,
                        Forma de julgamento=Global, Embasamento=6 (Lei 14.133/2021
                        Art. 74, I), Instrumento="Ato que autoriza a Contratação
                        Direta", Responsável jurídico (toml), Controla qtd=Sim,
                        Indicação no PCA=Sim, Tipos de pesquisa=31, Objeto +
                        Justificativa (PDF; Justificativa truncada a 999 chars).
    Execução/Entrega  — Previsão início (toml emissao), Tipo de entrega (toml),
                        Prazo/Local="DETERMINADO PELA FCI", Forma de pagamento
                        (toml), Condições="EM ATÉ 30 DIAS APÓS RECEBIMENTO DA NF".
    Itens             — Gerar Itens a partir da Solicitação liberada.
    Despesas          — Despesa (código do info.toml) + valor (reusa create_inex.add_despesa).
  Dados Complementares: Documentos Exigidos (9 fixos), Participantes (CNPJ do PDF),
                        Textos (11, com upload), Configurações (04.01 = 8 Serviços).
  Movimentos:           Liberar (Atenção c/ N checkboxes), Publicar (Tipo 9, Veículo
                        10, URL do toml).
"""

import time
from pathlib import Path

from src.create_convenio import dismiss_blocking_dialogs, wait_ready as _wait_ready_impl
from src.extract_inex import find_by_code
from src.create_inex import (
    COMPRAS_BASE,
    INEX_DIR,
    console,
    add_despesa,
    click_proximo,
    wait_modal,
    wait_modal_gone,
    _current_record_id,
)

# ---------------------------------------------------------------------------
# Fixed values (sempre iguais) — confirmados contra a referência 10474
# ---------------------------------------------------------------------------
FINALIDADE_CODE = "8"           # 8 - Contratação de Serviços
EMBASAMENTO_CODE = "6"          # 6 - Lei 14.133/2021 Art. 74, I
TIPOS_PESQUISA_CODE = "31"      # 31 - Contratações similares da Administração
FORMA_JULGAMENTO = "Global"
INSTRUMENTO = "Ato que autoriza a Contratação Direta"
CONTROLA_QTD = "Sim"
INDICACAO_PCA = "Sim"
PRAZO_ENTREGA = "DETERMINADO PELA FCI"
LOCAL_ENTREGA = "DETERMINADO PELA FCI"
CONDICOES_PAGAMENTO = "EM ATÉ 30 DIAS APÓS RECEBIMENTO DA NOTA FISCAL"
CONFIG_CATEGORIA_CODE = "8"     # Configurações 04.01 Categoria do processo → 8 Serviços
PUB_TIPO_VEICULO_CODE = "9"     # 9 - Internet
PUB_VEICULO_CODE = "10"         # 10 - Site Prefeitura Municipal de Itajaí

DOCUMENTOS_EXIGIDOS = [
    "90309", "90343", "90344", "90349", "90375",
    "90376", "90377", "90400", "90580",
]

# Textos: (tipo_code, nome, source). nome callable recebe `data`.
# O arquivo de cada texto é achado PELO PRÓPRIO CÓDIGO: o PDF é o que começa com
# ele ("02.09 TERMO DE REFERENCIA (TR).pdf" → texto 02.09). Só o source diz ONDE
# procurar:
#   "pdf"     = o próprio PDF do INEX (é ele o texto; não leva prefixo no nome)
#   "globais" = INEX/globais/<code> *.pdf   — comuns a todos os INEX do lote
#   "inex"    = <pasta do INEX>/<code> *.pdf — específicos do fornecedor
TEXTOS = [
    ("02.06.05", lambda d: f"INEX {d['numero_inex']}", "pdf"),
    ("02.09", "TERMO DE REFERÊNCIA", "globais"),
    ("02.12", "PARECER TÉCNICO", "globais"),
    ("02.25", "ETP", "globais"),
    ("02.26", "DFD", "globais"),
    ("02.28", "RAZÃO DE ESCOLHA DO CONTRATADO", "inex"),
    ("02.30", "COMPROVAÇÃO DE HABILITAÇÃO", "inex"),
    ("02.31", "JUSTIFICATIVA DE PREÇO", "globais"),
    ("02.32", "AUTORIZAÇÃO DA AUTORIDADE COMPETENTE", "globais"),
    ("02.33", "COMPROVANTE DE PUBLICAÇÃO", "inex"),
    ("02.34", "JUSTIFICATIVA DA INEX", "globais"),
]

# Textos que só entram se o PDF estiver na pasta do INEX. 02.33 (comprovante de
# publicação) nem sempre chega junto do lote — faltar não é motivo para derrubar o
# INEX inteiro, mas some calado se não avisar, então resolve_textos() loga o pulo.
TEXTOS_OPCIONAIS = {"02.33"}

# Overridden by INFO.toml via process_compra()
RESPONSAVEL_JURIDICO = "96"
TIPO_ENTREGA = "Fracionada"
FORMA_PAGAMENTO = "A prazo"
URL_PUBLICACAO = "https://intranet2.itajai.sc.gov.br/jornal-municipio/portal/"
TEST_PREFIX = ""

PROC_BASE = f"{COMPRAS_BASE}/secure/processo/licitatorio"


def wait_ready(page):
    """Tolerante: o overlay .pg-loading-screen às vezes demora >15s neste SPA.
    Engolimos o timeout — cada passo seguinte já tem seu próprio poll/wait."""
    try:
        _wait_ready_impl(page)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Small JS prelude reused inside evaluate() bodies
# ---------------------------------------------------------------------------
_HELPERS = """
  const findLabel = (t) => [...document.querySelectorAll('*')]
    .find(el => el.children.length === 0 && (el.textContent || '').trim() === t);
  const nearest = (l, sel) => { let n=l,d=0; while(n&&d<6){ const c=n.querySelector?n.querySelector(sel):null; if(c) return c; n=n.parentElement; d++; } return null; };
  const setNative = (el, v) => {
    const proto = el.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
    const set = Object.getOwnPropertyDescriptor(proto, 'value').set;
    el.focus(); set.call(el, v);
    el.dispatchEvent(new Event('input', {bubbles:true}));
    el.dispatchEvent(new Event('change', {bubbles:true}));
  };
"""


# ---------------------------------------------------------------------------
# Field setters
# ---------------------------------------------------------------------------

def _set_textarea(page, label, text):
    n = page.evaluate(
        "(arg) => { const {label,text}=arg;" + _HELPERS + """
        const l=findLabel(label); const ta=l&&nearest(l,'textarea'); if(!ta) return -1;
        setNative(ta, text); ta.blur(); return ta.value.length;
        }""",
        {"label": label, "text": text},
    )
    if not n or n <= 0:
        raise RuntimeError(f"Textarea {label!r} não preenchida (ret={n})")


def _set_input_by_label(page, label, text):
    n = page.evaluate(
        "(arg) => { const {label,text}=arg;" + _HELPERS + """
        const l=findLabel(label); const i=l&&nearest(l,'input'); if(!i) return -1;
        setNative(i, text); return i.value.length;
        }""",
        {"label": label, "text": text},
    )
    if not n or n <= 0:
        raise RuntimeError(f"Input {label!r} não preenchido (ret={n})")


def _set_input_ngmodel(page, ng_model, text):
    n = page.evaluate(
        "(arg) => { const {ng,text}=arg;" + _HELPERS + """
        const i=[...document.querySelectorAll('input[ng-model="'+ng+'"]')]
            .find(x => x.getBoundingClientRect().width>0 && !x.closest('.modal'));
        if(!i) return -1; setNative(i, text); return i.value.length;
        }""",
        {"ng": ng_model, "text": text},
    )
    if not n or n <= 0:
        raise RuntimeError(f"Input ng-model={ng_model!r} não preenchido (ret={n})")


def _set_enum_by_text(page, label, text):
    res = page.evaluate(
        "(arg) => { const {label,text}=arg;" + _HELPERS + """
        const l=findLabel(label); if(!l) return 'NO_LABEL';
        const s=nearest(l,'select'); if(!s) return 'NO_SELECT';
        const opt=[...s.options].find(o => o.text.trim()===text); if(!opt) return 'NO_OPT';
        s.value=opt.value; s.dispatchEvent(new Event('change',{bubbles:true}));
        return s.options[s.selectedIndex].text.trim()===text ? 'OK' : 'BAD';
        }""",
        {"label": label, "text": text},
    )
    if res != "OK":
        raise RuntimeError(f"Select {label!r}={text!r}: {res}")


def _set_enum_by_key(page, key, text, *, only_if_empty=False):
    """Enum (select) localizado pela CHAVE do formly, não pelo label.

    O e-Publica renderiza cada campo num wrapper `formly_{n}_{tipo}_{chave}_{i}`
    (ex.: `formly_2_enum_tipoContrato_7`) — a chave vem do backend
    (`GET .../movimento/fields`) e é estável; o LABEL não é. Na v3.27 o label de
    `tipoContrato` virou "Tipo de envio" e um campo novo (`formaEntrega`) passou a
    se chamar "Tipo" — quem buscava por label pegava o campo errado.

    `only_if_empty=True` respeita o que o próprio sistema já preencheu (ex.: campos
    herdados do Processo ao entrar pelo "Contratar").

    Preferir esta função a `_set_enum_by_text` em telas já mapeadas por chave.
    """
    res = page.evaluate(
        """(arg) => { const {key,text,onlyIfEmpty}=arg;
        const w=document.querySelector('[id*="_enum_'+key+'_"]'); if(!w) return 'NO_FIELD';
        const s=w.querySelector('select'); if(!s) return 'NO_SELECT';
        // AngularJS usa "? undefined:undefined ?" como valor da opção fantasma
        if(onlyIfEmpty && s.value && !s.value.startsWith('?')) return 'KEPT';
        const opt=[...s.options].find(o => o.text.trim()===text); if(!opt) return 'NO_OPT:'+[...s.options].map(o=>o.text.trim()).join('|');
        s.value=opt.value; s.dispatchEvent(new Event('change',{bubbles:true}));
        return s.options[s.selectedIndex].text.trim()===text ? 'OK' : 'BAD';
        }""",
        {"key": key, "text": text, "onlyIfEmpty": only_if_empty},
    )
    if res not in ("OK", "KEPT"):
        raise RuntimeError(f"Enum {key!r}={text!r}: {res}")
    return res


def _set_date(page, id_substr, value):
    sel = f'[id*="{id_substr}"] input'
    e = page.locator(sel).first
    e.wait_for(state="visible", timeout=10_000)
    page.evaluate(
        "(sel) => { const d=document.querySelector(sel); if(d){ d.focus(); d.value=''; d.dispatchEvent(new Event('input',{bubbles:true})); } }",
        sel,
    )
    e.press_sequentially(value, delay=30)
    page.wait_for_timeout(300)


def _pick_uiselect(page, label, query):
    """Open the ui-select near `label`, type `query` in its search, click the
    first matching choice row."""
    page.evaluate(
        "(arg) => { const {label,query}=arg;" + _HELPERS + """
        const l=findLabel(label); const ui=l&&nearest(l,'.ui-select-container'); if(!ui) return;
        const tog=ui.querySelector('.ui-select-toggle, .ui-select-match'); if(tog) tog.click();
        const s=ui.querySelector('input[ng-model="$select.search"]');
        if(s) setNative(s, query);
        }""",
        {"label": label, "query": query},
    )
    page.wait_for_timeout(1_500)
    if not page.evaluate("() => document.querySelectorAll('.ui-select-choices-row').length"):
        raise RuntimeError(f"ui-select {label!r}: nenhuma opção para {query!r}")
    page.locator(".ui-select-choices-row").first.click()
    page.wait_for_timeout(600)


# ---------------------------------------------------------------------------
# #tableModal lupa helpers
# ---------------------------------------------------------------------------

def _open_lupa(page, wrapper_id):
    page.evaluate(
        "(wid) => { const b=document.querySelector('[id=\"'+wid+'\"] button[aria-label=\"Help\"]'); if(b){ b.scrollIntoView({block:'center'}); b.click(); } }",
        wrapper_id,
    )
    if not wait_modal(page, "tableModal"):
        raise RuntimeError(f"Lupa {wrapper_id} não abriu")
    page.wait_for_timeout(700)


def _tablemodal_rows(page):
    return page.evaluate("() => document.querySelectorAll('#tableModal.in table tbody tr').length")


def _tablemodal_search(page, query):
    s = page.locator("#tableModal.in input[ng-model='$ctrl.search.searchProperties.simple.value']")
    if s.count() == 0:
        s = page.locator("#tableModal.in input[placeholder^='Pesquisar em:']")
    s = s.first
    s.click()
    s.fill(str(query))
    rows = 0
    for _ in range(4):
        s.press("Enter")
        deadline = time.time() + 4
        while time.time() < deadline:
            rows = _tablemodal_rows(page)
            if rows > 0:
                break
            page.wait_for_timeout(300)
        if rows > 0:
            break
        s.click()
        page.wait_for_timeout(300)
    if rows == 0:
        raise RuntimeError(f"Lookup {query!r}: nenhum resultado")


def _tablemodal_confirm(page):
    page.evaluate(
        """() => { const m=document.querySelector('#tableModal.in'); if(!m) return;
            const b=[...m.querySelectorAll('button')].find(x=>x.classList.contains('btn-primary')&&/Confirmar/i.test(x.innerText));
            if(b) b.click(); }"""
    )
    if not wait_modal_gone(page, "tableModal"):
        raise RuntimeError("Lookup não fechou após Confirmar")
    page.wait_for_timeout(600)


# Marca a célula (qualquer <td> cujo texto == code) de uma linha do #tableModal.
_MARK_CODE_JS = """(code) => {
    const m=document.querySelector('#tableModal.in'); if(!m) return false;
    for (const tr of m.querySelectorAll('table tbody tr')) {
        const tds=[...tr.querySelectorAll('td')];
        const cell=tds.find(td => td.innerText.trim()===code);
        if (cell) { cell.setAttribute('data-pick','tmpick'); return true; }
    }
    return false;
}"""


def _tablemodal_pick_code(page, code, *, confirm=True, timeout=6):
    """Em lookups PRÉ-CARREGADOS (sem busca): aguarda a linha com Código == code
    aparecer, clica nela (clickLinha), Confirmar."""
    code = str(code)
    deadline = time.time() + timeout
    marked = False
    while time.time() < deadline:
        marked = page.evaluate(_MARK_CODE_JS, code)
        if marked:
            break
        page.wait_for_timeout(300)
    if not marked:
        raise RuntimeError(f"Código {code} não encontrado no lookup")
    page.locator('#tableModal.in td[data-pick="tmpick"]').click()
    page.wait_for_timeout(400)
    if confirm:
        _tablemodal_confirm(page)


def _tablemodal_search_pick(page, query, code, *, confirm=True):
    """Lookups com lista grande ("Buscar em todos"): digita `query`, e fica
    pressionando Enter até a linha com Código == code aparecer (o filtro é XHR e
    a lista vem pré-carregada, então não dá para confiar só em 'há linhas')."""
    code = str(code)
    s = page.locator("#tableModal.in input[ng-model='$ctrl.search.searchProperties.simple.value']")
    if s.count() == 0:
        s = page.locator("#tableModal.in input[placeholder^='Pesquisar em:']")
    s = s.first
    s.click()
    s.fill(str(query))
    deadline = time.time() + 14
    marked = False
    while time.time() < deadline and not marked:
        s.press("Enter")
        sub = time.time() + 3
        while time.time() < sub:
            marked = page.evaluate(_MARK_CODE_JS, code)
            if marked:
                break
            page.wait_for_timeout(300)
        if not marked:
            s.click()
    if not marked:
        raise RuntimeError(f"Código {code} não encontrado (busca {query!r})")
    page.locator('#tableModal.in td[data-pick="tmpick"]').click()
    page.wait_for_timeout(400)
    if confirm:
        _tablemodal_confirm(page)


def _tablemodal_pick_contains(page, needle, *, confirm=True, timeout=6):
    deadline = time.time() + timeout
    marked = False
    while time.time() < deadline:
        marked = page.evaluate(
            """(needle) => {
                const m=document.querySelector('#tableModal.in'); if(!m) return false;
                const tr=[...m.querySelectorAll('table tbody tr')].find(tr=>(tr.innerText||'').includes(needle));
                if(!tr) return false;
                const td=tr.querySelector('td[ng-click*="clickLinha"]')||tr.querySelector('td');
                td.setAttribute('data-pick','tmpick'); return true;
            }""",
            needle,
        )
        if marked:
            break
        page.wait_for_timeout(300)
    if not marked:
        raise RuntimeError(f"Lookup: linha contendo {needle!r} não encontrada")
    page.locator('#tableModal.in td[data-pick="tmpick"]').click()
    page.wait_for_timeout(400)
    if confirm:
        _tablemodal_confirm(page)


def _tablemodal_check_code(page, code, *, confirm=True, timeout=6):
    code = str(code)
    deadline = time.time() + timeout
    res = "NO_ROW"
    while time.time() < deadline:
        res = page.evaluate(
            """(code) => {
                const m=document.querySelector('#tableModal.in'); if(!m) return 'NO_MODAL';
                const tr=[...m.querySelectorAll('table tbody tr')].find(tr=>[...tr.querySelectorAll('td')].some(td=>td.innerText.trim()===code));
                if(!tr) return 'NO_ROW';
                const cb=tr.querySelector('input[type=checkbox]'); if(!cb) return 'NO_CB';
                if(!cb.checked) cb.click();
                return cb.checked ? 'OK' : 'FAIL';
            }""",
            code,
        )
        if res == "OK":
            break
        page.wait_for_timeout(300)
    if res != "OK":
        raise RuntimeError(f"Checkbox código {code}: {res}")
    if confirm:
        _tablemodal_confirm(page)


_ATENCAO_FIND = "[...document.querySelectorAll('.modal.in')].find(x=>/Aten/i.test(x.innerText||''))"


def _confirm_atencao_all(page, *, timeout_s: float = 12) -> bool:
    """Atenção (RW-0004) soft-validation: marca TODOS os checkboxes e Confirmar,
    repetindo até o modal sumir. Returns True se tratou um modal, False se nenhum
    apareceu dentro de timeout_s."""
    deadline = time.time() + timeout_s
    seen = False
    while time.time() < deadline:
        seen = page.evaluate("() => !!(" + _ATENCAO_FIND + ")")
        if seen:
            break
        page.wait_for_timeout(300)
    if not seen:
        return False
    for _ in range(6):
        page.evaluate(
            "() => { const m=" + _ATENCAO_FIND + "; if(m) m.querySelectorAll('input[type=checkbox]').forEach(c=>{ if(!c.checked) c.click(); }); }"
        )
        page.wait_for_timeout(500)
        page.evaluate(
            "() => { const m=" + _ATENCAO_FIND + "; if(!m) return; const b=[...m.querySelectorAll('button')].find(x=>/Confirmar/i.test(x.innerText)&&!x.disabled); if(b) b.click(); }"
        )
        page.wait_for_timeout(1_000)
        gone = page.evaluate("() => !(" + _ATENCAO_FIND + ")")
        if gone:
            break
    wait_ready(page)
    return True


# ---------------------------------------------------------------------------
# File resolution for Textos uploads
# ---------------------------------------------------------------------------

def _resolve_file(code, source, data, *, required=True) -> Path | None:
    """O PDF do texto <code> é o que começa com o código, na pasta indicada.
    `required=False` devolve None em vez de estourar quando o arquivo não está lá."""
    if source == "pdf":
        return Path(data["pdf_path"])
    if source == "globais":
        folder = INEX_DIR / "globais"
    elif source == "inex":
        folder = Path(data["folder"])
    else:
        raise RuntimeError(f"Fonte de arquivo desconhecida: {source!r}")

    fpath = find_by_code(folder, code)
    if not fpath:
        if not required:
            return None
        raise RuntimeError(f"Texto {code}: nenhum '{code} *.pdf' em {folder}")
    return fpath


def resolve_textos(data) -> list[tuple[str, str, Path]]:
    """(código, nome, arquivo) de cada texto a subir — a lista que os dois caminhos
    (HTTP e Playwright) percorrem. Texto de TEXTOS_OPCIONAIS sem PDF na pasta sai da
    lista com um aviso; os obrigatórios continuam estourando em _resolve_file."""
    out: list[tuple[str, str, Path]] = []
    for code, nome_spec, source in TEXTOS:
        nome = nome_spec(data) if callable(nome_spec) else nome_spec
        opcional = code in TEXTOS_OPCIONAIS
        fpath = _resolve_file(code, source, data, required=not opcional)
        if fpath is None:
            console.print(
                f"  [yellow]  ⚠ texto {code} ({nome}): nenhum '{code} *.pdf' em "
                f"{data['folder']} — seguindo sem ele[/yellow]"
            )
            continue
        out.append((code, nome, fpath))
    return out


# ---------------------------------------------------------------------------
# Navigation
# ---------------------------------------------------------------------------

def open_processos_table(page):
    page.goto(COMPRAS_BASE, wait_until="commit", timeout=60_000)
    wait_ready(page)
    page.wait_for_timeout(2_500)
    page.get_by_text("Processo de Compra", exact=True).first.click()
    deadline = time.time() + 20
    while time.time() < deadline and "licitatorioTable" not in page.url:
        page.wait_for_timeout(300)
    wait_ready(page)
    page.wait_for_selector("li.action-item-main", timeout=20_000)
    page.wait_for_timeout(1_000)


def find_existing_processo(page, numero_field):
    """Procura na tabela de Processos um Processo com Número == numero_field.
    Se achar, abre o registro e retorna o id; senão retorna None. Usado no modo
    --resume para não recriar (e bater em [RW-0003]) e completar o que falta."""
    open_processos_table(page)
    s = page.locator("input[placeholder='Buscar em todos']").first
    s.click()
    s.fill(numero_field)
    page.wait_for_timeout(400)
    opened = False
    for _ in range(5):  # busca às vezes não dispara → mais retries (Enter), 3s cada
        s.press("Enter")
        sub = time.time() + 3
        while time.time() < sub:
            r = page.evaluate(
                """(num) => {
                    const tr=[...document.querySelectorAll('table tbody tr')].find(t=>(t.innerText||'').includes(num));
                    if(!tr) return 'NONE';
                    const btn=tr.querySelector('.btn.epublica-button');
                    if(btn){ btn.click(); return 'CLICK'; }
                    return 'NOBTN';
                }""",
                numero_field,
            )
            if r == "CLICK":
                opened = True
                break
            page.wait_for_timeout(300)
        if opened:
            break
        s.click()
        s.fill(numero_field)  # re-foca e re-preenche (o filtro às vezes some)
        page.wait_for_timeout(300)
    if not opened:
        return None
    deadline = time.time() + 12
    while time.time() < deadline:
        rid = _current_record_id(page)
        if rid:
            return rid
        page.wait_for_timeout(400)
    return None


def open_new_inexigibilidade(page):
    for _ in range(3):
        dismiss_blocking_dialogs(page)
        page.evaluate(
            "() => { const b=document.querySelector('li.action-item-main[uib-tooltip=\"Novo\"]'); if(b) b.click(); }"
        )
        page.wait_for_timeout(1_500)
        clicked = page.evaluate(
            "() => { const li=[...document.querySelectorAll('li.action-item')].find(e=>(e.innerText||'').trim()==='Inexigibilidade'); if(!li) return false; li.click(); return true; }"
        )
        if clicked:
            deadline = time.time() + 20
            while time.time() < deadline and "inexigibilidadeCustom" not in page.url:
                page.wait_for_timeout(300)
            if "inexigibilidadeCustom" in page.url:
                wait_ready(page)
                page.wait_for_timeout(2_500)
                return
        page.wait_for_timeout(1_000)
    raise RuntimeError(f"Wizard Inexigibilidade não abriu (url={page.url})")


def open_inex_info(page, rid):
    page.evaluate("() => { window.onbeforeunload = null; }")
    url = f'{PROC_BASE}/inexigibilidadeCustom?params=%7B%22id%22:{rid},%22mode%22:%22INFO%22%7D'
    page.goto(url, wait_until="commit", timeout=60_000)
    wait_ready(page)
    page.wait_for_timeout(2_500)


def _click_menu_item(page, label, *, timeout=15):
    """Click a Dados Complementares / Movimentos action-item, polling até ele
    renderizar e ficar habilitado (o menu lateral carrega async)."""
    deadline = time.time() + timeout
    state = "NO_LI"
    while time.time() < deadline:
        state = page.evaluate(
            "(label) => { const li=[...document.querySelectorAll('li.action-item')].find(e=>(e.innerText||'').trim()===label); if(!li) return 'NO_LI'; if(li.className.includes('disabled')) return 'DISABLED'; li.click(); return 'CLICKED'; }",
            label,
        )
        if state == "CLICKED":
            return "CLICKED"
        page.wait_for_timeout(400)
    return state


def _wait_url(page, needle, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if needle in page.url:
            return True
        page.wait_for_timeout(300)
    return False


# ---------------------------------------------------------------------------
# Wizard steps
# ---------------------------------------------------------------------------

def _objeto_text(data):
    return (data.get("objeto") or "").rstrip().rstrip(":").rstrip()


def _justificativa_text(data):
    j = data.get("justificativa") or ""
    return (j[:996] + "...") if len(j) > 1000 else j


def fill_edital(page, data, emissao):
    numero = f"{TEST_PREFIX}INEX-{data['numero_inex']}"
    if emissao:
        _set_date(page, "datepicker_licitacao.emissao", emissao)
    _set_input_ngmodel(page, "model.licitacao.numero", numero)
    _open_lupa(page, "select_licitacao.finalidade")
    _tablemodal_pick_code(page, FINALIDADE_CODE)
    _set_enum_by_text(page, "Forma de julgamento", FORMA_JULGAMENTO)
    _open_lupa(page, "select_embasamentoLegal")
    _tablemodal_pick_code(page, EMBASAMENTO_CODE)
    _set_enum_by_text(page, "Instrumento convocatório", INSTRUMENTO)
    _open_lupa(page, "select_licitacao.advogado")
    _tablemodal_search_pick(page, RESPONSAVEL_JURIDICO, RESPONSAVEL_JURIDICO)
    _set_enum_by_text(page, "Controla quantidade", CONTROLA_QTD)
    _set_enum_by_text(page, "Indicação no PCA", INDICACAO_PCA)
    _open_lupa(page, "select_tribunalSc.tiposPesquisa")
    _tablemodal_check_code(page, TIPOS_PESQUISA_CODE)
    _set_textarea(page, "Objeto", _objeto_text(data))
    _set_textarea(page, "Justificativa", _justificativa_text(data))


def fill_execucao(page, emissao):
    if emissao:
        _set_date(page, "datepicker_licitacao.execucaoInicio", emissao)
    _set_enum_by_text(page, "Tipo de entrega", TIPO_ENTREGA)
    _set_textarea(page, "Prazo de entrega", PRAZO_ENTREGA)
    _set_textarea(page, "Local de entrega", LOCAL_ENTREGA)
    _set_enum_by_text(page, "Forma de pagamento", FORMA_PAGAMENTO)
    _set_textarea(page, "Condições de pagamento", CONDICOES_PAGAMENTO)


def gerar_itens(page, solic_numero, documento, n_itens):
    dismiss_blocking_dialogs(page)
    page.evaluate(
        "() => { const b=[...document.querySelectorAll('button')].find(x=>/Gerar Itens/i.test(x.innerText)&&!x.closest('.modal')&&x.getBoundingClientRect().width>0); if(b) b.click(); }"
    )
    page.wait_for_timeout(2_000)
    if not page.evaluate("() => !!document.querySelector('.modal.in')"):
        raise RuntimeError("Modal 'Gerar Itens' não abriu")
    # Regra = um item por item de solicitação
    page.evaluate(
        "() => {" + _HELPERS + """
        const m=document.querySelector('.modal.in');
        const lr=findLabel('Regra para gerar o item do edital'); const rs=lr&&nearest(lr,'select');
        if(rs){ const opt=[...rs.options].find(o=>/cada item de solicita/i.test(o.text)); if(opt){ rs.value=opt.value; rs.dispatchEvent(new Event('change',{bubbles:true})); } }
        }"""
    )
    # Solicitações lupa
    page.evaluate(
        "() => { const m=document.querySelector('.modal.in'); const b=[...m.querySelectorAll('button[aria-label=\"Help\"]')].find(x=>x.closest('[id^=\"select_\"]')?.id==='select_solicitacoes'); if(b){ b.scrollIntoView({block:'center'}); b.click(); } }"
    )
    if not wait_modal(page, "tableModal"):
        raise RuntimeError("Lupa Solicitações não abriu")
    page.wait_for_timeout(800)
    needle = solic_numero or documento
    s = page.locator("#tableModal.in input[ng-model='$ctrl.search.searchProperties.simple.value']").first
    s.click()
    s.fill(str(needle))
    checked = False
    deadline = time.time() + 14
    while time.time() < deadline and not checked:
        s.press("Enter")
        sub = time.time() + 3
        while time.time() < sub:
            checked = page.evaluate(
                """(needle) => {
                    const m=document.querySelector('#tableModal.in'); if(!m) return false;
                    const tr=[...m.querySelectorAll('table tbody tr')]
                        .filter(r=>r.querySelectorAll('td').length)
                        .find(r=>(r.innerText||'').includes(needle));
                    if(!tr) return false;
                    const cb=tr.querySelector('input[type=checkbox]'); if(!cb) return false;
                    if(!cb.checked) cb.click();
                    return cb.checked;
                }""",
                needle,
            )
            if checked:
                break
            page.wait_for_timeout(300)
        if not checked:
            s.click()
    if not checked:
        raise RuntimeError(f"Solicitação {needle} não selecionada no lookup")
    _tablemodal_confirm(page)
    # Gerar (no modal)
    page.evaluate(
        "() => { const m=document.querySelector('.modal.in'); const b=[...m.querySelectorAll('button')].find(x=>/Gerar/i.test(x.innerText)&&!/Cancelar/i.test(x.innerText)&&x.getBoundingClientRect().width>0); if(b) b.click(); }"
    )
    page.wait_for_timeout(2_500)
    wait_ready(page)
    # verifica itens gerados
    deadline = time.time() + 12
    while time.time() < deadline:
        n = page.evaluate(
            "() => [...document.querySelectorAll('table tbody tr')].filter(tr=>{ const t=(tr.innerText||''); return t.trim() && !/Sem dados/i.test(t) && /101959|SERVI/i.test(t); }).length"
        )
        if n and n >= n_itens:
            return
        page.wait_for_timeout(500)
    raise RuntimeError("Itens não foram gerados a partir da solicitação")


def gerar_processo(page):
    dismiss_blocking_dialogs(page)
    page.evaluate(
        "() => { const b=[...document.querySelectorAll('button')].find(x=>/Gerar/i.test(x.innerText)&&!/Itens/i.test(x.innerText)&&!x.closest('.modal')&&x.getBoundingClientRect().width>0&&!x.disabled); if(b) b.click(); }"
    )
    page.wait_for_timeout(2_000)
    _confirm_atencao_all(page, timeout_s=3)
    wait_ready(page)
    deadline = time.time() + 15
    while time.time() < deadline:
        if "INFO" in page.url and "inexigibilidadeCustom" in page.url:
            return _current_record_id(page)
        page.wait_for_timeout(500)
    diag = page.evaluate(
        """() => { const parts=['URL: '+location.href]; const seen=new Set();
            ['.alert:not(.ng-hide)','.swal2-container','.modal.in','.help-block:not(.ng-hide)']
              .forEach(sel=>document.querySelectorAll(sel).forEach(el=>{ const t=(el.innerText||'').trim(); if(t&&!seen.has(t)){seen.add(t); parts.push('['+sel+'] '+t.slice(0,250));} }));
            return parts.join('\\n---\\n'); }"""
    )
    raise RuntimeError(f"Gerar (processo) não confirmou.\n{diag}")


# ---------------------------------------------------------------------------
# Dados Complementares
# ---------------------------------------------------------------------------

def _relacionar_um_documento(page, code):
    """Relaciona UM documento exigido: abre o modal Relacionar, busca o código,
    marca o checkbox e Confirma.

    O modal de Relacionar RESETA as seleções a cada nova busca (o filtro re-dispara
    o XHR e reconstrói as linhas, perdendo `row.selecionado`). Por isso não dá para
    marcar vários códigos numa tacada só — cada código vai num ciclo próprio
    (buscar→marcar→Confirmar), reabrindo o modal a cada documento.
    """
    code = str(code)
    page.evaluate(
        "() => { const b=document.querySelector('li.action-item-main[uib-tooltip=\"Relacionar\"]'); if(b) b.click(); }"
    )
    if not wait_modal(page, "tableModal"):
        raise RuntimeError("Relacionar (documentos) não abriu")
    page.wait_for_timeout(1_500)
    s = page.locator("#tableModal.in input[ng-model='$ctrl.search.searchProperties.simple.value']").first
    found = False
    for _ in range(4):
        s.click()
        s.fill(code)
        s.press("Enter")
        deadline = time.time() + 3
        while time.time() < deadline:
            res = page.evaluate(
                """(code) => {
                    const m=document.querySelector('#tableModal.in'); if(!m) return 'NO_MODAL';
                    const tr=[...m.querySelectorAll('table tbody tr')].find(tr=>[...tr.querySelectorAll('td')].some(td=>td.innerText.trim()===code));
                    if(!tr) return 'NO_ROW';
                    const cb=tr.querySelector('input[type=checkbox]'); if(!cb) return 'NO_CB';
                    if(!cb.checked) cb.click();
                    return cb.checked ? 'OK' : 'FAIL';
                }""",
                code,
            )
            if res == "OK":
                found = True
                break
            page.wait_for_timeout(300)
        if found:
            break
    if not found:
        raise RuntimeError(f"Documento {code} não encontrado/marcado no Relacionar")
    _tablemodal_confirm(page)
    wait_ready(page)
    page.wait_for_timeout(800)


def documentos_exigidos(page, rid):
    open_inex_info(page, rid)
    if _click_menu_item(page, "Documentos exigidos") != "CLICKED":
        raise RuntimeError("Documentos exigidos: menu indisponível")
    _wait_url(page, "documentoExigidoTable")
    wait_ready(page)
    page.wait_for_timeout(1_500)
    for code in DOCUMENTOS_EXIGIDOS:
        _relacionar_um_documento(page, code)
    n = page.evaluate(
        "() => [...document.querySelectorAll('table tbody tr')].filter(tr=>/^\\d{4,}/.test(((tr.querySelector('td')?.innerText)||'').trim())).length"
    )
    if not n or n < len(DOCUMENTOS_EXIGIDOS):
        raise RuntimeError(f"Documentos: esperado {len(DOCUMENTOS_EXIGIDOS)}, achou {n}")


def participantes(page, rid, documento):
    open_inex_info(page, rid)
    if _click_menu_item(page, "Participantes credenciados") != "CLICKED":
        raise RuntimeError("Participantes credenciados: menu indisponível")
    _wait_url(page, "credenciamento-participante")
    wait_ready(page)
    page.wait_for_timeout(1_500)
    page.evaluate(
        "() => { const b=document.querySelector('li.action-item-main[uib-tooltip=\"Editar\"]'); if(b) b.click(); }"
    )
    _wait_url(page, "mode%22:%22EDIT")
    page.wait_for_timeout(1_500)
    page.evaluate(
        "() => { const b=[...document.querySelectorAll('button[action-type=\"DRAFT_NEW_ROW\"]')].find(x=>x.getBoundingClientRect().width>0&&!x.closest('.modal')); if(b) b.click(); }"
    )
    page.wait_for_timeout(1_500)
    page.evaluate(
        "(doc) => {" + _HELPERS + """
        const s=[...document.querySelectorAll('input[ng-model=\"$select.search\"]')].find(x=>x.getBoundingClientRect().width>0 && !x.closest('.modal'));
        if(s) setNative(s, doc);
        }""",
        documento,
    )
    page.wait_for_timeout(2_000)
    if not page.evaluate("() => document.querySelectorAll('.ui-select-choices-row').length"):
        raise RuntimeError(f"Credor {documento} não encontrado")
    page.locator(".ui-select-choices-row").first.click()
    page.wait_for_timeout(600)
    page.evaluate(
        "() => { const b=[...document.querySelectorAll('button')].find(x=>/Salvar/i.test(x.innerText)&&!x.closest('.modal')&&x.getBoundingClientRect().width>0&&!x.disabled); if(b) b.click(); }"
    )
    if not _wait_url(page, "mode%22:%22INFO"):
        raise RuntimeError("Participante: Salvar não confirmou (sem INFO)")


def _add_texto(page, texto_parent, code, nome, fpath: Path):
    page.evaluate("() => { window.onbeforeunload = null; }")
    url = f'{PROC_BASE}/inexigibilidade/textosView?params=%7B%22parent%22:{texto_parent},%22mode%22:%22EDIT%22%7D'
    page.goto(url, wait_until="commit", timeout=60_000)
    wait_ready(page)
    page.wait_for_timeout(2_500)
    page.evaluate(
        "(arg) => { const {nome,code}=arg;" + _HELPERS + """
        const ni=document.querySelector('input[ng-model="model.texto.anexo.nome"]'); if(ni) setNative(ni, nome);
        const lt=findLabel('Tipo'); const tui=lt&&nearest(lt,'.ui-select-container');
        if(tui){ const tog=tui.querySelector('.ui-select-toggle, .ui-select-match'); if(tog) tog.click();
                 const s=tui.querySelector('input[ng-model="$select.search"]'); if(s) setNative(s, code); }
        }""",
        {"nome": nome, "code": code},
    )
    page.wait_for_timeout(1_500)
    if not page.evaluate("() => document.querySelectorAll('.ui-select-choices-row').length"):
        raise RuntimeError(f"Tipo de texto {code} sem opção no ui-select")
    page.locator(".ui-select-choices-row").first.click()
    page.wait_for_timeout(600)
    with page.expect_file_chooser(timeout=10_000) as fc_info:
        page.locator(".fileinput .btn-file").first.click()
    fc_info.value.set_files(str(fpath.resolve()))
    page.wait_for_timeout(1_500)
    ok = page.evaluate(
        "() => { const w=document.querySelector('.epublica-fileinput, .fileinput'); return !!w && w.classList.contains('fileinput-exists') && ((w.querySelector('.fileinput-filename')?.innerText)||'').trim().length>0; }"
    )
    if not ok:
        raise RuntimeError(f"Upload {fpath.name} não anexou (Texto {code})")
    page.evaluate(
        "() => { const b=[...document.querySelectorAll('button')].find(x=>/Salvar/i.test(x.innerText)&&!x.closest('.modal')&&x.getBoundingClientRect().width>0&&!x.disabled); if(b) b.click(); }"
    )
    if not _wait_url(page, "mode%22:%22QUERY"):
        raise RuntimeError(f"Texto {code} não salvou (sem QUERY)")
    page.wait_for_timeout(400)


def textos(page, rid, data):
    open_inex_info(page, rid)
    if _click_menu_item(page, "Textos") != "CLICKED":
        raise RuntimeError("Textos: menu indisponível")
    _wait_url(page, "textosTable")
    wait_ready(page)
    page.wait_for_timeout(2_000)
    texto_parent = page.evaluate(
        """() => { const m=location.href.match(/parent%22:(\\d+)/)||location.href.match(/parent":(\\d+)/); return m?m[1]:null; }"""
    )
    if not texto_parent:
        raise RuntimeError("Textos: não consegui obter o parent da textosTable")
    for code, nome, fpath in resolve_textos(data):
        console.print(f"       [dim]· texto {code} → {fpath.name}[/dim]")
        _add_texto(page, texto_parent, code, nome, fpath)


def configuracoes(page, rid):
    open_inex_info(page, rid)
    if _click_menu_item(page, "Configurações") != "CLICKED":
        raise RuntimeError("Configurações: menu indisponível")
    _wait_url(page, "configuracaoTable")
    wait_ready(page)
    # A árvore de parâmetros (39 linhas) carrega via XHR DEPOIS da navegação; sob
    # carga (logo após os 11 uploads de Textos) demora >2s. O check único após um
    # wait fixo dava NO_ROW → falha "linha 04.01 não encontrada". Agora faz POLL
    # até a linha 04.01 + o ícone de editar renderizarem.
    marker_js = """() => {
        const tr=[...document.querySelectorAll('tr')].find(r=>/04\\.01\\s+Categoria do processo/i.test(r.innerText||''));
        if(!tr) return false;
        const ei=tr.querySelector('i.custom-core-icon-edit'); if(!ei) return false;
        const a=ei.closest('a,button'); if(!a) return false; a.setAttribute('data-pick-edit','1'); return true;
    }"""
    deadline = time.time() + 20
    marked = False
    while time.time() < deadline:
        marked = page.evaluate(marker_js)
        if marked:
            break
        page.wait_for_timeout(400)
    if not marked:
        raise RuntimeError("Configurações: linha 04.01 não encontrada")
    page.locator('[data-pick-edit="1"]').click()
    page.wait_for_timeout(1_500)
    page.evaluate(
        "() => { const m=document.querySelector('.modal.in'); const b=m&&(m.querySelector('button[aria-label=\"Help\"]')||m.querySelector('.epublica-select-button')); if(b){ b.scrollIntoView({block:'center'}); b.click(); } }"
    )
    if not wait_modal(page, "tableModal"):
        raise RuntimeError("Configurações: lupa 'Tipo registro' não abriu")
    page.wait_for_timeout(1_000)
    _tablemodal_pick_code(page, CONFIG_CATEGORIA_CODE)
    page.evaluate(
        "() => { const m=document.querySelector('.modal.in'); if(!m) return; const b=[...m.querySelectorAll('button')].find(x=>/Confirmar/i.test(x.innerText)&&x.getBoundingClientRect().width>0); if(b) b.click(); }"
    )
    page.wait_for_timeout(1_500)
    page.evaluate(
        "() => { const b=[...document.querySelectorAll('button')].find(x=>/Salvar/i.test(x.innerText)&&!x.closest('.modal')&&x.getBoundingClientRect().width>0&&!x.disabled); if(b) b.click(); }"
    )
    page.wait_for_timeout(2_000)


# ---------------------------------------------------------------------------
# Movimentos
# ---------------------------------------------------------------------------

def _is_liberada(page):
    return page.evaluate(
        "() => { const els=[...document.querySelectorAll('.label,.badge,span')]; const lib=els.some(e=>(e.innerText||'').trim().toUpperCase()==='LIBERADA'); const nao=els.some(e=>/N[\\u00c3A]O\\s+LIBERADA/i.test((e.innerText||'').trim())); return lib && !nao; }"
    )


def _liberado_ok(page, *, timeout=12):
    """True se o processo já está liberado OU além (LIBERADA, PUBLICADA,
    HOMOLOGADA…). Sinal canônico: a ação 'Liberar' renderiza DESABILITADA quando
    não é mais possível liberar. Faz poll até o menu lateral renderizar."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = page.evaluate(
            "() => { const li=[...document.querySelectorAll('li.action-item')].find(e=>(e.innerText||'').trim()==='Liberar'); return li ? li.className.includes('disabled') : null; }"
        )
        if st is True:
            return True   # Liberar desabilitado → já liberado/publicado/etc
        if st is False:
            return False  # Liberar habilitado → ainda NÃO liberado
        page.wait_for_timeout(400)
    return False


def liberar_processo(page, rid):
    """Idempotente e robusto: reabre o registro (carga fresca) e decide pelo
    estado da ação 'Liberar' (desabilitada = já liberado/publicado → pula).
    Senão clica, trata o Atenção e re-verifica relendo do servidor."""
    for _ in range(4):
        open_inex_info(page, rid)
        if _liberado_ok(page, timeout=12):
            return
        if _click_menu_item(page, "Liberar", timeout=8) != "CLICKED":
            page.wait_for_timeout(1_500)
            continue
        page.wait_for_timeout(1_500)
        _confirm_atencao_all(page, timeout_s=12)
        deadline = time.time() + 18
        while time.time() < deadline:
            if _is_liberada(page) or _liberado_ok(page, timeout=1):
                return
            page.wait_for_timeout(800)
    open_inex_info(page, rid)  # checagem final relendo do servidor
    if _liberado_ok(page, timeout=10) or _is_liberada(page):
        return
    raise RuntimeError("Liberar (processo): status não mudou para LIBERADA")


def publicar(page, rid, emissao):
    open_inex_info(page, rid)
    if _click_menu_item(page, "Publicar") != "CLICKED":
        raise RuntimeError("Publicar: menu indisponível (processo liberado?)")
    if not _wait_url(page, "publicacaoLicitacaoTable"):
        raise RuntimeError("Publicar: tabela de publicações não abriu")
    wait_ready(page)
    page.wait_for_timeout(2_000)
    # idempotente: só pula se há uma publicação REAL (linha com TEXTO). A tabela
    # vazia tem uma <tr> placeholder com <td>s vazios (innerText "") — o "Sem
    # dados para exibir" fica num overlay FORA da linha; sem o teste de texto
    # não-vazio essa linha era contada como "já publicado" e o publicar pulava.
    already = page.evaluate(
        "() => [...document.querySelectorAll('table tbody tr')].some(tr=>tr.querySelectorAll('td').length && (tr.innerText||'').trim() && !/Sem dados/i.test(tr.innerText||''))"
    )
    if already:
        return
    page.evaluate(
        "() => { const b=document.querySelector('li.action-item-main[uib-tooltip=\"Novo\"]'); if(b) b.click(); }"
    )
    if not _wait_url(page, "publicacaoLicitacaoView"):
        raise RuntimeError("Publicar: form Novo não abriu")
    wait_ready(page)
    page.wait_for_timeout(2_000)
    if emissao:
        _set_date(page, "datepicker_data", emissao)
    _open_lupa(page, "select_texto")
    _tablemodal_pick_contains(page, "02.06.05")
    _open_lupa(page, "select_tipoVeiculoComunicacao")
    _tablemodal_pick_code(page, PUB_TIPO_VEICULO_CODE)
    _open_lupa(page, "select_veiculo")
    _tablemodal_pick_code(page, PUB_VEICULO_CODE)
    _set_input_by_label(page, "URL", URL_PUBLICACAO)
    page.evaluate(
        "() => { const b=[...document.querySelectorAll('button')].find(x=>/Salvar/i.test(x.innerText)&&!x.closest('.modal')&&x.getBoundingClientRect().width>0&&!x.disabled); if(b) b.click(); }"
    )
    if not _wait_url(page, "mode%22:%22QUERY"):
        raise RuntimeError("Publicar: Salvar não confirmou (sem QUERY)")


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def _apply_proc_config(cfg, test_prefix):
    global RESPONSAVEL_JURIDICO, TIPO_ENTREGA, FORMA_PAGAMENTO, URL_PUBLICACAO, TEST_PREFIX
    RESPONSAVEL_JURIDICO = cfg.get("responsavel_juridico", RESPONSAVEL_JURIDICO)
    TIPO_ENTREGA = cfg.get("tipo_entrega", TIPO_ENTREGA)
    FORMA_PAGAMENTO = cfg.get("forma_pagamento", FORMA_PAGAMENTO)
    URL_PUBLICACAO = cfg.get("url_publicacao", URL_PUBLICACAO)
    TEST_PREFIX = test_prefix or ""


def complete_processo(page, rid, data, emissao, cfg, test_prefix=""):
    """--resume: dado um processo JÁ EXISTENTE (rid), completa só a 'cauda':
    Liberar (idempotente) + Publicar (idempotente). Assume que as sub-etapas
    (itens/documentos/participantes/textos/config) foram feitas na criação — é o
    caso das falhas observadas (liberar/publicar). Returns rid."""
    _apply_proc_config(cfg, test_prefix)
    console.print("  [dim]→ Liberar (processo, resume)…[/dim]")
    liberar_processo(page, rid)
    console.print("  [dim]→ Publicar (resume, idempotente)…[/dim]")
    publicar(page, rid, emissao)
    return rid


def process_compra(page, data, cfg, emissao, test_prefix, solic_numero):
    """Cria o Processo de Compra (Inexigibilidade) a partir da solicitação
    liberada `solic_numero`. Returns the record id."""
    _apply_proc_config(cfg, test_prefix)

    console.print("  [dim]→ Processos de compra → Novo → Inexigibilidade…[/dim]")
    open_processos_table(page)
    open_new_inexigibilidade(page)

    console.print(f"  [dim]→ Edital — Número {TEST_PREFIX}INEX-{data['numero_inex']}…[/dim]")
    fill_edital(page, data, emissao)

    console.print("  [dim]→ Próximo → Execução/Entrega…[/dim]")
    click_proximo(page)
    fill_execucao(page, emissao)

    console.print(f"  [dim]→ Próximo → Itens (gerar da solicitação {solic_numero})…[/dim]")
    click_proximo(page)
    gerar_itens(page, solic_numero, data["documento"], len(data["itens"]))

    console.print("  [dim]→ Próximo → Despesas…[/dim]")
    click_proximo(page)
    add_despesa(page, data["valor_total"])

    console.print("  [dim]→ Gerar (processo)…[/dim]")
    rid = gerar_processo(page)

    console.print(f"  [dim]→ Documentos exigidos ({len(DOCUMENTOS_EXIGIDOS)})…[/dim]")
    documentos_exigidos(page, rid)

    console.print("  [dim]→ Participantes credenciados (CNPJ)…[/dim]")
    participantes(page, rid, data["documento"])

    console.print(f"  [dim]→ Textos (até {len(TEXTOS)} uploads)…[/dim]")
    textos(page, rid, data)

    console.print("  [dim]→ Configurações (04.01 = 8 Serviços)…[/dim]")
    configuracoes(page, rid)

    console.print("  [dim]→ Liberar (processo)…[/dim]")
    liberar_processo(page, rid)

    console.print("  [dim]→ Publicar…[/dim]")
    publicar(page, rid, emissao)

    return rid
