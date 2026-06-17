"""Passo 4 — Homologação: sobre a Inex gerada, PUBLICA o processo e executa 4
movimentos em sequência:

  0. Publicar (idempotente — movido do Passo 3; precisa vir antes dos envelopes,
     senão a Proposta de preço dispara o Atenção "textos não publicados")
  1. Abrir envelope → Documento        (Credor, Relacionar docs, Habilitado=Sim)
  2. Abrir envelope → Proposta de preço (Credor, Relacionar itens, valor unitário
                                         do PDF por item, Atualizar valor global)
  3. Julgar → Assistente de julgamento  (Data + Gerar)
  4. Adjudicar → Assistente adjudicação (Homologar=Sim, 2 datas, Relacionar itens)

Seletores mapeados ao vivo na Inex TEST03-INEX-018/2026 (rid 10590).

GOTCHA dos datepickers dos assistentes (Julgar/Adjudicar): o input
`$ctrl.inputValue` só commita o ng-model após Tab/blur — sem isso o Gerar/Salvar
falha com [CMP-0003] "Campos obrigatórios: Data". Por isso `_set_date_nth` sempre
dá Tab.
"""
from create_convenio import dismiss_blocking_dialogs
from create_inex import brl_input, complemento, wait_modal, wait_modal_gone
from src.create_processo import (
    _click_menu_item,
    _confirm_atencao_all,
    _open_lupa,
    _tablemodal_confirm,
    _wait_url,
    open_inex_info,
    publicar,
    wait_ready,
)

from src.lookup import find_processo_rid
from src.session import console


def _norm(s: str) -> str:
    return " ".join((s or "").split())


# ---------------------------------------------------------------------------
# Blocos reutilizáveis
# ---------------------------------------------------------------------------

def _set_date_nth(page, nth: int, value: str | None) -> None:
    """Datepicker $ctrl.inputValue (nth visível): limpa, digita e dá Tab. O Tab é
    obrigatório — sem o blur o ng-model não registra ([CMP-0003])."""
    if not value:
        return
    loc = page.locator("input[ng-model='$ctrl.inputValue']:visible").nth(nth)
    loc.click(click_count=3)
    loc.press("Backspace")
    loc.press_sequentially(value, delay=30)
    loc.press("Tab")
    page.wait_for_timeout(400)


def _click_button(page, rx: str) -> bool:
    return page.evaluate(
        """(rx) => { const re=new RegExp(rx,'i');
            const b=[...document.querySelectorAll('button')]
                .find(x=>re.test((x.innerText||'').trim())&&!x.closest('.modal')&&x.getBoundingClientRect().width>0&&!x.disabled);
            if(b){ b.click(); return true; } return false; }""",
        rx,
    )


def _table_has_row(page) -> bool:
    """True se a tabela atual tem ao menos uma linha de dados (idempotência)."""
    return page.evaluate(
        """() => [...document.querySelectorAll('table tbody tr')]
            .some(tr => tr.querySelectorAll('td').length && (tr.innerText||'').trim() && !/Sem dados/i.test(tr.innerText||''));"""
    )


def _pick_credor(page, documento: str) -> None:
    """Lupa Credor/Fornecedor (valor único) → seleciona a linha do documento."""
    _open_lupa(page, "select_licitacaoParticipante")
    page.wait_for_timeout(500)
    ok = page.evaluate(
        """(doc) => {
            const m=document.querySelector('#tableModal.in'); if(!m) return false;
            const rows=[...m.querySelectorAll('table tbody tr')].filter(t=>t.querySelectorAll('td').length);
            const tr=rows.find(t=>(t.innerText||'').includes(doc)) || rows[0];
            if(!tr) return false;
            const td=tr.querySelector('td[ng-click*="clickLinha"]')||tr.querySelector('td'); td.click(); return true;
        }""",
        documento,
    )
    if not ok:
        raise RuntimeError("Credor/Fornecedor: nenhuma linha na lupa")
    page.wait_for_timeout(400)
    _tablemodal_confirm(page)


