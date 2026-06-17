"""Localização cross-step dos artefatos no sistema, por chaves determinísticas.

Cada passo roda em sua própria sessão, então não há `solic_numero`/`rid` em
memória vindos do passo anterior — precisamos relê-los das tabelas do sistema.
"""
from src.ui import find_existing_processo, open_table, wait_ready


def find_solicitacao_numero(page, data: dict, cfg) -> dict | None:
    """Localiza a solicitação LIBERADA deste INEX.

    Busca por documento (CNPJ/CPF) e, entre as linhas LIBERADA, PREFERE as que
    casam o test_prefix atual (escolhe a de maior número — a mais recente). Se
    nenhuma casar o prefixo (ex.: o `test` foi bumpado entre o Passo 1 e o Passo
    2), cai para a LIBERADA de maior número do documento. Em produção (prefixo
    vazio) isso equivale a "a LIBERADA mais recente do documento".

    Retorna {"numero": "NN/YYYY", "exato": bool} — exato=False sinaliza o
    fallback sem casar o prefixo — ou None se não houver nenhuma LIBERADA.

    Obs.: a busca rápida ("Buscar em todos") casa palavras da Descrição (nome do
    contratado, prefixo, número), mas NÃO o CNPJ pontuado — por isso buscamos
    pelo 1º nome do contratado e filtramos as linhas pelo CNPJ no texto.
    """
    open_table(page)
    termo_partes = (data.get("contratado") or "").split()
    termo = termo_partes[0] if termo_partes else data["documento"]
    s = page.locator("input[placeholder='Buscar em todos']").first
    s.click()
    s.fill("")
    s.press_sequentially(termo, delay=40)
    s.press("Enter")
    page.wait_for_timeout(2_000)
    wait_ready(page)
    return page.evaluate(
        r"""(arg) => {
            const {documento, prefix} = arg;
            const rows = [...document.querySelectorAll('table tbody tr')]
                .filter(tr => tr.querySelectorAll('td').length);
            let bestPref = -1, numPref = null, bestAny = -1, numAny = null;
            for (const tr of rows) {
                const txt = tr.innerText || '';
                if (!txt.includes(documento)) continue;
                const lib = /\bLIBERADA\b/i.test(txt) && !/N[ÃA]O\s+LIBERADA/i.test(txt);
                if (!lib) continue;
                const cell = (tr.querySelector('td')?.innerText || '');
                const m = cell.match(/(\d+)\/(\d{4})/);
                if (!m) continue;
                const num = parseInt(m[1], 10);
                if (num > bestAny) { bestAny = num; numAny = m[0]; }
                if (prefix && txt.includes(prefix) && num > bestPref) { bestPref = num; numPref = m[0]; }
            }
            if (numPref) return {numero: numPref, exato: true};
            if (numAny) return {numero: numAny, exato: false};
            return null;
        }""",
        {"documento": data["documento"], "prefix": cfg.test_prefix},
    )


def find_processo_rid(page, numero_field: str) -> str | None:
    """rid do Processo cujo Número casa `numero_field` (ex.: TEST01-INEX-012/2026).
    Chave única por INEX + prefixo, sem ambiguidade."""
    return find_existing_processo(page, numero_field)
