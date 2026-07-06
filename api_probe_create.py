"""
Probe descartável: cria (rascunho, commit=False) uma Liquidação de Empenho via HTTP
direto, mirando um empenho FRESCO (360/2026 — Nota_de_Empenho (34).pdf).

Loga headless com Playwright, extrai o token/exercício da sessão (src.api), monta um
httpx.Client autenticado e chama src.liquidacao_api.criar_liquidacao(commit=False),
imprimindo o status de cada passo (200/erro) e os ids threaded.

SEM COMMIT: monta o rascunho descartável e NÃO chama wizard/save. Nada persiste.

    uv run api_probe_create.py
"""

import tomllib
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from playwright.sync_api import sync_playwright

from create_liquidacao import diversos_numero_text
from src.api import make_client, session_from_page
from src.extract_empenho import process_pdf
from src.liquidacao_api import criar_liquidacao
from src.login import ALIAS, login

EMPENHOS = Path("EMPENHOS")
TARGET_PDF = EMPENHOS / "Nota_de_Empenho (34).pdf"   # empenho 360/2026 (fresco)


def parcela_num(valor_liquido_str: str, num_parcelas: int) -> float:
    raw = valor_liquido_str.replace(".", "").replace(",", ".")
    p = (Decimal(raw) / Decimal(num_parcelas)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return float(p)


def main() -> None:
    info = tomllib.loads((EMPENHOS / "info.toml").read_text(encoding="utf-8"))
    doc = process_pdf(TARGET_PDF)
    numero = doc["numero"]
    if doc["extraction_errors"]:
        raise SystemExit(f"extração falhou: {doc['extraction_errors']}")

    valor = parcela_num(doc["valor_liquido"], info["num_parcelas"])
    diversos_num = diversos_numero_text(numero, info["diversos_numero"])

    # info.toml traz data="07/07/2026" (futura p/ a data atual do sistema 06/07/2026),
    # o que dispara o CONFIRM [RW-1002] "Data de emissão superior à data atual" no passo 9.
    # O trace de referência NÃO capturou esse resend de confirmação, então para validar a
    # máquina de estados inteira (1..11 = 200) usamos uma data não-futura no probe.
    data_probe = date.today().strftime("%d/%m/%Y")

    print(f"Alvo: empenho {numero}  (PDF {TARGET_PDF.name})")
    print(f"  valor_liquido={doc['valor_liquido']}  num_parcelas={info['num_parcelas']}"
          f"  -> parcela={valor}")
    print(f"  data(info.toml)={info['data']}  data(probe, não-futura)={data_probe}"
          f"  diversos_numero={diversos_num!r}")
    print(f"  COMMIT=False (rascunho descartável)\n")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        login(page)
        sess = session_from_page(page)
        exercicio = sess["exercicio"]
        print(f"Sessão: exercicio={exercicio}  token={'sim' if sess.get('token') else 'NÃO'}\n")
        steps: list = []
        res = None
        with make_client(page, alias=ALIAS) as client:
            try:
                res = criar_liquidacao(
                    client,
                    exercicio=exercicio,
                    empenho_numero=numero,
                    data=data_probe,
                    valor=valor,
                    diversos_numero=diversos_num,
                    alias=ALIAS,
                    commit=False,
                    steps_log=steps,
                )
            except RuntimeError as e:
                print("FALHOU:", e)
        browser.close()

    print("\n=== Status por passo ===")
    for s in steps:
        flag = "OK " if s["ok"] else "ERRO"
        line = f"  [{flag}] {s['step']:24} HTTP {s['status']}"
        if not s["ok"]:
            line += f"  -> {s.get('error','')[:300]}"
        print(line)

    if res:
        print("\n=== IDs threaded ===")
        for k in ("internalId", "empenho_id", "idPessoaEmpenho", "draftTaskId",
                  "diversos_id", "merge_size", "committed"):
            print(f"  {k:16} = {res.get(k)}")
        print(f"\n  note: {res.get('note')}")


if __name__ == "__main__":
    main()