def _relacionar_todos(page) -> int:
    """Botão 'Relacionar' → #tableModal: paginação 300 + checkbox-mestre
    (checkAllOptions) → Confirmar. Retorna o nº de linhas marcadas."""
    if not _click_button(page, r"Relacionar"):
        raise RuntimeError("Relacionar: botão indisponível")
    if not wait_modal(page, "tableModal"):
        raise RuntimeError("Relacionar: modal não abriu")
    page.wait_for_timeout(800)
    page.evaluate(
        """() => { const m=document.querySelector('#tableModal.in');
            const sel=[...m.querySelectorAll('select')].find(s=>[...s.options].some(o=>o.text.trim()==='300'));
            if(sel){ const o=[...sel.options].find(o=>o.text.trim()==='300'); sel.value=o.value; sel.dispatchEvent(new Event('change',{bubbles:true})); } }"""
    )
    page.wait_for_timeout(800)
    n = page.evaluate(
        """() => { const m=document.querySelector('#tableModal.in');
            const mc=m.querySelector('input[ng-model="checkAllOptions"]'); if(mc&&!mc.checked) mc.click();
            return [...m.querySelectorAll('input[ng-model="row.selecionado"]')].filter(c=>c.checked).length; }"""
    )
    if not n:
        raise RuntimeError("Relacionar: nenhuma linha selecionada")
    _tablemodal_confirm(page)
    return n


def _set_select_sim(page, label: str) -> None:
    """Marca 'Sim' no <select> vizinho ao label (ex.: Habilitado, Classificado,
    Homologar)."""
    res = page.evaluate(
        """(label) => {
            const findLabel=(t)=>[...document.querySelectorAll('*')].find(el=>el.children.length===0 && (el.textContent||'').trim()===t);
            const nearest=(l,sel)=>{let n=l,d=0;while(n&&d<6){const c=n.querySelector?n.querySelector(sel):null;if(c)return c;n=n.parentElement;d++;}return null;};
            const l=findLabel(label); if(!l) return 'NO_LABEL';
            const s=nearest(l,'select'); if(!s) return 'NO_SELECT';
            const o=[...s.options].find(o=>o.text.trim()==='Sim'); if(!o) return 'NO_OPT';
            s.value=o.value; s.dispatchEvent(new Event('change',{bubbles:true}));
            return s.options[s.selectedIndex].text.trim()==='Sim'?'OK':'BAD';
        }""",
        label,
    )
    if res != "OK":
        raise RuntimeError(f"Select {label!r}=Sim: {res}")


def _salvar_envelope(page) -> None:
    """Salvar (botão), tratando o Atenção [RW-0004] se aparecer; confirma pela
    transição da URL para mode:QUERY."""
    _click_button(page, r"^Salvar$")
    page.wait_for_timeout(1_500)
    if _wait_url(page, "mode%22:%22QUERY", timeout=4):
        wait_ready(page)
        return
    _confirm_atencao_all(page, timeout_s=8)
    if not _wait_url(page, "mode%22:%22QUERY", timeout=8):
        raise RuntimeError("Salvar não confirmou (sem mode:QUERY)")
    wait_ready(page)


def _salvar_menu(page) -> None:
    """Salvar via item do menu direito (li.action-item-main 'Salvar')."""
    page.evaluate(
        """() => { const li=[...document.querySelectorAll('li.action-item-main')]
            .find(e=>((e.getAttribute('uib-tooltip')||'').trim()==='Salvar')||((e.innerText||'').trim()==='Salvar'));
            if(li && !li.className.includes('disabled')) li.click(); }"""
    )
    page.wait_for_timeout(1_500)


# ---------------------------------------------------------------------------
# 1) Abrir envelope → Documento
# ---------------------------------------------------------------------------

def _open_envelope_table(page, rid) -> None:
    open_inex_info(page, rid)
    if _click_menu_item(page, "Abrir envelope") != "CLICKED":
        raise RuntimeError("Abrir envelope: ação indisponível")
    if not _wait_url(page, "envelopeTable"):
        raise RuntimeError("Abrir envelope: tabela não abriu")
    wait_ready(page)
    page.wait_for_timeout(1_500)


def _envelope_exists(page, tipo_prefix: str) -> bool:
    return page.evaluate(
        """(p) => [...document.querySelectorAll('table tbody tr')]
            .some(tr => tr.querySelectorAll('td').length && (tr.innerText||'').trim().startsWith(p));""",
        tipo_prefix,
    )


def _open_new_envelope(page, label: str, url_needle: str) -> None:
    if _click_menu_item(page, label) != "CLICKED":
        raise RuntimeError(f"{label}: ação indisponível")
    if not _wait_url(page, url_needle):
        raise RuntimeError(f"{label}: formulário não abriu")
    wait_ready(page)
    page.wait_for_timeout(1_500)


