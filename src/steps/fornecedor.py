"""Passo 1 — Fornecedor: cadastra o credor do INEX e suas habilitações de documentos.

Roda antes da Solicitação porque os Passos 4 e 5 exigem que o credor TENHA documentos
de habilitação: sem eles, `inex_api` falha com "o credor … não tem documentos de
habilitação cadastrados" (src/inex_api.py:989 e :1287).

**Fonte única: a pasta `CND*`.** Tudo o que este passo usa sai de lá — inclusive QUEM é
o fornecedor, lido do CPF/CNPJ impresso nas próprias certidões (`titular_da_pasta`). O
PDF do INEX não é consultado: da pasta do INEX vem só o caminho até a subpasta, e o
número do INEX para as mensagens de erro. Misturar as fontes (credor do INEX, certidões
da pasta) foi o que fez, em 2026-08-22, a CNDT de um fornecedor ir parar no cadastro de
outro.

Um PDF por documento, com o código do e-Publica no nome (`90349 CND Federal
(180127).pdf`). Ver `src/extract_cnd.py` para os extratores e `src/fornecedor_api.py`
para as chamadas HTTP.

O que NÃO cadastra, só relata no log:
  - 90343 (Contrato Social) e 90580 (Certidão de Falência) — documentos pessoais, quase
    sempre imagem; por ora o passo só diz se estão ou não na pasta.
  - qualquer PDF sem camada de texto (digitalizado): não há o que extrair, então pula.
"""
from src.extract_cnd import DOCUMENTOS, ler_cnds, titular_da_pasta
from src.fornecedor_api import cadastrar_fornecedor
from src.session import console


def process_one(page, data, cfg, dates, *, client) -> str:  # noqa: ARG001 — page/cfg/dates: assinatura comum do runner
    habs, relata = ler_cnds(data["folder"])

    # O log vem ANTES do cadastro: se algo falhar no meio, o operador já sabe o que a
    # pasta tinha e o que dela era aproveitável.
    for h in habs:
        if h.ok:
            aviso = f"  [yellow]({h.aviso})[/yellow]" if h.aviso else ""
            console.print(
                f"      [dim]· {h.codigo} nº {h.numero} · {h.emissao} → "
                f"{h.validade or '—'}[/dim]{aviso}"
            )
        else:
            console.print(f"      [yellow]⚠ {h.codigo} ({DOCUMENTOS[h.codigo]}): {h.erro}[/yellow]")
    for r in relata:
        estado = "na pasta (não cadastrado por ora)" if not r.erro else r.erro
        console.print(f"      [dim]· {r.codigo} ({DOCUMENTOS[r.codigo]}): {estado}[/dim]")

    extraidas = [h for h in habs if h.ok]
    if not extraidas:
        raise RuntimeError(
            f"nenhum documento legível na pasta CNDs de {data['numero_inex']} — "
            f"sem habilitação os Passos 4 e 5 falham"
        )

    # O credor é o DONO DAS CERTIDÕES. Este passo NÃO olha o PDF do INEX: credor e
    # documentos saem da MESMA fonte, a pasta CNDs. Foi misturar as duas fontes — credor
    # do INEX, certidões da pasta — que fez, em 2026-08-22, a CNDT de um fornecedor ir
    # parar no cadastro de outro. Da pasta do INEX aqui só vem o CAMINHO até a subpasta.
    documento = titular_da_pasta(extraidas)
    if not documento:
        raise RuntimeError(
            f"nenhuma certidão da pasta CNDs de {data['numero_inex']} identifica o "
            f"titular (CPF/CNPJ) — sem isso não dá para saber de quem é o cadastro"
        )
    console.print(f"  [dim]→ Credor {documento} (titular das certidões)[/dim]")

    out = cadastrar_fornecedor(client, documento=documento, habilitacoes=extraidas)

    quem = out["nome"] or documento
    if out["criou_credor"]:
        p = out["pessoa"] or {}
        origem = "pessoa criada" if p.get("criada") else f"pessoa {p.get('id')} já existia"
        console.print(f"  [green]✓ Credor {out['credor']} · {quem} criado[/green] [dim]({origem})[/dim]")
    else:
        console.print(f"  [dim]  credor {out['credor']} · {quem} já cadastrado[/dim]")

    novas = ", ".join(h["codigo"] for h in out["criadas"]) or "nenhuma"
    console.print(f"  [green]✓ Habilitações: {novas}[/green]")
    if out["ja_existiam"]:
        console.print(f"  [dim]  já existiam: {', '.join(out['ja_existiam'])}[/dim]")

    anexados = ", ".join(a["codigo"] for a in out["anexados"]) or "nenhum"
    console.print(f"  [green]✓ Anexos: {anexados}[/green]")
    if out["anexos_ja_existiam"]:
        console.print(f"  [dim]  já anexados: {', '.join(out['anexos_ja_existiam'])}[/dim]")
    return str(out["credor"])
