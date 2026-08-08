"""Passo 4 — Homologação: sobre a Inex liberada, PUBLICA o processo e executa 4
movimentos em sequência:

  0. Publicar (idempotente; precisa vir antes dos envelopes, senão a Proposta de
     preço dispara o Atenção "textos não publicados")
  1. Abrir envelope → Documento         (participante + documentos de habilitação)
  2. Abrir envelope → Proposta de preço (itens + valor unitário do PDF + valor global)
  3. Julgar → Assistente de julgamento
  4. Adjudicar → Assistente adjudicação (homologar = Sim)

MIGRADO PARA HTTP — ver `src/inex_api.py::homologar`. Sumiram os 8 datepickers que só
commitavam com Tab ([CMP-0003]), as 7 navegações de menu e o `_fill_unit_values`, que
abria um modal por linha do grid e casava o item por regex no innerText.

A idempotência agora é explícita: cada movimento é pulado se o `labelStatusMovimento`
do processo já passou dele (Publicada → Abertura de Documento → Proposta de Preços →
Julgado → Homologado).
"""
from src.create_inex import brl_input, complemento
from src.inex_api import homologar
from src.session import console


def process_one(page, data, cfg, dates, *, client) -> str:  # noqa: ARG001 — page: assinatura comum do runner
    numero = f"{cfg.test_prefix}INEX-{data['numero_inex']}"
    console.print(f"  [dim]→ Publicar · envelopes · julgar · adjudicar ({numero})…[/dim]")

    itens = [
        {"complemento": complemento(item), "valor_unit": brl_input(item["valor_unit"])}
        for item in data["itens"]
    ]
    out = homologar(
        client,
        numero=numero,
        data=dates.get("data"),
        data_publicacao=dates.get("data_publicacao") or dates.get("data"),
        texto_nome=f"INEX {data['numero_inex']}",
        itens=itens,
        url_publicacao=cfg.url_publicacao,
        commit=True,
    )

    feito = ", ".join(out["feito"]) or "nada (já homologado)"
    console.print(f"  [green]✓ Homologação concluída[/green] [dim]({feito})[/dim]")
    return str(out["licitacao_id"])
