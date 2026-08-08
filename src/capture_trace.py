"""capture_trace.py — grava um trace novo dirigindo a UI real no navegador.

  uv run python -m src.capture_trace INEX/inex_trace.novo.jsonl

Por que existe: os módulos `*_api.py` montam os payloads a partir de TEMPLATES tirados de
um trace (`src/epublica_rest.template`). O trace só tem valor se for a **traffic real do
SPA** — é dela que saem os campos que o servidor exige e que ninguém adivinharia. Como os
fluxos migrados falam HTTP direto, eles **não geram tráfego no navegador**: capturar um run
nosso produziria um arquivo vazio (e, se apontado para o trace em uso, o destruiria).

Então a captura é assim: este script abre o navegador **visível**, já logado, com o
gravador ligado, e **você executa o fluxo na mão** — exatamente como o usuário faria. Ao
terminar, volte aqui e tecle Enter: os corpos das respostas são lidos e o arquivo é escrito.

Depois, SEMPRE passe o resultado pelo `src/slim_trace.py` antes de versionar — a captura crua
traz listas inteiras de fornecedores e pessoas nas respostas de `listAll`.

O arquivo de destino nunca é sobrescrito: se já existir, o script aborta.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from src.api import attach_capture
from src.login import login


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("destino", type=Path, help="arquivo .jsonl a criar (não sobrescreve)")
    p.add_argument("--headless", action="store_true",
                   help="sem janela (só faz sentido se outro código dirigir a página)")
    args = p.parse_args(argv)

    if args.destino.exists():
        print(f"ERRO: {args.destino} já existe — escolha outro nome para não perder o trace "
              f"em uso.", file=sys.stderr)
        return 1

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=args.headless)
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        login(page)
        flush = attach_capture(page, args.destino, with_response=True)

        print(f"\nGravando em {args.destino}")
        print("Execute o fluxo na tela do navegador. Quando terminar, volte aqui e tecle Enter.")
        try:
            input()
        except (EOFError, KeyboardInterrupt):
            print("\ninterrompido — gravando o que foi capturado até aqui")

        destino = flush()  # lê os corpos ANTES de fechar o browser
        browser.close()

    linhas = sum(1 for _ in destino.open(encoding="utf-8"))
    print(f"\n{linhas} requisições gravadas em {destino}")
    if linhas == 0:
        print("Nenhuma requisição capturada — o fluxo precisa ser executado NO NAVEGADOR.")
        return 1
    print(f"Próximo passo (obrigatório antes de versionar):\n"
          f"  uv run python -m src.slim_trace {destino} --keep-response tiporegistro/listAll")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
