"""Extração dos documentos de habilitação (pasta CNDs) de cada INEX.

Cada PDF da pasta vira UMA linha de "Habilitações de documentos" do credor no
e-Publica (Cadastro Multifinalitário → Credor/Fornecedor → Dados Complementares).
A tela tem quatro campos — Documento (o código), Número, Emissão e Validade — e
**não anexa arquivo**: o PDF é só a FONTE dos três valores, não sobe para o sistema.

De-para: o código do documento vem no nome do arquivo ("90349 CND Federal (221226).pdf"
→ documento 90349). O código pode não estar no começo — as remessas trazem prefixo de
município ("ITJ - 90375 …", "BC-90375 …") —, então ele é procurado em qualquer posição,
cercado por não-dígitos.

Cada emissor tem seu layout, e o mesmo código muda de forma entre cidades/estados. Por
isso cada extrator tenta N padrões em ordem e o primeiro que casar vence. As buscas
rodam sobre o texto SEM ESPAÇO NENHUM (`_espremer`): a CND estadual de SC sai do
pdfplumber com as palavras coladas ("Datadeemissão:"), e espremer os dois lados faz o
mesmo padrão servir para os dois casos.

PDF digitalizado (só imagem, sem camada de texto) não tem o que extrair — devolve
`erro="não é possível ler o texto, documento digitalizado"` para o passo pular e
avisar no log.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import pdfplumber

# Códigos do catálogo `documentohabilitacao` do e-Publica. São os mesmos
# DOCUMENTOS_EXIGIDOS do Passo 2 (src/create_processo.py) — o catálogo é um só.
DOCUMENTOS = {
    "90343": "CONTRATO SOCIAL",
    "90344": "PROVA DE INSCRIÇÃO NO CADASTRO GERAL DE CONTRIBUINTES - CNPJ",
    "90349": "CERTIDÃO CONJUNTA NEGATIVA - TRIBUTOS FEDERAIS E DÍVIDA ATIVA DA UNIÃO",
    "90375": "CERTIDÃO NEGATIVA DE DÉBITOS MUNICIPAIS",
    "90376": "CERTIDÃO NEGATIVA DE DÉBITOS ESTADUAIS",
    "90377": "CERTIFICADO DE REGULARIDADE DO FGTS",
    "90400": "CERTIDÃO NEGATIVA DE DÉBITOS TRABALHISTAS",
    "90580": "CERTIDÃO DE FALÊNCIA",
}

# Documentos pessoais, quase sempre imagem: por ora só entram no log (existe/não
# existe na pasta), sem extração nem cadastro.
SO_RELATA = ("90343", "90580")

DATA = r"(\d{2}/\d{2}/\d{4})"

MESES = {
    "janeiro": "01", "fevereiro": "02", "março": "03", "abril": "04",
    "maio": "05", "junho": "06", "julho": "07", "agosto": "08",
    "setembro": "09", "outubro": "10", "novembro": "11", "dezembro": "12",
}


def _data_por_extenso(texto: str) -> str | None:
    """'Peabiru, 14 de julho de 2026.' → '14/07/2026'. Fallback para prefeituras que só
    datam a certidão por extenso, sem rótulo 'emissão' nenhum. Roda sobre o texto ORIGINAL
    (com espaço), não o espremido — a vírgula/espaço em volta de 'de' é o que ancora o mês."""
    m = re.search(r"(\d{1,2})\s*de\s*([a-zç]+)\s*de\s*(\d{4})", texto, re.I)
    if not m:
        return None
    mes = MESES.get(m[2].lower())
    return f"{int(m[1]):02d}/{mes}/{m[3]}" if mes else None


@dataclass
class Habilitacao:
    """Uma linha da grid de habilitações. `erro` preenchido = não dá para cadastrar."""
    codigo: str
    arquivo: Path | None = None
    numero: str | None = None
    emissao: str | None = None
    validade: str | None = None
    erro: str | None = None
    aviso: str | None = None
    documento: str | None = None   # CPF/CNPJ do titular, lido do próprio PDF

    @property
    def ok(self) -> bool:
        return not self.erro and bool(self.numero and self.emissao)


# ---------------------------------------------------------------------------
# Leitura do PDF
# ---------------------------------------------------------------------------

def _texto(path: Path) -> str:
    with pdfplumber.open(path) as pdf:
        return "\n".join((p.extract_text() or "") for p in pdf.pages)


def _espremer(texto: str) -> str:
    """Tira TODO espaço em branco. Os padrões são escritos nessa forma, então casam
    tanto o layout normal ('Data de emissão: 25/06/2026') quanto o colado que o
    pdfplumber devolve para a CND estadual de SC ('Datadeemissão:25/06/2026')."""
    return re.sub(r"\s+", "", texto)


def _primeiro(padroes: list[str], alvo: str) -> tuple[str, ...] | None:
    for p in padroes:
        m = re.search(p, alvo, re.I)
        if m:
            return m.groups()
    return None


def mais_um_ano(valor: str) -> str:
    """'29/05/2025' → '29/05/2026' (29/02 cai em 28/02). Igual ao de src/session.py,
    repetido aqui para este módulo não depender da sessão/runner."""
    from datetime import datetime
    d = datetime.strptime(valor, "%d/%m/%Y").date()
    try:
        return d.replace(year=d.year + 1).strftime("%d/%m/%Y")
    except ValueError:
        return d.replace(year=d.year + 1, day=28).strftime("%d/%m/%Y")


# ---------------------------------------------------------------------------
# Um extrator por código
# ---------------------------------------------------------------------------

def _cnpj_cartao(_t: str, s: str) -> Habilitacao:
    """90344 — Comprovante de Inscrição no CNPJ (Receita Federal).
    Número = o próprio CNPJ; validade = emissão + 1 ano (o cartão não vence)."""
    emissao = _primeiro([rf"Emitidonodia{DATA}"], s)
    cnpj = re.search(r"\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}", s)
    if not emissao or not cnpj:
        return Habilitacao("90344", erro="não achei emissão e/ou CNPJ no cartão")
    return Habilitacao("90344", numero=cnpj.group(0), emissao=emissao[0],
                       validade=mais_um_ano(emissao[0]))


def _federal(_t: str, s: str) -> Habilitacao:
    """90349 — Certidão conjunta RFB/PGFN. Número = o código de controle."""
    emissao = _primeiro([rf"Emitidaàs[\d:]+dodia{DATA}", rf"Emitidaem:?{DATA}"], s)
    validade = _primeiro([rf"Válidaaté:?{DATA}"], s)
    numero = _primeiro([r"Códigodecontroledacertidão:([A-Z0-9]{4}(?:\.[A-Z0-9]{4}){3})"], s)
    if not (emissao and validade and numero):
        return Habilitacao("90349", erro="não achei emissão/validade/código de controle")
    return Habilitacao("90349", numero=numero[0], emissao=emissao[0], validade=validade[0])


def _municipal(t: str, s: str) -> Habilitacao:
    """90375 — CND municipal. Muda de prefeitura para prefeitura; layouts vistos:
    Balneário Camboriú e Mendes/RJ rotulados, Itajaí em tabela (rótulos numa linha e
    valores na seguinte, posicionais), e um genérico (Peabiru/PR, Belo Horizonte/MG)
    que busca cada campo separado em vez de um regex único por prefeitura: número =
    sequência que vem depois de "certidão"/"documento", emissão e validade por rótulo
    (emissão por extenso quando a prefeitura não rotula, tipo 'Peabiru, 14 de julho de
    2026.')."""
    # (a) e (b) — rotulados
    rotulado = [
        # Balneário Camboriú: "Número: 2024610483/2026" … "tem validade até 23/09/2026."
        rf"Número:([\w./-]+?)Datadeemissão:{DATA}",
        # Mendes/RJ: "Certidão Número: 36105/2026" "Emitida em: …" "Válida até: …"
        rf"CertidãoNúmero:([\w./-]+?)Emitidaem:{DATA}",
    ]
    achou = _primeiro(rotulado, s)
    if achou:
        validade = _primeiro([rf"validadeaté:?{DATA}", rf"Válidaaté:?{DATA}"], s)
        return Habilitacao("90375", numero=achou[0], emissao=achou[1],
                           validade=validade[0] if validade else None)

    # (c) Itajaí — tabular: a linha seguinte ao cabeçalho traz número, emissão e validade
    linhas = t.splitlines()
    for i, ln in enumerate(linhas[:-1]):
        if re.search(r"NÚMERO\s+CERTIDÃO", ln, re.I):
            m = re.match(rf"\s*(\S+)\s+{DATA}\s+{DATA}", linhas[i + 1])
            if m:
                return Habilitacao("90375", numero=m.group(1), emissao=m.group(2),
                                   validade=m.group(3))

    # (d) genérico — campo por campo, para prefeituras sem layout mapeado ainda
    numero = _primeiro([r"(?:CERTID[ÃA]O|DOCUMENTO)[^\d]{0,60}?N[º°O]:?(\d[\d./-]*)"], s)
    emissao = _primeiro([rf"EMISS[ÃA]O[^\d]{{0,15}}{DATA}"], s) or (_data_por_extenso(t),)
    validade = _primeiro([rf"(?:VALIDADE|PRAZO)[^\d]{{0,15}}{DATA}"], s)
    if numero and emissao[0]:
        return Habilitacao("90375", numero=numero[0], emissao=emissao[0],
                           validade=validade[0] if validade else None)

    return Habilitacao("90375", erro="layout municipal não reconhecido")


def _estadual(_t: str, s: str) -> Habilitacao:
    """90376 — CND estadual. SC e RJ têm rótulos diferentes."""
    numero = _primeiro([
        r"Númerodacertidão:(\d+)",                        # SC
        r"CERTIDÃODEREGULARIDADEFISCALNº(\d+)",           # RJ
    ], s)
    emissao = _primeiro([rf"Datadeemissão:{DATA}", rf"EMITIDAEM:{DATA}"], s)
    validade = _primeiro([rf"Validade\(.*?\):{DATA}", rf"VÁLIDAATÉ:{DATA}"], s)
    if not (numero and emissao and validade):
        return Habilitacao("90376", erro="layout estadual não reconhecido")
    return Habilitacao("90376", numero=numero[0], emissao=emissao[0], validade=validade[0])


def _fgts(_t: str, s: str) -> Habilitacao:
    """90377 — CRF do FGTS. 'Validade: <início> a <fim>' — a validade é o FIM."""
    numero = _primeiro([r"CertificaçãoNúmero:(\d+)"], s)
    emissao = _primeiro([rf"Informaçãoobtidaem{DATA}"], s)
    validade = _primeiro([rf"Validade:{DATA}a{DATA}"], s)
    if not (numero and emissao and validade):
        return Habilitacao("90377", erro="não achei certificação/emissão/validade")
    return Habilitacao("90377", numero=numero[0], emissao=emissao[0], validade=validade[1])


def _trabalhista(_t: str, s: str) -> Habilitacao:
    """90400 — CNDT. 'Validade: 22/12/2026 - 180 (cento e oitenta) dias…'"""
    numero = _primeiro([r"Certidãonº:(\d+/\d{4})"], s)
    emissao = _primeiro([rf"Expedição:{DATA}"], s)
    validade = _primeiro([rf"Validade:{DATA}"], s)
    if not (numero and emissao and validade):
        return Habilitacao("90400", erro="não achei certidão/expedição/validade")
    return Habilitacao("90400", numero=numero[0], emissao=emissao[0], validade=validade[0])


EXTRATORES = {
    "90344": _cnpj_cartao,
    "90349": _federal,
    "90375": _municipal,
    "90376": _estadual,
    "90377": _fgts,
    "90400": _trabalhista,
}


# ---------------------------------------------------------------------------
# Pasta → habilitações
# ---------------------------------------------------------------------------

def find_cnd_folder(inex_folder) -> Path | None:
    """A subpasta de CNDs do INEX: a que COMEÇA com 'CND'. O nome depois disso é livre
    ('CNDs', 'CNDs Fulano - Banda'). Prefixar a pasta ('AAA - CNDs …') a desativa, do
    mesmo jeito que 'BROKEN - ' desativa uma pasta de INEX."""
    for p in sorted(Path(inex_folder).iterdir()):
        if p.is_dir() and p.name.upper().startswith("CND"):
            return p
    return None


def find_by_code(folder: Path, code: str) -> Path | None:
    """O PDF do documento <code> na pasta. O código é procurado em QUALQUER posição do
    nome (cercado por não-dígitos), porque as remessas prefixam o município:
    '90375 …', 'ITJ - 90375 …' e 'BC-90375 …' são todos o mesmo documento."""
    padrao = re.compile(rf"(?<!\d){code}(?!\d)")
    achados = sorted(p for p in folder.glob("*.pdf") if padrao.search(p.name))
    return achados[0] if achados else None


def raiz_cnpj(documento: str | None) -> str | None:
    """Os 8 primeiros dígitos do CNPJ (ou os 11 do CPF).

    Comparar pela RAIZ, e não pelo documento inteiro, é o que funciona em todos os
    layouts: a CND estadual do RJ imprime só 'CPF/RAIZ DO CNPJ: 55.650.538', sem a
    ordem nem o dígito. A raiz já identifica o titular."""
    d = re.sub(r"\D", "", documento or "")
    if len(d) >= 14:
        return d[:8]
    return d or None


def documento_do_pdf(texto_espremido: str) -> str | None:
    """CPF/CNPJ do titular da certidão, como aparece no PDF. Serve para conferir que o
    documento é REALMENTE do credor do INEX — pasta com PDF de outro fornecedor é erro
    silencioso e caro: cadastra certidão alheia no credor certo."""
    m = re.search(r"\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}", texto_espremido)
    if m:
        return m.group(0)
    m = re.search(r"\d{3}\.\d{3}\.\d{3}-\d{2}", texto_espremido)
    if m:
        return m.group(0)
    # último recurso: a raiz solta ('CPF/RAIZ DO CNPJ: 55.650.538')
    m = re.search(r"RAIZDOCNPJ:?(\d{2}\.\d{3}\.\d{3})", texto_espremido, re.I)
    return m.group(1) if m else None


def titular_da_pasta(habilitacoes) -> str | None:
    """O CPF/CNPJ que as certidões da pasta apontam — o dono delas.

    É ESTE o credor do passo de Fornecedor: as certidões são o insumo, então o cadastro
    é de quem elas são. Tirar o credor do PDF do INEX e os documentos da pasta é o que
    fez, em 2026-08-22, a CNDT de um fornecedor ir parar no cadastro de outro.

    Devolve o documento COMPLETO (o `importar/` precisa dos 14 dígitos), preferindo-o à
    raiz solta que a CND estadual do RJ imprime. Estoura se a pasta mistura titulares.
    """
    docs = [h.documento for h in habilitacoes if getattr(h, "documento", None)]
    if not docs:
        return None
    raizes = {raiz_cnpj(d) for d in docs}
    if len(raizes) > 1:
        raise RuntimeError(
            f"a pasta CNDs mistura titulares diferentes: {', '.join(sorted(set(docs)))}"
        )
    completos = [d for d in docs if len(re.sub(r"\D", "", d)) >= 11]
    return completos[0] if completos else docs[0]


def validade_do_nome(path: Path) -> str | None:
    """A validade que vem no parêntese do nome ('… (221226).pdf' → '22/12/2026').

    Quem monta a pasta escreve essa data à mão a partir do documento, então ela é uma
    segunda leitura independente da mesma informação — serve de conferência do que o
    extrator tirou do PDF. Ausente na maioria dos nomes; aí não há o que conferir."""
    m = re.search(r"\((\d{2})(\d{2})(\d{2})\)", path.name)
    return f"{m[1]}/{m[2]}/20{m[3]}" if m else None


def extrair(code: str, path: Path) -> Habilitacao:
    """Lê o PDF e devolve a habilitação do código, ou com `erro` preenchido."""
    try:
        t = _texto(path)
    except Exception as e:  # noqa: BLE001 — PDF corrompido/protegido
        return Habilitacao(code, arquivo=path, erro=f"falha ao abrir o PDF: {e}")
    if not t.strip():
        return Habilitacao(code, arquivo=path, erro="não é possível ler o texto, documento digitalizado")
    s = _espremer(t)
    h = EXTRATORES[code](t, s)
    h.arquivo = path
    h.documento = documento_do_pdf(s)
    # Divergir do nome não invalida a extração (o nome é que costuma estar errado),
    # mas é sinal de PDF trocado de pasta — então avisa em vez de falhar calado.
    do_nome = validade_do_nome(path)
    if h.ok and do_nome and h.validade and h.validade != do_nome:
        h.aviso = f"validade {h.validade} difere de {do_nome}, do nome do arquivo"
    return h


def ler_cnds(inex_folder) -> tuple[list[Habilitacao], list[Habilitacao]]:
    """(habilitações, apenas_relatadas) da pasta CNDs de um INEX.

    A primeira lista é o que vai para o e-Publica (só as que extraíram tudo entram;
    as com `erro` ficam para o log). A segunda são os códigos de SO_RELATA — o passo
    não os cadastra, só diz se o arquivo está ou não na pasta.
    """
    pasta = find_cnd_folder(inex_folder)
    if pasta is None:
        raise RuntimeError(f"nenhuma pasta 'CND*' em {inex_folder}")

    habs = []
    for code in EXTRATORES:
        path = find_by_code(pasta, code)
        if path is None:
            habs.append(Habilitacao(code, erro="nenhum PDF com esse código na pasta"))
            continue
        habs.append(extrair(code, path))

    relata = [
        Habilitacao(code, arquivo=find_by_code(pasta, code),
                    erro=None if find_by_code(pasta, code) else "ausente na pasta")
        for code in SO_RELATA
    ]
    return habs, relata