def novo_documento(page, rid, data: dict, data_str: str | None) -> None:
    _open_envelope_table(page, rid)
    if _envelope_exists(page, "Documento"):
        console.print("  [yellow]  Documento já existe — pulando[/yellow]")
        return
    _open_new_envelope(page, "Documento", "documentoView")
    _set_date_nth(page, 0, data_str)
    _pick_credor(page, data["documento"])
    n = _relacionar_todos(page)
    _set_select_sim(page, "Habilitado")
    _salvar_envelope(page)
    console.print(f"  [green]✓ Documento salvo[/green] [dim]({n} docs apresentados)[/dim]")


# ---------------------------------------------------------------------------
# 2) Abrir envelope → Proposta de preço
# ---------------------------------------------------------------------------

def _fill_unit_values(page, itens: list[dict]) -> None:
    """Para cada linha do grid de Valores unitários: abre a edição (#formModal),
    casa pela descrição (Complemento = '<subcategoria> - <modalidade>') e seta o
    valor unitário do PDF; 'Concluir' (valor total recalcula sozinho)."""
    want = {_norm(complemento(it)): brl_input(it["valor_unit"]) for it in itens}

    n = page.evaluate(
        r"""() => { for (const t of document.querySelectorAll('table')) {
            const h=(t.querySelector('thead')?.innerText||'');
            if (/Material\/Marca/.test(h) && /Valor unit/i.test(h))
                return [...t.querySelectorAll('tbody tr')].filter(tr=>{const x=(tr.innerText||'').trim(); return x && !/Sem dados/i.test(x);}).length;
        } return 0; }"""
    )
    if not n:
        raise RuntimeError("Proposta: grid de valores vazio após Relacionar")
    for i in range(n):
        opened = page.evaluate(
            r"""(i) => { let grid=null;
                for (const t of document.querySelectorAll('table')) { const h=(t.querySelector('thead')?.innerText||'');
                    if (/Material\/Marca/.test(h) && /Valor unit/i.test(h)) grid=t; }
                if(!grid) return false;
                const rows=[...grid.querySelectorAll('tbody tr')].filter(tr=>{const x=(tr.innerText||'').trim(); return x && !/Sem dados/i.test(x);});
                const tr=rows[i]; if(!tr) return false;
                const ic=tr.querySelector('i.custom-core-icon-edit'); if(!ic) return false;
                ic.scrollIntoView({block:'center'}); ic.click(); return true; }""",
            i,
        )
        if not opened:
            raise RuntimeError(f"Proposta: não abriu a edição da linha {i}")
        if not wait_modal(page, "formModal"):
            raise RuntimeError("Proposta: formModal (item) não abriu")
        page.wait_for_timeout(500)
        comp = page.evaluate(
            r"""() => { const m=document.querySelector('#formModal.in'); const txt=(m.innerText||'');
                const mm=txt.match(/Complemento\s+([\s\S]+?)\s+(?:Marca de Material|Quantidade)/i);
                return mm ? mm[1].trim() : null; }"""
        )
        val = want.get(_norm(comp))
        if val is None:
            val = brl_input(itens[i]["valor_unit"])
            console.print(
                f"  [yellow]  linha {i}: complemento {comp!r} não casou — usando ordem[/yellow]"
            )
        vu = page.locator("#formModal.in input[id*='_monetary_valorUnitario_']").first
        vu.click()
        vu.press_sequentially(val, delay=30)
        vu.press("Tab")
        page.wait_for_timeout(500)
        page.evaluate(
            """() => { const m=document.querySelector('#formModal.in');
                const b=[...m.querySelectorAll('button')].find(x=>/^Concluir$/i.test((x.innerText||'').trim())&&!x.disabled);
                if(b) b.click(); }"""
        )
        wait_modal_gone(page, "formModal", timeout=8)
        page.wait_for_timeout(500)


def proposta_preco(page, rid, data: dict, data_str: str | None) -> None:
    _open_envelope_table(page, rid)
    if _envelope_exists(page, "Proposta de pre"):
        console.print("  [yellow]  Proposta de preço já existe — pulando[/yellow]")
        return
    _open_new_envelope(page, "Proposta de preço", "globalView")
    _set_date_nth(page, 0, data_str)
    _pick_credor(page, data["documento"])
    _relacionar_todos(page)  # sempre todos — são exatamente os itens do PDF
    _fill_unit_values(page, data["itens"])
    _click_button(page, r"Atualizar valor global")
    page.wait_for_timeout(1_000)
    _set_select_sim(page, "Classificado")
    _salvar_envelope(page)
    console.print(f"  [green]✓ Proposta de preço salva[/green] [dim]({len(data['itens'])} itens)[/dim]")


