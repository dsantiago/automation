"""probe_saldo.py — descartável. Investiga (read-only, via API) por que o empenho 356/2026
falhou com [RW-6009] saldo insuficiente: soma as liquidações já existentes e compara com o total."""
import json
from pathlib import Path
from decimal import Decimal

from playwright.sync_api import sync_playwright

from src.login import login, ALIAS
from src.api import make_client, session_from_page
from src.extract_empenho import process_pdf

ALVOS = ["356", "355"]  # 356 falhou; 355 passou (comparação)

# template do listAll (retorna rows) do trace
rows = [json.loads(l) for l in open("EMPENHOS/create_trace.jsonl")]
tmpl = next(json.loads(r["request_body"]) for r in rows
            if "empenhoLiquidacao/listAll" in r["url"] and r["method"] == "POST"
            and r.get("response_body") and json.loads(r["response_body"]).get("rows"))

# total de cada empenho pelos PDFs
totais = {}
for pdf in Path("EMPENHOS").glob("*.pdf"):
    d = process_pdf(pdf)
    if d.get("numero"):
        totais[d["numero"].split("/")[0]] = d["valor_liquido"]

def brl(s):
    return Decimal(str(s).replace(".", "").replace(",", ".")) if isinstance(s, str) else Decimal(str(s))

with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    page = b.new_page()
    login(page)
    sess = session_from_page(page)
    ex = sess["exercicio"]
    with make_client(page, alias=ALIAS) as client:
        for alvo in ALVOS:
            body = json.loads(json.dumps(tmpl))  # cópia
            body["searchBean"]["searchProperties"]["simple"]["value"] = alvo
            r = client.post(f"/rest/{ALIAS}/secure/empenhoLiquidacao/listAll",
                            params={"exercicio": ex}, json=body)
            data = r.json()
            liqs = [x for x in (data.get("rows") or [])
                    if str((x.get("empenho") or {}).get("numero")) == alvo]
            soma = sum(Decimal(str(x["valor"])) for x in liqs)
            total = brl(totais.get(alvo, "0"))
            print(f"\n=== Empenho {alvo}/2026 ===  (HTTP {r.status_code})")
            print(f"  total empenho (PDF): R$ {total}")
            print(f"  {len(liqs)} liquidações já existentes:")
            for x in sorted(liqs, key=lambda z: z['data']):
                print(f"    {x['data_fmt']}  R$ {x['valor_fmt'].replace('R$ ','')}")
            print(f"  soma liquidado: R$ {soma}")
            print(f"  SALDO restante: R$ {total - soma}   (parcela = R$ {total/9:.2f})")
    b.close()
