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
from src.session import console, get_data_inex


def process_one(page, data, cfg, dates, *, client) -> str:  # noqa: ARG001 — page: assinatura comum do runner
    emissao = get_data_inex("emissao_inex", data, cfg, dates)
    rest = Rest(client, alias=client.alias, exercicio=client.exercicio)

    console.print("  [dim]→ Localizando solicitação liberada…[/dim]")
    # a busca simples não casa o CNPJ pontuado — procura por um nome do contratado.
    # NÃO pelo primeiro: "14 BIS PRODUCOES ARTISTICAS LTDA" começa com "14", que a busca
    # (keyActive=all) casa em código/data de meio mundo de solicitação e empurra a nossa
    # para fora da página. O token mais longo é o mais discriminante.
    partes = (data.get("contratado") or "").split()
    termo = max(partes, key=len) if partes else data["documento"]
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
        f"  [dim]→ Inexigibilidade INEX-{data['numero_inex']} · emissão {emissao} · "
        f"{len(DOCUMENTOS_EXIGIDOS)} documentos · {len(textos)} textos…[/dim]"
    )
    out = criar_inexigibilidade(
        client,
        numero=f"{cfg.test_prefix}INEX-{data['numero_inex']}",
        emissao=emissao,
        objeto=_objeto_text(data),
        solicitacao_numero=res["numero"],
        responsavel_juridico=cfg.responsavel_juridico,
        despesas=cfg.despesas,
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
    # Os anexos são a parte que já falhou calada (upload sem `file_part` criava o texto
    # sem arquivo): listar de-para por de-para é o que torna isso visível na hora. O
    # caminho vai inteiro — é ele que denuncia arquivo com código trocado ou vindo de
    # `globais` quando deveria vir da pasta do INEX.
    largura = max((len(a["nome"]) for a in out["anexos"]), default=0)
    for a in out["anexos"]:
        console.print(f"      [dim]{a['code']:9} {a['nome']:{largura}} ← {a['arquivo']}[/dim]")
    if len(out["anexos"]) != len(textos):
        console.print(
            f"  [yellow]  ⚠ {len(out['anexos'])} de {len(textos)} textos com arquivo "
            f"anexado[/yellow]"
        )
    return str(out["licitacao_id"])