# ---------------------------------------------------------------------------
# 3) Julgar → Assistente de julgamento
# ---------------------------------------------------------------------------

def julgar(page, rid, data_str: str | None) -> None:
    open_inex_info(page, rid)
    if _click_menu_item(page, "Julgar") != "CLICKED":
        raise RuntimeError("Julgar: ação indisponível")
    if not _wait_url(page, "julgamentoTable"):
        raise RuntimeError("Julgar: tabela não abriu")
    wait_ready(page)
    page.wait_for_timeout(1_500)
    if _table_has_row(page):
        console.print("  [yellow]  Julgamento já existe — pulando[/yellow]")
        return
    if _click_menu_item(page, "Assistente de julgamento") != "CLICKED":
        raise RuntimeError("Assistente de julgamento: ação indisponível")
    if not _wait_url(page, "automaticoCustom"):
        raise RuntimeError("Assistente de julgamento: formulário não abriu")
    wait_ready(page)
    page.wait_for_timeout(1_500)
    _set_date_nth(page, 0, data_str)
    if not _click_button(page, r"^Gerar$"):
        raise RuntimeError("Julgar: botão Gerar indisponível")
    page.wait_for_timeout(1_500)
    if not _wait_url(page, "julgamentoTable", timeout=12):
        raise RuntimeError("Julgar: Gerar não confirmou (a data não commitou?)")
    wait_ready(page)
    console.print("  [green]✓ Julgamento gerado[/green]")


# ---------------------------------------------------------------------------
# 4) Adjudicar → Assistente adjudicação
# ---------------------------------------------------------------------------

def adjudicar(page, rid, data_str: str | None) -> None:
    open_inex_info(page, rid)
    if _click_menu_item(page, "Adjudicar") != "CLICKED":
        raise RuntimeError("Adjudicar: ação indisponível")
    if not _wait_url(page, "adjudicacaoTable"):
        raise RuntimeError("Adjudicar: tabela não abriu")
    wait_ready(page)
    page.wait_for_timeout(1_500)
    if _table_has_row(page):
        console.print("  [yellow]  Adjudicação já existe — pulando[/yellow]")
        return
    if _click_menu_item(page, "Assistente adjudicação") != "CLICKED":
        raise RuntimeError("Assistente adjudicação: ação indisponível")
    if not _wait_url(page, "adjudicacaoView"):
        raise RuntimeError("Assistente adjudicação: formulário não abriu")
    wait_ready(page)
    page.wait_for_timeout(1_500)
    _set_select_sim(page, "Homologar")  # habilita a 2ª data (Homologação)
    page.wait_for_timeout(500)
    _set_date_nth(page, 0, data_str)  # Data da Adjudicação
    _set_date_nth(page, 1, data_str)  # Data da Homologação
    _relacionar_todos(page)  # Itens — todos
    _salvar_menu(page)
    if not _wait_url(page, "adjudicacaoTable", timeout=12):
        _confirm_atencao_all(page, timeout_s=6)
        if not _wait_url(page, "adjudicacaoTable", timeout=10):
            raise RuntimeError("Adjudicar: Salvar não confirmou")
    wait_ready(page)
    console.print("  [green]✓ Adjudicação salva[/green]")


# ---------------------------------------------------------------------------
# Orchestração do passo
# ---------------------------------------------------------------------------

def process_one(page, data, cfg, dates) -> str:
    numero_field = f"{cfg.test_prefix}INEX-{data['numero_inex']}"
    console.print(f"  [dim]→ Localizando processo {numero_field}…[/dim]")
    rid = find_processo_rid(page, numero_field)
    if not rid:
        raise RuntimeError(f"Processo {numero_field} não encontrado para homologação")

    data_str = dates.get("data")
    data_pub = dates.get("data_publicacao") or data_str
    dismiss_blocking_dialogs(page)

    console.print("  [dim]→ Publicar…[/dim]")
    publicar(page, rid, data_pub)

    console.print("  [dim]→ Abrir envelope → Documento…[/dim]")
    novo_documento(page, rid, data, data_str)

    console.print("  [dim]→ Abrir envelope → Proposta de preço…[/dim]")
    proposta_preco(page, rid, data, data_str)

    console.print("  [dim]→ Julgar → Assistente de julgamento…[/dim]")
    julgar(page, rid, data_str)

    console.print("  [dim]→ Adjudicar → Assistente adjudicação…[/dim]")
    adjudicar(page, rid, data_str)

    console.print("  [green]✓ Homologação concluída[/green]")
    return rid
