"""
Ponte entre a sessão autenticada do Playwright e chamadas HTTP diretas ao backend.

Fase de investigação (ver plano de migração p/ API): depois de `login(page)`, reaproveitamos
a sessão do Playwright para falar direto com o backend do e-Pública via httpx, sem navegar
elemento-a-elemento.

DESCOBERTA (capture read-only da tela de liquidação): o backend NÃO usa cookies — a sessão
tem 0 cookies. As chamadas /secure/ são autenticadas por um JWT **Bearer** que o SPA guarda
no localStorage (`epublica.token`), mais um `x-epublica-session-id` (de `epublica.sessionid`).
Replicando esses cabeçalhos, um GET a `/rest/{ALIAS}/secure/empenhoLiquidacao/listAll` respondeu
200 application/json fora do browser.

REST base:  https://itajai.e-publica.net/epublica/rest/{ALIAS}/secure/{recurso}/{acao}?exercicio={id}
  ex.: /rest/itajai/secure/empenhoLiquidacao/listAll?dados=n&exercicio=184   (184 = exercício 2026)

httpx foi escolhido de propósito: a mesma API serve para chamadas síncronas (POC/descoberta,
`httpx.Client`) e, quando migrarmos as inserções, para concorrência assíncrona
(`httpx.AsyncClient`) — itens independentes (vários empenhos, lupas → ID) podem rodar em
paralelo, já que são I/O-bound.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx

REST_BASE = "https://itajai.e-publica.net/epublica"


def session_from_page(page) -> dict:
    """Extrai do localStorage os artefatos da sessão logada (token JWT, session id, exercício).

    Retorna um dict com: token, refresh_token, session_id, exercicio (id), login.
    """
    return page.evaluate(
        """() => {
            const get = k => window.localStorage.getItem(k);
            let exercicio = null, login = null;
            try {
                const pref = JSON.parse(get('epublica.exercicio.preference') || '{}');
                const alias = Object.keys(pref)[0];
                exercicio = alias ? JSON.parse(pref[alias]).id : null;
            } catch (e) {}
            try {
                const l = JSON.parse(get('epublica.user.login') || '{}');
                login = Object.values(l)[0] || null;
            } catch (e) {}
            return {
                token: get('epublica.token'),
                refresh_token: get('epublica.refresh_token'),
                session_id: get('epublica.sessionid'),
                exercicio,
                login,
            };
        }"""
    )


def make_client(page, *, alias: str, base_url: str = REST_BASE, **kwargs) -> httpx.Client:
    """Cria um httpx.Client síncrono já autenticado (Bearer + session id) a partir da sessão logada.

    Uso:
        login(page)
        sess = session_from_page(page)
        with make_client(page, alias=ALIAS) as client:
            r = client.get(f"/rest/{ALIAS}/secure/empenhoLiquidacao/listAll",
                           params={"dados": "n", "exercicio": sess["exercicio"]})
    """
    sess = session_from_page(page)
    headers = {
        "Accept": "application/json, text/plain, */*",
        "Authorization": f"Bearer {sess['token']}",
        "Referer": f"{base_url}/web/",
    }
    if sess.get("session_id"):
        headers["x-epublica-session-id"] = sess["session_id"]
    headers.update(kwargs.pop("headers", {}))
    return httpx.Client(
        base_url=base_url,
        headers=headers,
        timeout=kwargs.pop("timeout", 60.0),
        follow_redirects=kwargs.pop("follow_redirects", True),
        **kwargs,
    )


def attach_capture(page, out_path: str | Path) -> None:
    """Registra listeners que gravam (em JSONL) as requisições XHR/fetch ao backend.

    Ferramenta de descoberta: rode um fluxo no Playwright com isto ligado e depois inspecione
    o arquivo para achar os endpoints REST que sustentam cada tela (listagem, lupa, gerar...).
    """
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    fh = out.open("w", encoding="utf-8")

    def on_response(response) -> None:
        req = response.request
        if req.resource_type not in ("xhr", "fetch"):
            return
        if "e-publica.net" not in req.url:
            return
        post = None
        try:
            post = req.post_data
        except Exception:
            pass
        rec = {
            "method": req.method,
            "url": req.url,
            "status": response.status,
            "resource_type": req.resource_type,
            "request_body": post,
        }
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        fh.flush()

    page.on("response", on_response)
