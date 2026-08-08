"""run_liquidacao.py — orquestrador HTTP (httpx) da Liquidação de Empenho, EM PARALELO.

Substitui o caminho Playwright (`create_liquidacao.py`) por chamadas de API diretas ao
backend SPA do e-Publica. O "tijolo" é `src.liquidacao_api.criar_liquidacao` (wizard de 12
passos HTTP, já provado ponta a ponta) — aqui só orquestramos vários empenhos:

  1. Lê EMPENHOS/*.pdf + info.toml → por empenho: numero, valor da PARCELA
     (valor_liquido ÷ num_parcelas) e o texto do Diversos ("NNN/AAAA - PNN").
  2. Login 1x via Playwright headless → extrai JWT/exercício (localStorage) → monta
     1 httpx.Client autenticado (Bearer) → FECHA o browser (o resto é só HTTP).
  3. Skip-se-já-existe: POST empenhoLiquidacao/listAll por empenho; pula quem já tem
     uma Liquidação (EMPENHO_LIQUIDACAO) na MESMA data → evita [RW-0003] e trabalho à toa.
  4. Cria os NÃO-pulados EM PARALELO (ThreadPoolExecutor); httpx.Client é thread-safe e
     cada empenho tem seu próprio internalId (independentes). Uma falha não derruba as outras.
  5. Resumo `rich` (Criado / Pulado / Falhou + tempos).

Uso (in-process pelo launcher `automacao.py`, ou direto):
    uv run run_liquidacao.py [--workers N] [--limit N] [--data dd/mm/aaaa] [--dry-run]

  --workers N   nº de empenhos criados em paralelo (default 1 = sequencial)
  --limit N     processa só os N primeiros empenhos
  --data D      força a data do movimento (default: info.toml `data`)
  --dry-run     commit=False — monta o rascunho e NÃO chama wizard/save (nada de
                Liquidação persiste). ⚠ mesmo assim o passo diversos/save grava um
                DocumentoFiscal Diversos (lixo de teste). Use só p/ medir concorrência.

Sempre headless (sem `--show`): não há mais navegação, só HTTP.
"""

from __future__ import annotations

import argparse
import copy
import sys
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from playwright.sync_api import sync_playwright
from rich.console import Console
from rich.table import Table

from src.create_liquidacao import diversos_numero_text, parcela_index
from src.api import make_client, session_from_page
from src.extract_empenho import process_pdf
from src.epublica_rest import load_trace, template as _template
from src.liquidacao_api import TRACE_PATH, criar_liquidacao
from src.login import ALIAS, login

console = Console()
EMPENHOS_DIR = Path("EMPENHOS")


# Recusas de NEGÓCIO do próprio e-Publica (o sistema rejeita por regra) — NÃO são bug da
# automação. Cada código: (rótulo, cor, motivo amigável). Saldo em VERMELHO (o empenho ficou
# de fora — precisa saltar aos olhos); os demais em amarelo. O vermelho "Falhou" fica só para
# falha INESPERADA (bug/erro HTTP não catalogado).
EXPECTED_REJECTIONS = {
    "RW-6009": ("Sem saldo", "red", "empenho sem saldo — fora da liquidação (ex.: rescisão)"),
    "RW-0003": ("Pulado", "yellow", "já liquidado (Diversos já existe)"),
    "RW-1002": ("Atenção", "yellow", "data de emissão futura — ajuste a data"),
    "RW-0005": ("Atenção", "yellow", "período contábil bloqueado — ajuste a data"),
}


def classify_error(msg: str):
    """Se a mensagem contém um código de recusa de negócio conhecido, devolve
    (código, rótulo, cor, motivo amigável); senão (None, None, None, None) = falha inesperada."""
    for code, (label, style, reason) in EXPECTED_REJECTIONS.items():
        if code in (msg or ""):
            return code, label, style, reason
    return None, None, None, None


# ---------------------------------------------------------------------------
# Datas
# ---------------------------------------------------------------------------

def _to_iso(data: str) -> str:
    """'06/07/2026' -> '2026-07-06' (aceita já-ISO)."""
    data = data.strip()
    if "-" in data and len(data.split("-")[0]) == 4:
        return data
    return datetime.strptime(data, "%d/%m/%Y").strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# Montagem dos itens (PDF + info.toml)
# ---------------------------------------------------------------------------

