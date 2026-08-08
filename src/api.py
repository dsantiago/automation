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


class EpublicaClient(httpx.Client):
    """httpx.Client que carrega o contexto da sessão (alias, exercício, token).

    Assim quem recebe o cliente não precisa receber `exercicio`/`alias` em paralelo
    — e esses valores não podem divergir do token que autentica as chamadas.
    """

    def __init__(self, *args, alias: str, session: dict, **kwargs):
        super().__init__(*args, **kwargs)
        self.alias = alias
        self.exercicio = session.get("exercicio")
        self.session_info = session


def make_client(page, *, alias: str, base_url: str = REST_BASE, **kwargs) -> EpublicaClient:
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
    return EpublicaClient(
        alias=alias,
        session=sess,
        base_url=base_url,
        headers=headers,
        timeout=kwargs.pop("timeout", 120.0),  # o Liberar do INEX leva ~35s no servidor
        follow_redirects=kwargs.pop("follow_redirects", True),
        **kwargs,
    )


def attach_capture(page, out_path: str | Path, *, with_response: bool = False):
    """Registra listeners que gravam (em JSONL) as requisições XHR/fetch ao backend.

    Ferramenta de descoberta: rode um fluxo no Playwright com isto ligado e depois inspecione
    o arquivo para achar os endpoints REST que sustentam cada tela (listagem, lupa, gerar...).

    `with_response=True` grava também o CORPO da resposta — indispensável para replicar um
    wizard stateful, porque é de lá que saem os ids que precisam ser encadeados entre os
    passos (internalId, ids de lupa, draftTaskId...). Nesse modo o handler apenas GUARDA o
    objeto response: ler o corpo dentro do handler destrói o contexto no modo sync. Os
    corpos são lidos no `flush()`, que deve ser chamado ao fim do fluxo e ANTES de fechar
    o browser.

    Retorna `flush()`: no modo streaming ele só fecha o arquivo; com `with_response` ele
    escreve o arquivo inteiro. Chamar `flush()` é seguro (idempotente) nos dois modos.
    """
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    # Cabeçalhos que o SPA usa como protocolo (e não como transporte): é neles que
    # viaja, por exemplo, a confirmação de uma soft-validation reenviada (o corpo do
    # reenvio é idêntico ao da 1ª tentativa que voltou 409/CONFIRM).
    _SKIP_HEADERS = {
        "authorization", "cookie", "accept-encoding", "accept-language", "user-agent",
        "sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform", "sec-fetch-dest",
        "sec-fetch-mode", "sec-fetch-site", "connection", "content-length", "host",
    }

    def interesting(req) -> bool:
        return req.resource_type in ("xhr", "fetch") and "e-publica.net" in req.url

    def headers_of(req) -> dict:
        try:
            return {k: v for k, v in (req.headers or {}).items() if k.lower() not in _SKIP_HEADERS}
        except Exception:
            return {}

    def post_data(req):
        try:
            return req.post_data
        except Exception:
            return None

    if not with_response:
        fh = out.open("w", encoding="utf-8")

        def on_response(response) -> None:
            req = response.request
            if not interesting(req):
                return
            rec = {
                "method": req.method,
                "url": req.url,
                "status": response.status,
                "resource_type": req.resource_type,
                "request_body": post_data(req),
            }
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            fh.flush()

        page.on("response", on_response)

        def flush() -> Path:
            if not fh.closed:
                fh.close()
            return out

        return flush

    collected: list[tuple] = []

    def on_response(response) -> None:
        req = response.request
        if interesting(req):
            collected.append(
                (req.method, req.url, response.status, post_data(req), headers_of(req), response)
            )

    page.on("response", on_response)

    def flush() -> Path:
        with out.open("w", encoding="utf-8") as fh:
            for method, url, status, post, headers, resp in collected:
                body = None
                try:
                    ct = (resp.headers or {}).get("content-type", "")
                    if "json" in ct or "text" in ct:
                        body = resp.text()
                except Exception as e:  # noqa: BLE001 — resposta já descartada pelo browser
                    body = f"<err: {e}>"
                fh.write(
                    json.dumps(
                        {
                            "method": method,
                            "url": url,
                            "status": status,
                            "request_headers": headers,
                            "request_body": post,
                            "response_body": body,
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
        collected.clear()
        return out

    return flush
