"""Passo 5 — Contratação: Movimentos → Contratar → "Novo" → wizard de 5 etapas
(Contrato · Execução/Entrega · Itens · Despesa · Programação Financeira) → Gerar.

Seletores mapeados ao vivo na Inex homologada TEST02-INEX-018/2026 (rid 10593),
onde foi gerado o contrato TEST02-054/2026-FCI (id 8902).

Notas:
- Número = `{test_prefix}{numero_do_PDF}{contrato_sufixo}` (ex.: TEST02-054/2026-FCI).
  O test_prefix evita [RW-0003] "já existe" entre runs de teste.
- Credor/Fornecedor (lupa select_fornecedor) é OBRIGATÓRIO — destrava o Relacionar
  dos Documentos de Habilitação.
- Datas usam datepickers por id semântico e precisam de Tab p/ commitar o ng-model.
- Responsáveis vêm do info.toml (cfg.responsaveis); "Responsável jurídico" usa a
  lupa do advogado, "Gestor"/"Fiscal" usam a lupa de Pessoa. Início = início vigência.
- A parte de TEXTOS (após o contrato) é feita depois — fora deste passo por ora.
"""
import time

from create_convenio import dismiss_blocking_dialogs
from create_inex import add_despesa, click_proximo, wait_modal
from src.create_processo import (
    COMPRAS_BASE,
    _click_menu_item,
    _confirm_atencao_all,
    _open_lupa,
    _set_enum_by_text,
    _tablemodal_confirm,
    _tablemodal_pick_code,
    _tablemodal_pick_contains,
    _tablemodal_search_pick,
    _wait_url,
    open_inex_info,
    wait_ready,
)

from src.extract_inex import find_contrato_pdf, process_contrato
from src.lookup import find_processo_rid
from src.session import console

# inex.py pergunta `num_parcelas` (IntPrompt, default 1) antes de rodar este passo.
ASK_PARCELAS = True

# Tipo de responsável → wrapper id da lupa correspondente.
_LUPA_POR_TIPO = {"Responsável jurídico": "select_advogado"}  # demais → select_pessoa


def _data_mais_recente(*vals: str | None) -> str | None:
    """Retorna a data dd/mm/yyyy mais recente entre os valores dados (ignora None
    e formatos inválidos). Usado p/ a publicação do contrato, que não pode ser
    anterior à assinatura ([CMP-0008])."""
    from datetime import datetime

    parsed = []
    for v in vals:
        if not v:
            continue
        try:
            parsed.append((datetime.strptime(v, "%d/%m/%Y"), v))
        except ValueError:
            pass
    return max(parsed)[1] if parsed else None


# ---------------------------------------------------------------------------
# Blocos reutilizáveis
# ---------------------------------------------------------------------------

def _set_date_id(page, id_substr: str, value: str | None) -> None:
    """Datepicker por id semântico (ex.: 'datepicker_emissao'): limpa, digita e
    dá Tab (obrigatório p/ commitar o ng-model; senão [CMP-0003])."""
    if not value:
        return
    loc = page.locator(f'[id*="{id_substr}"] input').first
    loc.click(click_count=3)
    loc.press("Backspace")
    loc.press_sequentially(value, delay=30)
    loc.press("Tab")
    page.wait_for_timeout(300)


def _set_native(page, selector: str, value: str) -> None:
    page.evaluate(
        """(arg) => { const {sel,val}=arg; const el=document.querySelector(sel); if(!el) return;
            el.focus(); const s=Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set;
            s.call(el,val); el.dispatchEvent(new Event('input',{bubbles:true})); el.dispatchEvent(new Event('change',{bubbles:true})); }""",
        {"sel": selector, "val": value},
    )