def build_items(info: dict, limit: int | None) -> list[dict]:
    """Lê EMPENHOS/*.pdf e devolve um item por empenho válido com o valor da parcela (float)
    e o texto do Diversos já resolvidos."""
    num_parcelas = int(info["num_parcelas"])
    pdf_files = sorted(EMPENHOS_DIR.glob("*.pdf"))
    items: list[dict] = []
    for pdf_path in pdf_files:
        doc = process_pdf(pdf_path)
        if doc["extraction_errors"]:
            console.print(f"[yellow]Ignorando {pdf_path.name}: {doc['extraction_errors']}[/yellow]")
            continue
        numero = doc["numero"]
        raw = doc["valor_liquido"].replace(".", "").replace(",", ".")
        parcela = (Decimal(raw) / Decimal(num_parcelas)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        items.append({
            "filename": doc["filename"],
            "numero": numero,
            "numero_int": int(numero.split("/", 1)[0]),
            "valor_liquido": doc["valor_liquido"],
            "valor": float(parcela),
            "diversos_numero": diversos_numero_text(numero, info["diversos_numero"]),
        })
    if limit is not None:
        items = items[:limit]
    return items


# ---------------------------------------------------------------------------
# Skip-se-já-existe (POST empenhoLiquidacao/listAll)
# ---------------------------------------------------------------------------

def existing_dates(client, exercicio, bare_numero: str, numero_int: int) -> set[str]:
    """Datas ISO das Liquidações (EMPENHO_LIQUIDACAO) já existentes para este empenho.
    Reusa o template de busca do trace, trocando só o valor da busca simples."""
    tpl = copy.deepcopy(_template(load_trace(TRACE_PATH), "POST", "empenhoLiquidacao/listAll"))
    tpl["searchBean"]["searchProperties"]["simple"]["value"] = bare_numero
    r = client.post(
        f"/rest/{ALIAS}/secure/empenhoLiquidacao/listAll",
        params={"exercicio": exercicio}, json=tpl,
    )
    r.raise_for_status()
    dates: set[str] = set()
    for row in (r.json().get("rows") or []):
        emp = row.get("empenho") or {}
        if emp.get("numero") != numero_int:
            continue  # a busca "all" pode trazer parciais — só o número exato conta
        if row.get("tipoMovimento") != "EMPENHO_LIQUIDACAO":
            continue  # ignora estornos
        if row.get("data"):
            dates.add(row["data"])
    return dates


# ---------------------------------------------------------------------------
# Worker (roda em thread)
# ---------------------------------------------------------------------------

def _create_worker(client, exercicio, item, data, commit):
    steps: list = []
    t0 = time.time()
    try:
        res = criar_liquidacao(
            client, exercicio=exercicio, empenho_numero=item["numero"],
            data=data, valor=item["valor"], diversos_numero=item["diversos_numero"],
            alias=ALIAS, commit=commit, steps_log=steps,
        )
        return {"ok": True, "res": res, "elapsed": time.time() - t0, "steps": steps}
    except Exception as e:  # noqa: BLE001 — uma falha não pode derrubar as outras
        return {"ok": False, "error": str(e), "elapsed": time.time() - t0, "steps": steps}


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main(argv=None) -> None:
    run(argv)


def run(argv=None) -> None:
    parser = argparse.ArgumentParser(
        description="Cria Liquidações de Empenho via HTTP direto, em paralelo."
    )
    parser.add_argument("--workers", type=int, default=1, metavar="N",
                        help="empenhos criados em paralelo (default 1 = sequencial)")
    parser.add_argument("--limit", type=int, default=None, metavar="N",
                        help="processa só os N primeiros empenhos")
    parser.add_argument("--data", default=None, metavar="DD/MM/AAAA",
                        help="força a data do movimento (default: info.toml `data`)")
    parser.add_argument("--dry-run", action="store_true",
                        help="commit=False — não persiste a Liquidação (só p/ medir/testar)")
    args = parser.parse_args(argv)

    if not EMPENHOS_DIR.is_dir():
        console.print(f"[red]Pasta não encontrada: {EMPENHOS_DIR}/[/red]")
        sys.exit(1)
    info_path = EMPENHOS_DIR / "info.toml"
    if not info_path.exists():
        console.print(f"[red]info.toml não encontrado: {info_path}[/red]")
        sys.exit(1)
    with open(info_path, "rb") as f:
        info = tomllib.load(f)
    for key in ("data", "num_parcelas", "diversos_numero"):
        if not info.get(key):
            console.print(f"[red]{key} não definido em EMPENHOS/info.toml[/red]")
            sys.exit(1)

    data = args.data or info["data"]
    data_iso = _to_iso(data)
    commit = not args.dry_run

    items = build_items(info, args.limit)
    if not items:
        console.print(f"[red]Nenhum PDF válido em {EMPENHOS_DIR}/[/red]")
        sys.exit(1)

    idx = parcela_index(info["diversos_numero"])
    mode_txt = "[yellow]DRY-RUN (commit=False — não persiste)[/yellow]" if args.dry_run \
        else "[bold red]COMMIT REAL (persiste Liquidação)[/bold red]"
    future = "  [bold red](DATA FUTURA — pode travar no Diversos com RW-1002)[/bold red]" \
        if data_iso > date.today().strftime("%Y-%m-%d") else ""
    console.print(
        f"[bold]{len(items)}[/bold] empenho(s) · data=[bold]{data}[/bold]{future} · "
        f"parcela=[bold]#{idx}[/bold] · workers=[bold]{args.workers}[/bold] · {mode_txt}\n"
    )

    total_start = time.time()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        login(page)
        sess = session_from_page(page)
        client = make_client(page, alias=ALIAS)  # headers Bearer já baked-in
        browser.close()  # o resto é 100% HTTP — não precisa mais do navegador

    exercicio = sess["exercicio"]
    created: list[dict] = []
    skipped: list[dict] = []
    expected: list[dict] = []   # rejeições de negócio esperadas (RW-6009 etc.)
    failed: list[dict] = []

    with client:
        # --- Fase 1: skip-se-já-existe (rápido, sequencial) ---
        to_create: list[dict] = []
        for item in items:
            try:
                dates = existing_dates(client, exercicio, str(item["numero_int"]), item["numero_int"])
            except Exception as e:  # noqa: BLE001 — não conseguir checar não deve pular
                console.print(f"  [dim]{item['numero']}: falha ao checar existência ({e}); vai tentar criar[/dim]")
                dates = set()
            if data_iso in dates:
                skipped.append(item)
                console.print(f"  [yellow]⏭ {item['numero']}[/yellow] já tem Liquidação em {data}")
            else:
                to_create.append(item)

        # --- Fase 2: cria os sobreviventes EM PARALELO ---
        create_start = time.time()
        if to_create:
            console.print(
                f"\n[cyan]Criando {len(to_create)} liquidação(ões) com {args.workers} worker(s)…[/cyan]"
            )
            with ThreadPoolExecutor(max_workers=args.workers) as ex:
                futs = {
                    ex.submit(_create_worker, client, exercicio, it, data, commit): it
                    for it in to_create
                }
                for fut in as_completed(futs):
                    it = futs[fut]
                    out = fut.result()
                    if out["ok"]:
                        it["_res"] = out["res"]
                        it["_elapsed"] = out["elapsed"]
                        created.append(it)
                        tag = "criada" if commit else "rascunho (dry-run)"
                        console.print(
                            f"  [green]✓ {it['numero']}[/green] {tag} "
                            f"[dim]({out['elapsed']:.1f}s · internalId={out['res'].get('internalId')} "
                            f"diversos={out['res'].get('diversos_id')})[/dim]"
                        )
                    else:
                        it["_error"] = out["error"]
                        laststep = out["steps"][-1]["step"] if out["steps"] else "?"
                        code, label, style, reason = classify_error(out["error"])
                        if code:  # recusa de negócio do e-Publica — não é bug da automação
                            it["_label"], it["_style"], it["_reason"], it["_code"] = label, style, reason, code
                            expected.append(it)
                            console.print(
                                f"  [{style}]⚠ {it['numero']} — {reason}[/{style}] [dim][{code}][/dim]"
                            )
                        else:
                            failed.append(it)
                            console.print(
                                f"  [red]✗ {it['numero']}[/red] falhou em [{laststep}] "
                                f"[dim]({out['elapsed']:.1f}s)[/dim]: {out['error'][:200]}"
                            )
        create_elapsed = time.time() - create_start

    total_elapsed = time.time() - total_start

    # --- Resumo ---
    table = Table(title="Liquidação de Empenho (HTTP) — Resumo")
    table.add_column("Empenho", style="bold")
    table.add_column("Status")
    table.add_column("Detalhe")
    for it in created:
        r = it["_res"]
        det = f"diversos_id={r.get('diversos_id')}" + ("" if commit else "  [dim](dry-run)[/dim]")
        table.add_row(it["numero"], "[green]Criado[/green]", det)
    for it in skipped:
        table.add_row(it["numero"], "[yellow]Pulado[/yellow]", f"já existe em {data}")
    for it in expected:
        table.add_row(
            it["numero"], f"[{it['_style']}]{it['_label']}[/{it['_style']}]",
            f"{it['_reason']} [dim][{it['_code']}][/dim]",
        )
    for it in failed:
        table.add_row(it["numero"], "[red]Falhou[/red]", it["_error"][:80])
    console.print()
    console.print(table)

    n = len(created) + len(expected) + len(failed)
    avg = (create_elapsed / n) if n else 0.0
    parts = [f"criados {len(created)}", f"pulados {len(skipped)}"]
    if expected:
        sem_saldo = sum(1 for it in expected if it["_code"] == "RW-6009")
        if sem_saldo:
            parts.append(f"sem saldo {sem_saldo}")
        outras = len(expected) - sem_saldo
        if outras:
            parts.append(f"atenção {outras}")
    parts.append(f"falhas {len(failed)}")
    console.print(
        f"\n[dim]Total: {total_elapsed:.1f}s · fase de criação: {create_elapsed:.1f}s "
        f"({n} item(s), {args.workers} worker(s), média {avg:.1f}s/item) · "
        f"{' · '.join(parts)}[/dim]"
    )


if __name__ == "__main__":
    main()
