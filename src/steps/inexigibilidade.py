"""Passo 2 — Inexigibilidade: cria o Processo de Compra a partir da solicitação
LIBERADA, parando após Configurações. NÃO libera nem publica (isso é o Passo 3).

MIGRADO PARA HTTP — ver `src/inex_api.py::criar_inexigibilidade`. Sumiram: o wizard de
4 etapas, as ~16 lupas, os 9 ciclos de Relacionar dos Documentos Exigidos, os 10
uploads por file-chooser e o poll da árvore de 39 linhas das Configurações.
"""
from src.create_processo import (
    DOCUMENTOS_EXIGIDOS,
    TEXTOS,
    _objeto_text,
    _resolve_file,
)
from src.inex_api import buscar_solicitacao_liberada, criar_inexigibilidade
from src.epublica_rest import Rest
from src.session import console, get_emissao


def process_one(page, data, cfg, dates, *, client) -> str:  # noqa: ARG001 — page: assinatura comum do runner
    emissao = get_emissao(data, cfg, dates)
    rest = Rest(client, alias=client.alias, exercicio=client.exercicio)

    console.print("  [dim]→ Localizando solicitação liberada…[/dim]")
    # a busca simples não casa o CNPJ pontuado — procura pelo 1º nome do contratado
    partes = (data.get("contratado") or "").split()
    termo = partes[0] if partes else data["documento"]
    res = buscar_solicitacao_liberada(rest, termo, data["documento"], cfg.test_prefix)
    if res is None:
        raise RuntimeError(
            f"Nenhuma solicitação LIBERADA para {data['documento']} — rode o Passo 1"
        )
    if res["exato"]:
        console.print(f"  [dim]  solicitação = {res['numero']}[/dim]")
    else:
        console.print(
            f"  [yellow]  solicitação = {res['numero']} (sem casar o prefixo "
            f"{cfg.test_prefix or '∅'} — usando a LIBERADA mais recente do CNPJ)[/yellow]"
        )

    textos = [
        (code, nome(data) if callable(nome) else nome, _resolve_file(code, source, data))
        for code, nome, source in TEXTOS
    ]

    console.print(
        f"  [dim]→ Inexigibilidade INEX-{data['numero_inex']} · {len(DOCUMENTOS_EXIGIDOS)} "
        f"documentos · {len(textos)} textos…[/dim]"
    )
    out = criar_inexigibilidade(
        client,
        numero=f"{cfg.test_prefix}INEX-{data['numero_inex']}",
        emissao=emissao,
        objeto=_objeto_text(data),
        solicitacao_numero=res["numero"],
        responsavel_juridico=cfg.responsavel_juridico,
        despesa=cfg.despesa,
        valor_total=data["valor_total"],
        documento_credor=data["documento"],
        documentos=DOCUMENTOS_EXIGIDOS,
        textos=textos,
        commit=True,
    )

    console.print(
        f"  [green]✓ Inexigibilidade criada (não liberada)[/green] "
        f"[dim](id {out['licitacao_id']}, {out['documentos']} docs, {out['textos']} textos)[/dim]"
    )
    return str(out["licitacao_id"])
