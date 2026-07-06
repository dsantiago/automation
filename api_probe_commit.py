"""Probe descartável: cria 1 Liquidação de Empenho via HTTP direto COM COMMIT (wizard/save).
Prova o create ponta a ponta sem navegador. Alvo: 360/2026, data hoje (não-futura), Diversos P03
(fresco — o P02 já existe como órfão). Cria 1 registro REAL (deletar depois).

    uv run api_probe_commit.py
"""
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from playwright.sync_api import sync_playwright

from src.api import make_client, session_from_page
from src.extract_empenho import process_pdf
from src.liquidacao_api import criar_liquidacao
from src.login import ALIAS, login

TARGET_PDF = Path("EMPENHOS") / "Nota_de_Empenho (34).pdf"  # 360/2026
NUM_PARCELAS = 9

doc = process_pdf(TARGET_PDF)
numero = doc["numero"]  # "360/2026"
raw = doc["valor_liquido"].replace(".", "").replace(",", ".")
valor = float((Decimal(raw) / Decimal(NUM_PARCELAS)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
data = date.today().strftime("%d/%m/%Y")            # hoje (não-futura)
diversos_num = f"{numero} - P03"                    # fresco (P02 já existe)

print(f"COMMIT REAL → empenho {numero} · data {data} · valor {valor} · diversos {diversos_num!r}\n")

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    login(page)
    sess = session_from_page(page)
    steps: list = []
    res = None
    with make_client(page, alias=ALIAS) as client:
        try:
            res = criar_liquidacao(
                client, exercicio=sess["exercicio"], empenho_numero=numero,
                data=data, valor=valor, diversos_numero=diversos_num,
                alias=ALIAS, commit=True, steps_log=steps,
            )
        except RuntimeError as e:
            print("FALHOU:", e)
    browser.close()

print("=== Status por passo ===")
for s in steps:
    flag = "OK " if s["ok"] else "ERRO"
    line = f"  [{flag}] {s['step']:26} HTTP {s['status']}"
    if not s["ok"]:
        line += f"  -> {s.get('error','')[:300]}"
    print(line)

if res:
    print("\n=== Resultado ===")
    for k in ("internalId", "empenho_id", "idPessoaEmpenho", "draftTaskId",
              "diversos_id", "merge_size", "committed"):
        print(f"  {k:16} = {res.get(k)}")
    print(f"  save_result     = {str(res.get('save_result'))[:400]}")
