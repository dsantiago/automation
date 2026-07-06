"""api_probe.py — descartável. Captura req+resp de UM create de liquidação bem-sucedido
(o Playwright dirige o fluxo real) p/ desenhar a versão via API (ciclo do internalId + payloads).

Padrão seguro: o handler on_response só GUARDA o objeto response (não lê o corpo — ler dentro
do handler em modo sync destrói o contexto). Os corpos são lidos DEPOIS do fluxo, fora do handler.
"""
import json
import tomllib
from pathlib import Path

from playwright.sync_api import sync_playwright

from src.login import login
from src.extract_empenho import process_pdf
import create_liquidacao as cl

TARGET = "361/2026"  # fresco (não criado ainda); 362 já existe (198134)
TRACE = "EMPENHOS/create_trace.jsonl"

info = tomllib.load(open("EMPENHOS/info.toml", "rb"))
items = [process_pdf(p) for p in sorted(Path("EMPENHOS").glob("*.pdf"))]
item = next(i for i in items if i["numero"] == TARGET)

collected = []  # (method, url, status, request_body, response_obj)


def on_response(response):
    req = response.request
    if req.resource_type in ("xhr", "fetch") and "e-publica.net" in req.url:
        try:
            post = req.post_data
        except Exception:
            post = None
        collected.append((req.method, req.url, response.status, post, response))


with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    login(page)
    page.on("response", on_response)
    res = cl.process_empenho(page, item, info)
    print(f"\nRESULT: {res}  ({TARGET})  ·  {len(collected)} XHR capturados")

    # Lê os corpos AGORA (fora do handler, antes de fechar) — seguro.
    with open(TRACE, "w", encoding="utf-8") as fh:
        for method, url, status, post, resp in collected:
            body = None
            try:
                ct = (resp.headers or {}).get("content-type", "")
                if "json" in ct or "text" in ct:
                    body = resp.text()
            except Exception as e:
                body = f"<err: {e}>"
            fh.write(json.dumps({
                "method": method, "url": url, "status": status,
                "request_body": post, "response_body": body,
            }, ensure_ascii=False) + "\n")

    browser.close()

print("trace em", TRACE)