def _pick_credor(page, documento: str) -> None:
    """Lupa Credor/Fornecedor (select_fornecedor) → seleciona a linha do documento."""
    _open_lupa(page, "select_fornecedor")
    page.wait_for_timeout(500)
    ok = page.evaluate(
        """(doc) => {
            const m=document.querySelector('#tableModal.in'); if(!m) return false;
            const rows=[...m.querySelectorAll('table tbody tr')].filter(t=>t.querySelectorAll('td').length && (t.innerText||'').trim());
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


def _relacionar_todos(page, header_text: str) -> int:
    """Clica o 'Relacionar' do painel cujo cabeçalho == header_text; no #tableModal
    paginação 300 + checkbox-mestre (checkAllOptions) → Confirmar."""
    clicked = page.evaluate(
        """(hdrText) => {
            const hdr=[...document.querySelectorAll('*')].find(e=>e.children.length===0 && (e.textContent||'').trim()===hdrText);
            if(!hdr) return false;
            let panel=hdr; for(let d=0;d<6&&panel;d++){ panel=panel.parentElement; if(panel && /Relacionar/i.test(panel.innerText||'') && panel.querySelector('table')) break; }
            const b=panel && [...panel.querySelectorAll('button')].find(x=>/Relacionar/i.test(x.innerText)&&!x.disabled);
            if(b){ b.scrollIntoView({block:'center'}); b.click(); return true; } return false;
        }""",
        header_text,
    )
    if not clicked:
        raise RuntimeError(f"Relacionar ({header_text}): botão indisponível")
    if not wait_modal(page, "tableModal"):
        raise RuntimeError(f"Relacionar ({header_text}): modal não abriu")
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
        raise RuntimeError(f"Relacionar ({header_text}): nenhuma linha selecionada")
    _tablemodal_confirm(page)
    return n


def _set_modal_tipo(page, tipo: str) -> None:
    res = page.evaluate(
        """(tipo) => {
            const m=document.querySelector('.modal.in')||document;
            const findLabel=(t)=>[...m.querySelectorAll('*')].find(el=>el.children.length===0 && (el.textContent||'').trim()===t);
            const nearest=(l,sel)=>{let n=l,d=0;while(n&&d<6){const c=n.querySelector?n.querySelector(sel):null;if(c)return c;n=n.parentElement;d++;}return null;};
            const s=nearest(findLabel('Tipo de responsável'),'select'); if(!s) return 'NO_SELECT';
            const o=[...s.options].find(o=>o.text.trim()===tipo); if(!o) return 'NO_OPT';
            s.value=o.value; s.dispatchEvent(new Event('change',{bubbles:true}));
            return s.options[s.selectedIndex].text.trim()===tipo ? 'OK' : 'BAD';
        }""",
        tipo,
    )
    if res != "OK":
        raise RuntimeError(f"Tipo de responsável={tipo!r}: {res}")


def _add_responsavel(page, tipo: str, codigo: str, data_inicio: str) -> None:
    """Responsáveis → Novo → Tipo + lupa (advogado/pessoa) por código + Início → Confirmar."""
    clicked = page.evaluate(
        """() => { const hdr=[...document.querySelectorAll('*')].find(e=>e.children.length===0 && (e.textContent||'').trim()==='Responsáveis');
            let panel=hdr; for(let d=0;d<6&&panel;d++){ panel=panel.parentElement; if(panel && /Tipo de respons[áa]vel/i.test(panel.innerText||'')) break; }
            const b=panel && [...panel.querySelectorAll('button')].find(x=>/Novo/i.test(x.innerText));
            if(b){ b.click(); return true; } return false; }"""
    )
    if not clicked:
        raise RuntimeError("Responsáveis: botão Novo indisponível")
    page.wait_for_timeout(800)
    _set_modal_tipo(page, tipo)
    page.wait_for_timeout(400)
    wrapper = _LUPA_POR_TIPO.get(tipo, "select_pessoa")
    opened = page.evaluate(
        """(wid) => { const w=document.querySelector('.modal.in [id="'+wid+'"]')||document.querySelector('[id="'+wid+'"]');
            const b=w && (w.querySelector('button[aria-label="Help"]')||w.querySelector('button'));
            if(b && !b.disabled){ b.click(); return true; } return false; }""",
        wrapper,
    )
    if not opened:
        raise RuntimeError(f"Responsável {tipo}: lupa {wrapper} não abriu")
    if not wait_modal(page, "tableModal"):
        raise RuntimeError(f"Responsável {tipo}: tableModal não abriu")
    page.wait_for_timeout(600)
    _tablemodal_search_pick(page, codigo, codigo)  # busca por código, pega o exato
    page.wait_for_timeout(400)
    # Início = início vigência (datepicker_inicio dentro do modal)
    loc = page.locator('.modal.in [id*="datepicker_inicio"] input').first
    loc.click(click_count=3)
    loc.press("Backspace")
    loc.press_sequentially(data_inicio, delay=30)
    loc.press("Tab")
    page.wait_for_timeout(400)
    ok = page.evaluate(
        """() => { const m=document.querySelector('.modal.in'); if(!m) return false;
            const b=[...m.querySelectorAll('button')].find(x=>/Confirmar/i.test(x.innerText)&&x.classList.contains('btn-primary')&&!x.disabled);
            if(b){ b.click(); return true; } return false; }"""
    )
    if not ok:
        raise RuntimeError(f"Responsável {tipo}: Confirmar indisponível")
    page.wait_for_timeout(800)


def _contrato_existe(page) -> bool:
    """True se a tabela de contratos já tem uma linha (idempotência)."""
    return page.evaluate(
        """() => [...document.querySelectorAll('table tbody tr')]
            .some(tr => tr.querySelectorAll('td').length && (tr.innerText||'').trim() && !/Sem dados/i.test(tr.innerText||''));"""
    )


# ---------------------------------------------------------------------------
# Etapas do wizard
# ---------------------------------------------------------------------------

def _etapa_contrato(page, numero, documento, datas, responsaveis):
    _set_native(page, 'input[id*="input_numero"]', numero)
    _set_date_id(page, "datepicker_emissao", datas["emissao"])
    _set_date_id(page, "datepicker_assinatura", datas["assinatura"])
    _set_date_id(page, "datepicker_inicioVigencia", datas["inicio_vigencia"])
    _set_date_id(page, "datepicker_vencimento_", datas["vencimento"])  # _ evita casar vencimentoExecucao
    _pick_credor(page, documento)
    _set_enum_by_text(page, "Permite subcontratação", "Não")
    n = _relacionar_todos(page, "Documentos de Habilitação")
    console.print(f"  [dim]  documentos de habilitação: {n}[/dim]")
    for r in responsaveis:
        _add_responsavel(page, r["tipo"], str(r["codigo"]), datas["inicio_vigencia"])
    console.print(f"  [dim]  responsáveis: {len(responsaveis)}[/dim]")
    _ensure_no_modal(page)  # garante que nenhum lookup ficou aberto antes do Próximo


def _ensure_no_modal(page, *, timeout=12):
    """Fecha QUALQUER modal overlay (.modal.in) ainda pendurado ANTES de interagir
    com a etapa. Sob carga, modais de etapas/passos anteriores ficam no DOM (o SPA
    hash-route NÃO recarrega entre passos) e interceptam os cliques — já vimos o
    #tableModal (Documentos de Habilitação, Passo 5) E o #formModal/
    licitacao-abertura-preco-global-modal (abertura de preço, vazado do Passo 4).
    Fecha pela VIA DO ANGULAR (Cancelar/Fechar/X) — remover o DOM o AngularJS
    re-renderiza. A etapa do contrato é uma VIEW (não modal), então nenhum
    .modal.in deveria existir aqui → fechá-los é seguro. Poll até sumir; força-
    remove como último recurso (com diagnóstico)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not page.evaluate("() => document.querySelectorAll('.modal.in').length"):
            return True
        page.evaluate(
            """() => { for (const m of document.querySelectorAll('.modal.in')) {
                let b=[...m.querySelectorAll('button')].find(x=>x.offsetParent!==null && !x.disabled && /Cancelar|Fechar/i.test(x.innerText||''));
                if(!b) b=m.querySelector('.modal-header .close, [data-dismiss="modal"], button[aria-label="Close"]');
                if(b) b.click();
            } }"""
        )
        page.keyboard.press("Escape")
        page.wait_for_timeout(500)
    diag = page.evaluate(
        r"""() => [...document.querySelectorAll('.modal.in')].map(m=>({
            id:(m.id||m.tagName), txt:(m.innerText||'').replace(/\s+/g,' ').slice(0,50),
            btns:[...m.querySelectorAll('button')].filter(b=>b.offsetParent!==null).map(b=>(b.innerText||'').trim()).slice(0,6) }))"""
    )
    console.print(f"  [yellow]  _ensure_no_modal: não fechou → {diag}[/yellow]")
    page.evaluate(
        """() => { document.querySelectorAll('.modal.in, .modal-backdrop').forEach(el=>el.remove());
            document.body.classList.remove('modal-open'); document.body.style.overflow=''; }"""
    )
    page.wait_for_timeout(300)
    return False


def _etapa_execucao(page, inicio_vig, fim_vig):
    _ensure_no_modal(page)  # modais zumbis (habilitação/abertura de preço) interceptam cliques
    _set_enum_by_text(page, "Previsão de cessão contratual", "Não")
    _set_enum_by_text(page, "Tipo", "2 - Por prazo")
    _set_enum_by_text(page, "Forma de pagamento", "A prazo")
    _ensure_no_modal(page)  # de novo, caso algum modal tenha (re)aparecido nos enums
    _set_date_id(page, "datepicker_inicioExecucao", inicio_vig)
    # Data fim da execução = vencimento do contrato (NÃO a assinatura/início).
    _set_date_id(page, "datepicker_vencimentoExecucao", fim_vig)


def _etapa_itens(page):
    # único Relacionar habilitado e visível na etapa de Itens
    clicked = page.evaluate(
        """() => { const b=[...document.querySelectorAll('button')].find(x=>/Relacionar/i.test(x.innerText)&&!x.disabled&&x.offsetParent!==null);
            if(b){ b.scrollIntoView({block:'center'}); b.click(); return true; } return false; }"""
    )
    if not clicked:
        raise RuntimeError("Itens: Relacionar indisponível")
    if not wait_modal(page, "tableModal"):
        raise RuntimeError("Itens: modal não abriu")
    page.wait_for_timeout(700)
    n = page.evaluate(
        """() => { const m=document.querySelector('#tableModal.in');
            const mc=m.querySelector('input[ng-model="checkAllOptions"]'); if(mc&&!mc.checked) mc.click();
            return [...m.querySelectorAll('input[ng-model="row.selecionado"]')].filter(c=>c.checked).length; }"""
    )
    if not n:
        raise RuntimeError("Itens: nenhum item selecionado")
    _tablemodal_confirm(page)


def _etapa_parcela(page, numero_parcela, vencimento, valor_brl):
    """Programação Financeira: Novo → linha (Número da parcela, Vencimento, Valor)."""
    page.evaluate(
        """() => { const b=[...document.querySelectorAll('button[action-type="DRAFT_NEW_ROW"]')].find(x=>x.offsetParent!==null);
            if(b) b.click(); }"""
    )
    page.wait_for_timeout(800)
    # marca o input de data (col 1, $ctrl.inputValue) p/ digitar com Tab
    marked = page.evaluate(
        """(arg) => { let row=null; for(const t of document.querySelectorAll('table')){ const h=t.querySelector('thead')?.innerText||''; if(/N[úu]mero da parcela/i.test(h)&&/Vencimento/i.test(h)){ row=t.querySelector('tbody tr'); break; } }
            if(!row) return false; const tds=[...row.querySelectorAll('td')];
            const s=Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set;
            const num=tds[0].querySelector('input'); s.call(num,arg.num); num.dispatchEvent(new Event('input',{bubbles:true})); num.dispatchEvent(new Event('change',{bubbles:true}));
            const val=tds[2].querySelector('input'); s.call(val,arg.val); val.dispatchEvent(new Event('input',{bubbles:true})); val.dispatchEvent(new Event('change',{bubbles:true}));
            tds[1].querySelector('input').setAttribute('data-pick','parceladate'); return true; }""",
        {"num": str(numero_parcela), "val": valor_brl},
    )
    if not marked:
        raise RuntimeError("Parcela: linha não criada")
    loc = page.locator('[data-pick="parceladate"]').first
    loc.click()
    loc.press_sequentially(vencimento, delay=30)
    loc.press("Tab")
    page.wait_for_timeout(400)


def _gerar(page) -> str:
    """Gera o contrato; trata o Atenção [RW-0004] (docs vencidos); retorna o id
    do contrato (da URL pós-Gerar, em mode:INFO)."""
    page.evaluate(
        """() => { const b=[...document.querySelectorAll('button')].find(x=>/Gerar/i.test(x.innerText)&&!x.closest('.modal')&&x.getBoundingClientRect().width>0&&!x.disabled);
            if(b) b.click(); }"""
    )
    page.wait_for_timeout(1_500)
    _confirm_atencao_all(page, timeout_s=8)
    if not _wait_url(page, "mode%22:%22INFO", timeout=15):
        _confirm_atencao_all(page, timeout_s=6)  # pode haver uma 2ª Atenção
        if not _wait_url(page, "mode%22:%22INFO", timeout=10):
            raise RuntimeError("Contratar: Gerar não confirmou (sem mode:INFO)")
    wait_ready(page)
    cid = page.evaluate(
        r"""() => { const m=location.href.match(/%22id%22:(\d+)/)||location.href.match(/"id":(\d+)/); return m?m[1]:null; }"""
    )
    if not cid:
        raise RuntimeError("Contratar: id do contrato não capturado da URL")
    return cid


# ---------------------------------------------------------------------------
# Textos + Publicar do contrato (após Gerar)
# ---------------------------------------------------------------------------

def _open_contrato_info(page, contrato_id) -> None:
    page.evaluate("() => { window.onbeforeunload = null; }")
    url = f'{COMPRAS_BASE}/secure/contrato/movimentoCustom?params=%7B%22id%22:{contrato_id},%22mode%22:%22INFO%22%7D'
    page.goto(url, wait_until="commit", timeout=60_000)
    wait_ready(page)
    page.wait_for_timeout(2_500)


def _tem_linha(page) -> bool:
    return page.evaluate(
        """() => [...document.querySelectorAll('table tbody tr')]
            .some(tr => tr.querySelectorAll('td').length && (tr.innerText||'').trim() && !/Sem dados/i.test(tr.innerText||''));"""
    )


def contrato_textos(page, contrato_id, texto_nome, pdf_path) -> None:
    """Dados Complementares → Textos → Novo: Tipo 03.01 + Nome + upload do PDF do
    contrato. Idempotente (pula se já há texto)."""
    _open_contrato_info(page, contrato_id)
    if _click_menu_item(page, "Textos") != "CLICKED":
        raise RuntimeError("Textos (contrato): menu indisponível")
    if not _wait_url(page, "textosTable"):
        raise RuntimeError("Textos (contrato): tabela não abriu")
    wait_ready(page)
    page.wait_for_timeout(1_500)
    if _tem_linha(page):
        console.print("  [yellow]  Texto já existe — pulando[/yellow]")
        return
    page.evaluate("() => { const b=document.querySelector('li.action-item-main[uib-tooltip=\"Novo\"]'); if(b) b.click(); }")
    if not _wait_url(page, "textosView"):
        raise RuntimeError("Textos (contrato): form Novo não abriu")
    wait_ready(page)
    page.wait_for_timeout(1_500)
    _open_lupa(page, "select_texto.textoPasta")
    _tablemodal_pick_contains(page, "03.01")
    page.evaluate(
        """(nome) => { const i=document.querySelector('input[ng-model="model.texto.anexo.nome"]');
            if(i){ i.focus(); const s=Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set;
                   s.call(i,nome); i.dispatchEvent(new Event('input',{bubbles:true})); i.dispatchEvent(new Event('change',{bubbles:true})); } }""",
        texto_nome,
    )
    with page.expect_file_chooser(timeout=10_000) as fc:
        page.locator(".fileinput .btn-file").first.click()
    fc.value.set_files(str(pdf_path.resolve()))
    page.wait_for_timeout(1_500)
    ok = page.evaluate(
        "() => { const w=document.querySelector('.fileinput, .epublica-fileinput'); return !!w && (w.classList.contains('fileinput-exists') || ((w.querySelector('.fileinput-filename')?.innerText)||'').trim().length>0); }"
    )
    if not ok:
        raise RuntimeError(f"Texto (contrato): upload de {pdf_path.name} não anexou")
    page.evaluate(
        "() => { const b=[...document.querySelectorAll('button')].find(x=>/^Salvar$/i.test((x.innerText||'').trim())&&!x.closest('.modal')&&x.getBoundingClientRect().width>0&&!x.disabled); if(b) b.click(); }"
    )
    if not _wait_url(page, "mode%22:%22QUERY"):
        raise RuntimeError("Texto (contrato): Salvar não confirmou (sem QUERY)")
    console.print(f"  [green]✓ Texto do contrato[/green] [dim]({texto_nome})[/dim]")


def contrato_publicar(page, contrato_id, texto_nome, emissao, url_publicacao) -> None:
    """Movimentos → Publicar → Novo: data, Texto (pelo nome), Tipo 9, Veículo 10,
    URL. Idempotente (pula se já há publicação)."""
    _open_contrato_info(page, contrato_id)
    if _click_menu_item(page, "Publicar") != "CLICKED":
        raise RuntimeError("Publicar (contrato): menu indisponível")
    if not _wait_url(page, "publicacao-contratoTable"):
        raise RuntimeError("Publicar (contrato): tabela não abriu")
    wait_ready(page)
    page.wait_for_timeout(1_500)
    if _tem_linha(page):
        console.print("  [yellow]  Publicação já existe — pulando[/yellow]")
        return
    page.evaluate("() => { const b=document.querySelector('li.action-item-main[uib-tooltip=\"Novo\"]'); if(b) b.click(); }")
    if not _wait_url(page, "publicacao-contratoView"):
        raise RuntimeError("Publicar (contrato): form Novo não abriu")
    wait_ready(page)
    page.wait_for_timeout(1_500)
    _set_date_id(page, "datepicker_data", emissao)
    _open_lupa(page, "select_texto")
    _tablemodal_pick_contains(page, texto_nome)
    _open_lupa(page, "select_tipo")
    _tablemodal_pick_code(page, "9")
    _open_lupa(page, "select_veiculo")
    _tablemodal_pick_code(page, "10")
    page.evaluate(
        """(url) => { const i=document.querySelector('input[id*="input_url"]');
            if(i){ i.focus(); const s=Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set;
                   s.call(i,url); i.dispatchEvent(new Event('input',{bubbles:true})); i.dispatchEvent(new Event('change',{bubbles:true})); } }""",
        url_publicacao,
    )
    page.evaluate(
        "() => { const b=[...document.querySelectorAll('button')].find(x=>/^Salvar$/i.test((x.innerText||'').trim())&&!x.closest('.modal')&&x.getBoundingClientRect().width>0&&!x.disabled); if(b) b.click(); }"
    )
    if not _wait_url(page, "mode%22:%22QUERY"):
        raise RuntimeError("Publicar (contrato): Salvar não confirmou (sem QUERY)")
    console.print("  [green]✓ Publicação do contrato[/green]")


# ---------------------------------------------------------------------------
# Orquestração do passo
# ---------------------------------------------------------------------------

def process_one(page, data, cfg, dates) -> str:
    numero_field = f"{cfg.test_prefix}INEX-{data['numero_inex']}"
    console.print(f"  [dim]→ Localizando processo {numero_field}…[/dim]")
    rid = find_processo_rid(page, numero_field)
    if not rid:
        raise RuntimeError(f"Processo {numero_field} não encontrado para contratação")

    contrato_pdf = find_contrato_pdf(data["folder"])
    if not contrato_pdf:
        raise RuntimeError(f"CONTRATO*.pdf não encontrado em {data['folder']}")
    contrato = process_contrato(contrato_pdf)
    if not contrato["numero"]:
        raise RuntimeError(f"Número do contrato não extraído de {contrato_pdf.name}")
    numero = f"{cfg.test_prefix}{contrato['numero']}{cfg.contrato_sufixo}"

    assinatura = dates["assinatura"]
    datas = {
        "emissao": dates["emissao"],
        "assinatura": assinatura,
        "inicio_vigencia": dates.get("inicio_vigencia") or assinatura,  # prompt próprio
        "vencimento": dates["fim_vigencia"],     # fim da vigência do contrato
    }
    venc_inicial = dates["fim_vigencia"]  # vencimento da parcela = fim da vigência (fixo)
    num_parcelas = dates.get("num_parcelas", 1)
    valor_brl = data["valor_total"].replace("R$", "").replace(".", "").strip()  # "9.000,00"→"9000,00"

    if not cfg.responsaveis:
        raise RuntimeError("info.toml: nenhum 'responsaveis' configurado para a Contratação")

    dismiss_blocking_dialogs(page)
    console.print("  [dim]→ Movimentos → Contratar…[/dim]")
    open_inex_info(page, rid)
    if _click_menu_item(page, "Contratar") != "CLICKED":
        raise RuntimeError("Contratar: ação indisponível")
    if not _wait_url(page, "contratoTable"):
        raise RuntimeError("Contratar: tabela de contratos não abriu")
    wait_ready(page)
    page.wait_for_timeout(1_500)
    if _contrato_existe(page):
        console.print("  [yellow]  Contrato já existe — pulando[/yellow]")
        return "skip"

    page.evaluate("() => { const b=document.querySelector('li.action-item-main[uib-tooltip=\"Novo\"]'); if(b) b.click(); }")
    if not _wait_url(page, "movimentoCustom"):
        raise RuntimeError("Contratar: wizard (Novo) não abriu")
    wait_ready(page)
    page.wait_for_timeout(2_000)

    console.print(f"  [dim]→ Etapa Contrato (Número {numero})…[/dim]")
    _etapa_contrato(page, numero, data["documento"], datas, cfg.responsaveis)
    click_proximo(page)

    console.print("  [dim]→ Etapa Execução/Entrega…[/dim]")
    _etapa_execucao(page, assinatura, datas["vencimento"])
    click_proximo(page)

    console.print("  [dim]→ Etapa Itens…[/dim]")
    _etapa_itens(page)
    click_proximo(page)

    console.print(f"  [dim]→ Etapa Despesa ({cfg.despesa})…[/dim]")
    add_despesa(page, data["valor_total"])
    click_proximo(page)

    console.print(f"  [dim]→ Etapa Parcela (nº {num_parcelas}, venc {venc_inicial})…[/dim]")
    _etapa_parcela(page, num_parcelas, venc_inicial, valor_brl)

    console.print("  [dim]→ Gerar contrato…[/dim]")
    contrato_id = _gerar(page)
    console.print(f"  [green]✓ Contrato gerado[/green] [dim]({numero}, id {contrato_id})[/dim]")

    # Texto (03.01) + Publicação do contrato. Nome do texto = número do PDF +
    # sufixo (SEM test_prefix; escopado ao contrato, sem colisão entre runs).
    texto_nome = f"{contrato['numero']}{cfg.contrato_sufixo}"
    console.print("  [dim]→ Texto do contrato (03.01)…[/dim]")
    contrato_textos(page, contrato_id, texto_nome, contrato_pdf)
    console.print("  [dim]→ Publicar contrato…[/dim]")
    # A publicação do contrato não pode ser anterior à assinatura ([CMP-0008]),
    # então usa a data mais recente entre emissão e assinatura.
    pub_date = _data_mais_recente(dates.get("emissao"), dates.get("assinatura"))
    contrato_publicar(page, contrato_id, texto_nome, pub_date, cfg.url_publicacao)

    console.print("  [green]✓ Contratação concluída[/green]")
    return "contratado"
