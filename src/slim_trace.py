"""slim_trace.py — poda e anonimiza um trace de captura para poder versionar/compartilhar.

  uv run python -m src.slim_trace INEX/inex_trace.jsonl --keep-response tiporegistro/listAll
  uv run python -m src.slim_trace EMPENHOS/create_trace.jsonl

(rodado como MÓDULO, não como arquivo: o `import src.*` precisa da raiz no sys.path)

Os traces (`src/api.attach_capture`) são a fonte dos TEMPLATES de payload: os endpoints
do e-Publica recebem grafos de entidade de centenas de campos, dos quais o código troca
uma dezena. Só que a captura é de um run REAL, então o arquivo carrega junto:

  - **peso**: respostas de `listAll` inteiras (o INEX ficou em 8 MB, sendo 5,2 MB de
    respostas), além de requisições repetidas a cada recarga de tela;
  - **dados pessoais de terceiros**: as respostas de `listAll` trazem listas inteiras de
    fornecedores e pessoas do município (dezenas de CPFs/CNPJs que nada têm a ver com o
    INEX capturado).

O que esta ferramenta faz, nesta ordem:

  1. **descarta o que não é template** — registro sem corpo de requisição não é usado por
     ninguém (`template()` e `_trace_pairs()` pulam esses);
  2. **deduplica** por (método, URL sem query, corpo) — a mesma tela recarrega várias vezes;
  3. **remove os corpos de resposta**, exceto os que o código realmente lê do trace
     (`--keep-response`; no INEX é só `tiporegistro/listAll`, usado para desambiguar as
     três lupas que compartilham o mesmo `idTable`);
  4. **mascara documentos** (CPF/CNPJ) por pseudônimos ESTÁVEIS — o mesmo documento vira
     sempre o mesmo placeholder, preservando qualquer consistência interna do payload —
     menos os passados em `--keep-doc` (o CNPJ da própria entidade, que é institucional e
     referencia a unidade gestora);
  5. **mascara nomes, e-mails e telefones de pessoas**, coletados PELA CHAVE do JSON
     (`nome`, `nomeFormatado`, `email`, `telefone`…). É automático de propósito: a versão
     anterior só mascarava documentos e dizia "está limpo" com nomes reais no arquivo.
     `--keep-text` preserva o que for institucional; `--mask-text` acrescenta textos livres.

Todos esses campos são sobrescritos em tempo de execução pelo `src/inex_api.py` — o
template só precisa da FORMA. Ainda assim, valide rodando um pipeline completo depois.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path

CNPJ_RE = re.compile(r'\b\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}\b')
CPF_RE = re.compile(r'\b\d{3}\.\d{3}\.\d{3}-\d{2}\b')
SO_DIGITOS_RE = re.compile(r'\b\d{11}\b|\b\d{14}\b')
EMAIL_RE = re.compile(r'\b[\w.+-]+@[\w-]+\.[\w.-]+\b')
TELEFONE_RE = re.compile(r'\(?\d{2}\)?\s?\d{4,5}-?\d{4}')


def _padrao_flexivel(valor: str) -> re.Pattern:
    """Regex que casa o valor tolerando variação de hífen e de espaçamento.

    O MESMO nome aparece com hífen no campo `nome` ("TPM - FULANO LTDA") e com travessão
    na `descricao` ("TPM – FULANO LTDA"). Comparação literal mascarava um e deixava o
    outro passar para o repositório.
    """
    partes = [re.escape(t) for t in re.split(r'[\s\-–—]+', valor.strip()) if t]
    return re.compile(r'[\s\-–—]+'.join(partes))


def _mascarar_pessoa(valor: str) -> bool:
    """Só mascara o que é seguro trocar por substring.

    Valores de UMA palavra são recusados: as chaves de pessoa também guardam nomes de
    cidade e país ("Itajaí", "Brasil"), e trocá-los como substring corrompe textos
    institucionais ("Fundação Cultural de Itajaí"). E-mail e telefone passam mesmo com
    uma palavra só — ali o risco de colisão não existe.
    """
    if EMAIL_RE.fullmatch(valor) or TELEFONE_RE.fullmatch(valor):
        return True
    return len(valor.split()) >= 2

# Chaves cujo VALOR é nome de pessoa. Deliberadamente NÃO inclui `denominacao`, que no
# e-Publica também nomeia entidade, finalidade e material — mascarar aquilo quebraria
# referências institucionais sem ganho de privacidade.
CHAVES_DE_PESSOA = {
    "nome", "nomeFormatado", "nomeResponsavel", "nomePessoa", "nomeFantasia",
    "razaoSocial", "email", "telefone", "celular", "rg",
}


def _digitos(doc: str) -> str:
    return re.sub(r'\D', '', doc)


def coletar_pessoais(no, achados: set) -> set:
    """Percorre o JSON e junta os valores das chaves que nomeiam PESSOAS.

    Coletar pela CHAVE (e não por heurística de texto) é o que evita mascarar nome de
    órgão, de material ou de finalidade — que aparecem em `denominacao` e precisam
    continuar legíveis no template.
    """
    if isinstance(no, dict):
        for k, v in no.items():
            if k in CHAVES_DE_PESSOA and isinstance(v, str) and len(v.strip()) > 3:
                # ignora o que JÁ é placeholder: rodar a ferramenta duas vezes no mesmo
                # arquivo acusava os próprios pseudônimos como resíduo
                if not v.strip().startswith("ANONIMIZADO"):
                    achados.add(v.strip())
            else:
                coletar_pessoais(v, achados)
    elif isinstance(no, list):
        for v in no:
            coletar_pessoais(v, achados)
    return achados


class Mascarador:
    """Troca documentos por pseudônimos estáveis (1º CNPJ → 11.111.111/0001-11, etc.).

    Estável = o mesmo documento vira sempre o mesmo placeholder, inclusive na forma sem
    pontuação: há payloads que carregam as duas (`cpfCnpj` e `cpfCnpj_fmt`) e o servidor
    espera que batam entre si.
    """

    def __init__(self, manter: set[str]):
        self.manter = {_digitos(d) for d in manter}
        self.mapa: dict[str, str] = {}

    def _novo(self, doc: str) -> str:
        n = len([k for k in self.mapa if len(_digitos(k)) == len(_digitos(doc))]) + 1
        d = str(n % 10) * 1
        if len(_digitos(doc)) == 14:
            return f"{d*2}.{d*3}.{d*3}/0001-{d*2}"
        return f"{d*3}.{d*3}.{d*3}-{d*2}"

    def __call__(self, texto: str) -> str:
        def troca(m: re.Match) -> str:
            doc = m.group(0)
            if _digitos(doc) in self.manter:
                return doc
            if doc not in self.mapa:
                self.mapa[doc] = self._novo(doc)
            return self.mapa[doc]

        texto = CNPJ_RE.sub(troca, texto)
        texto = CPF_RE.sub(troca, texto)

        # forma sem pontuação dos documentos já mapeados (cpfCnpj vs cpfCnpj_fmt)
        crus = {_digitos(k): _digitos(v) for k, v in self.mapa.items()}
        return SO_DIGITOS_RE.sub(lambda m: crus.get(m.group(0), m.group(0)), texto)


def enxugar(origem: Path, *, keep_response: list[str], keep_doc: list[str],
            mask_text: list[str], keep_text: list[str]) -> dict:
    registros = [json.loads(l) for l in origem.open(encoding="utf-8")]
    mascarar = Mascarador(set(keep_doc))

    # Nomes/e-mails/telefones de pessoas, coletados PELA CHAVE em todo o arquivo (inclusive
    # dentro dos corpos, que são strings JSON). Mascarar isso é obrigatório e automático:
    # depender de o operador lembrar de passar --mask-text era o que deixava nomes reais
    # passarem para o repositório.
    pessoais: set = set()
    for rec in registros:
        for campo in ("request_body", "response_body"):
            if rec.get(campo):
                try:
                    coletar_pessoais(json.loads(rec[campo]), pessoais)
                except (json.JSONDecodeError, TypeError):
                    pass
    preservar = set(keep_text)
    # os mais longos primeiro: evita que "MARCELO" seja trocado antes de "MARCELO MENDES"
    pessoais = sorted(
        (p for p in pessoais if p not in preservar and _mascarar_pessoa(p)),
        key=len, reverse=True,
    )

    vistos: set[tuple] = set()
    saida: list[dict] = []
    for rec in registros:
        corpo = rec.get("request_body")
        if not corpo:
            continue  # sem corpo não vira template
        chave = (rec["method"], rec["url"].split("?")[0], corpo)
        if chave in vistos:
            continue
        vistos.add(chave)

        resposta = rec.get("response_body")
        if resposta and not any(k in rec["url"] for k in keep_response):
            resposta = None

        novo = {
            "method": rec["method"],
            "url": rec["url"],
            "status": rec.get("status"),
            "request_body": corpo,
            "response_body": resposta,
        }
        texto = json.dumps(novo, ensure_ascii=False)
        for alvo in mask_text:
            texto = texto.replace(alvo, "ANONIMIZADO")
        for n, alvo in enumerate(pessoais, 1):
            texto = _padrao_flexivel(alvo).sub(f"ANONIMIZADO {n}", texto)
        saida.append(json.loads(mascarar(texto)))

    destino = origem
    backup = origem.with_suffix(origem.suffix + ".orig")
    if not backup.exists():
        shutil.copy2(origem, backup)
    with destino.open("w", encoding="utf-8") as fh:
        for rec in saida:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    return {
        "esperados": set(keep_doc) | set(keep_text) | set(mascarar.mapa.values()),
        "mascarados": pessoais,
        "antes": len(registros),
        "depois": len(saida),
        "bytes_antes": backup.stat().st_size,
        "bytes_depois": destino.stat().st_size,
        "docs_mascarados": len(mascarar.mapa),
        "pessoais_mascarados": len(pessoais),
        "backup": backup,
    }


def residual(path: Path, esperados: set | None = None,
             mascarados: list | None = None) -> dict:
    """Re-escaneia o arquivo JÁ enxuto atrás do que não deveria ter sobrado.

    Checar só CPF/CNPJ dava um falso "está limpo": os nomes das pessoas continuavam no
    arquivo, vindos das respostas de `advogado/listAll` e `pessoa/fisica/listAll`.
    """
    texto = path.read_text(encoding="utf-8")
    nomes: set = set()
    for linha in texto.splitlines():
        try:
            coletar_pessoais(json.loads(linha), nomes)
        except json.JSONDecodeError:
            continue
    for campo in ("request_body", "response_body"):
        for linha in texto.splitlines():
            try:
                rec = json.loads(linha)
                if rec.get(campo):
                    coletar_pessoais(json.loads(rec[campo]), nomes)
            except (json.JSONDecodeError, TypeError):
                continue
    esperados = esperados or set()
    achado = {
        "cnpjs": sorted(set(CNPJ_RE.findall(texto))),
        "cpfs": sorted(set(CPF_RE.findall(texto))),
        "emails": sorted(set(EMAIL_RE.findall(texto))),
        # mesmo critério da substituição: valor de uma palavra só (nº de contrato, sigla,
        # cidade) não é nome de pessoa e não deve virar alarme
        "nomes": sorted(
            n for n in nomes if not n.startswith("ANONIMIZADO") and _mascarar_pessoa(n)
        ),
    }
    # o que sobrou por decisão explícita (pseudônimos, --keep-doc, --keep-text) não é
    # resíduo; só o inesperado merece alerta
    achado["inesperado"] = sorted(
        v for grupo in achado.values() for v in grupo if v not in esperados
    )
    # sobras dos nomes que DEVERIAM ter sido mascarados, agora procuradas em TEXTO LIVRE
    # (descricao, objeto…) com a mesma tolerância a hífen/travessão da substituição
    sobras = [m for m in (mascarados or []) if _padrao_flexivel(m).search(texto)]
    achado["sobras"] = sorted(sobras)
    achado["inesperado"] += sobras
    return achado


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("trace", type=Path, help="arquivo .jsonl a enxugar (sobrescrito; gera .orig)")
    p.add_argument("--keep-response", action="append", default=[],
                   help="trecho de URL cujas RESPOSTAS devem ser preservadas (repetível)")
    p.add_argument("--keep-doc", action="append", default=[],
                   help="CPF/CNPJ institucional a NÃO mascarar (repetível)")
    p.add_argument("--mask-text", action="append", default=[],
                   help="texto livre extra a substituir (repetível)")
    p.add_argument("--keep-text", action="append", default=[],
                   help="texto institucional a NÃO mascarar, ex.: o nome da entidade (repetível)")
    args = p.parse_args(argv)

    r = enxugar(args.trace, keep_response=args.keep_response, keep_doc=args.keep_doc,
                mask_text=args.mask_text, keep_text=args.keep_text)
    print(f"{args.trace}")
    print(f"  registros: {r['antes']} → {r['depois']}")
    print(f"  tamanho:   {r['bytes_antes']/1e6:.2f} MB → {r['bytes_depois']/1e6:.2f} MB")
    print(f"  documentos mascarados: {r['docs_mascarados']}")
    print(f"  nomes/contatos mascarados: {r['pessoais_mascarados']}")
    print(f"  backup do original em: {r['backup']}")
    res = residual(args.trace, r["esperados"], r["mascarados"])
    print("  restam no arquivo:")
    for k in ("cnpjs", "cpfs", "emails", "nomes"):
        print(f"    {k}: {res[k] or '—'}")
    if res["inesperado"]:
        print(f"  ⚠ NÃO previsto (revise antes de versionar): {res['inesperado']}")
    else:
        print("  ✓ só pseudônimos e o que foi preservado por --keep-doc/--keep-text")


if __name__ == "__main__":
    main()
