"""
Abilio – extractor for Processo de Inexigibilidade de Licitação (INEX) PDFs.

Reads INEX/solicitacoes/<pasta>/INEX *-* - EDITAL *.pdf and extracts the
structured data needed to register each INEX in e-Publica:

  numero_inex   ex.: 012/2026
  edital        ex.: 013/2026
  objeto        texto do OBJETO
  itens         tabela central (subcategoria, qtd, modalidade, valor_unit, valor_total)
  valor_total   valor do contrato, ex.: R$ 122.000,00
  valor_extenso ex.: cento e vinte e dois mil reais
  contratado    ex.: GRAZIELA PEREIRA MAFRA
  documento     CNPJ (ou CPF) do contratado
  justificativa texto da JUSTIFICATIVA

Imported by future Playwright automation that registers each INEX into e-Publica.
Run as a script to print all extractions:

  uv run python extract_inex.py            # resumo de todos
  uv run python extract_inex.py --show     # inclui textos longos e a tabela
  uv run python extract_inex.py <arquivo.pdf>
"""

import re
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pdfplumber
from pypdf import PdfReader

SOLICITACOES = Path("INEX/solicitacoes")


# ---------------------------------------------------------------------------
# Compiled regex patterns
# ---------------------------------------------------------------------------

NUMERO_RE = re.compile(
    r'INEXIGIBILIDADE\s+DE\s+LICITA[ÇC][ÃA]O\s+N[º°o]\s*(\d{1,4}/\d{4})', re.I
)
EDITAL_RE = re.compile(r'Edital\s+n[º°o]\s*(\d{1,4}/\d{4})', re.I)
OBJETO_RE = re.compile(r'OBJETO:\s*(.*?)\n\s*Qtd\.', re.S | re.I)
VALOR_RE = re.compile(
    r'VALOR\s+TOTAL\s+DO\s+CONTRATO:\s*R\$\s*([\d.]+,\d{2})\s*\(([^)]*)\)', re.I
)
CONTRATADO_RE = re.compile(r'CONTRA[DT]ADO\(A\):\s*(.+)', re.I)
CNPJ_RE = re.compile(r'\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}')
CPF_RE = re.compile(r'\d{3}\.\d{3}\.\d{3}-\d{2}')
JUSTIFICATIVA_RE = re.compile(
    r'JUSTIFICATIVA:\s*(.*?)\n\s*Itaja[íi]\s+SC,', re.S | re.I
)

# Linha da tabela com (eventual) subcategoria + qtd + modalidade + 2 valores.
# .+ é guloso, então a quantidade casa com o ÚLTIMO inteiro antes da modalidade
# (resolve subcategorias que contêm números, ex.: "(30 a 45 minutos)").
ITEM_FULL_RE = re.compile(
    r'^(.+)\s+(\d+)\s+([^\d]+?)\s+([\d.]+,\d{2})\s+([\d.]+,\d{2})\s*$'
)
# Linha sem subcategoria (subcategoria veio na(s) linha(s) anterior(es)).
ITEM_BARE_RE = re.compile(
    r'^(\d+)\s+([^\d]+?)\s+([\d.]+,\d{2})\s+([\d.]+,\d{2})\s*$'
)

CONTRATADO_SUFFIX_RE = re.compile(r'\s*-\s*(MEI|ME|EPP)\s*$', re.I)

# Contrato (Passo 5 — Contratação). O CNPJ do CONTRATADO é extraído pela
# estrutura do documento: fica no trecho "CONTRATANTE, e <nome> ... CNPJ <doc>
# ... denominada CONTRATAD[AO]". O da FCI vem ANTES de "CONTRATANTE", então não
# entra nesse trecho — nada de CNPJ hardcoded.
CONTRATO_NUM_RE = re.compile(r'CONTRATO\s*N[º°o]?\s*(\d{1,4}/\d{4})', re.I)


# ---------------------------------------------------------------------------
# Text extraction and normalization
# ---------------------------------------------------------------------------

def load_pdf(path: Path) -> tuple[str, list]:
    """Retorna (texto cru NFC sem nbsp, tabelas extraídas por célula via grade)."""
    pages: list[str] = []
    tables: list = []
    with pdfplumber.open(path) as pdf:
        for i, page in enumerate(pdf.pages):
            try:
                raw = page.extract_text(x_tolerance=3, y_tolerance=3)
                if raw:
                    pages.append(raw)
                tables.extend(page.extract_tables() or [])
            except Exception as exc:
                print(f"  [WARN] page {i} error in {path.name}: {exc}", file=sys.stderr)
    text = "\n".join(pages)
    text = unicodedata.normalize("NFC", text)
    text = text.replace("\xa0", " ").replace("\t", " ")
    text = re.sub(r'[ ]{2,}', ' ', text)
    return text, tables


def join_lines(block: str) -> str:
    """Colapsa quebras de linha de um parágrafo em espaços."""
    return re.sub(r'\s*\n\s*', ' ', block).strip()


# ---------------------------------------------------------------------------
# Field extractors
# ---------------------------------------------------------------------------

def extract_numero(text: str) -> str | None:
    m = NUMERO_RE.search(text)
    return m.group(1) if m else None


def extract_edital(text: str) -> str | None:
    m = EDITAL_RE.search(text)
    return m.group(1) if m else None


def extract_objeto(text: str) -> str | None:
    m = OBJETO_RE.search(text)
    return join_lines(m.group(1)) if m else None


def extract_valor(text: str) -> tuple[str | None, str | None]:
    m = VALOR_RE.search(text)
    if not m:
        return None, None
    return f"R$ {m.group(1)}", m.group(2).strip()


def extract_contratado(text: str) -> str | None:
    m = CONTRATADO_RE.search(text)
    if not m:
        return None
    nome = m.group(1).strip()
    return CONTRATADO_SUFFIX_RE.sub("", nome).strip()


def extract_documento(text: str) -> str | None:
    block = text
    m = re.search(rf'CNPJ\s+n[º°o]\s*({CNPJ_RE.pattern})', block, re.I)
    if m:
        return m.group(1)
    m = re.search(rf'CPF\s+n[º°o]\s*({CPF_RE.pattern})', block, re.I)
    if m:
        return m.group(1)
    m = CNPJ_RE.search(block) or CPF_RE.search(block)
    return m.group(0) if m else None


def extract_justificativa(text: str) -> str | None:
    m = JUSTIFICATIVA_RE.search(text)
    if not m:
        # fallback: do JUSTIFICATIVA até o fim
        m = re.search(r'JUSTIFICATIVA:\s*(.*)', text, re.S | re.I)
        if not m:
            return None
    return join_lines(m.group(1))


def extract_itens_tables(tables: list) -> list[dict]:
    """Extrai a tabela central pela grade do PDF (método primário).

    Cada linha da grade contém um item completo — inclusive subcategorias
    quebradas em 2-3 linhas, que o pdfplumber mantém juntas na mesma célula
    ('...integrantes\\n(adulto)'). Junta as células de cada linha e aplica o
    mesmo regex ancorado à direita do parser por linha, então a quebra de linha
    nunca separa o item: ela fica sempre contida na linha da grade — sem
    depender de heurística de parênteses."""
    for table in tables or []:
        # confirma que é a tabela de itens (tem o cabeçalho Subcategoria/Modalidade)
        is_items = False
        for row in table:
            low = " ".join((c or "") for c in row).lower()
            if "subcategoria" in low and "modalidade" in low:
                is_items = True
                break
        if not is_items:
            continue

        itens: list[dict] = []
        for row in table:
            line = " ".join((c or "").replace("\n", " ") for c in row if c)
            line = re.sub(r'\s+', ' ', line).strip()
            m = ITEM_FULL_RE.match(line)
            if not m:
                continue  # cabeçalho, linha em branco ou rodapé
            itens.append({
                "subcategoria": m.group(1).strip(),
                "quantidade": m.group(2),
                "modalidade": m.group(3).strip(),
                "valor_unit": f"R$ {m.group(4)}",
                "valor_total": f"R$ {m.group(5)}",
            })
        if itens:
            return itens
    return []


def extract_itens(text: str, tables: list | None = None) -> list[dict]:
    """Tabela central: tenta a extração por células (grade) e cai para o parser
    por linha quando a grade não é reconhecida."""
    itens = extract_itens_tables(tables or [])
    if itens:
        return itens
    return extract_itens_lines(text)


def extract_itens_lines(text: str) -> list[dict]:
    """Fallback por linha: remonta subcategorias quebradas em várias linhas."""
    lines = text.splitlines()

    # delimita a região da tabela
    start = end = None
    for i, line in enumerate(lines):
        if start is None and re.search(r'Prevista\s+Unit[áa]rio', line, re.I):
            start = i + 1
        elif start is not None and re.search(r'VALOR\s+TOTAL\s+DO\s+CONTRATO', line, re.I):
            end = i
            break
    if start is None:
        return []
    if end is None:
        end = len(lines)

    itens: list[dict] = []
    pending: list[str] = []  # subcategoria acumulada de linhas anteriores

    for line in lines[start:end]:
        stripped = line.strip()
        if not stripped:
            continue

        m = ITEM_FULL_RE.match(stripped)
        if m:
            sub = " ".join(pending + [m.group(1).strip()]).strip()
            itens.append({
                "subcategoria": sub,
                "quantidade": m.group(2),
                "modalidade": m.group(3).strip(),
                "valor_unit": f"R$ {m.group(4)}",
                "valor_total": f"R$ {m.group(5)}",
            })
            pending = []
            continue

        m = ITEM_BARE_RE.match(stripped)
        if m:
            sub = " ".join(pending).strip()
            itens.append({
                "subcategoria": sub,
                "quantidade": m.group(1),
                "modalidade": m.group(2).strip(),
                "valor_unit": f"R$ {m.group(3)}",
                "valor_total": f"R$ {m.group(4)}",
            })
            pending = []
            continue

        # linha não-numérica: continuação entre parênteses pertence ao item anterior;
        # caso contrário, é prefixo da subcategoria do próximo item.
        if stripped.startswith("(") and itens:
            itens[-1]["subcategoria"] = (itens[-1]["subcategoria"] + " " + stripped).strip()
        else:
            pending.append(stripped)

    return itens


# ---------------------------------------------------------------------------
# Per-document processing
# ---------------------------------------------------------------------------

def process_pdf(path: Path) -> dict:
    errors: list[str] = []
    result = {
        "filename": path.name,
        "pdf_path": str(path),
        "folder": str(path.parent),
        "numero_inex": None,
        "edital": None,
        "objeto": None,
        "contratado": None,
        "documento": None,
        "valor_total": None,
        "valor_extenso": None,
        "itens": [],
        "justificativa": None,
        "emissao": None,
        "extraction_errors": errors,
    }

    try:
        text, tables = load_pdf(path)
    except Exception as exc:
        errors.append(f"PDF open failed: {exc}")
        return result

    if not text.strip():
        errors.append("No text extracted — PDF may be image-only or encrypted")
        return result

    result["numero_inex"] = extract_numero(text)
    if result["numero_inex"] is None:
        errors.append("numero_inex: no match for 'INEXIGIBILIDADE DE LICITAÇÃO Nº'")

    result["edital"] = extract_edital(text)
    if result["edital"] is None:
        errors.append("edital: no match for 'Edital nº'")

    result["objeto"] = extract_objeto(text)
    if result["objeto"] is None:
        errors.append("objeto: no match for 'OBJETO:'")

    result["contratado"] = extract_contratado(text)
    if result["contratado"] is None:
        errors.append("contratado: no match for 'CONTRA(D/T)ADO(A):'")

    result["documento"] = extract_documento(text)
    if result["documento"] is None:
        errors.append("documento: no CNPJ/CPF found")

    result["valor_total"], result["valor_extenso"] = extract_valor(text)
    if result["valor_total"] is None:
        errors.append("valor_total: no match for 'VALOR TOTAL DO CONTRATO:'")

    result["itens"] = extract_itens(text, tables)
    if not result["itens"]:
        errors.append("itens: nenhuma linha de tabela reconhecida")

    result["justificativa"] = extract_justificativa(text)

    # Data de emissão: o selo gov.br manda; sem selo, cai no fecho "Itajaí SC, 13 de
    # julho de 2026". Opcional — o src/session.py::get_data_inex aceita a data digitada
    # ou a do info.toml.
    result["emissao"] = extract_data_selo(path) or extract_data_extenso(text)
    if result["justificativa"] is None:
        errors.append("justificativa: no match for 'JUSTIFICATIVA:'")

    return result


# ---------------------------------------------------------------------------
# Contrato (Passo 5 — Contratação)
# ---------------------------------------------------------------------------

_MESES = {
    "janeiro": 1, "fevereiro": 2, "março": 3, "marco": 3, "abril": 4, "maio": 5,
    "junho": 6, "julho": 7, "agosto": 8, "setembro": 9, "outubro": 10,
    "novembro": 11, "dezembro": 12,
}

# Fecho dos documentos: "Itajaí SC, 13 de julho de 2026" (INEX) e
# "Itajaí (SC), 2 de junho de 2026." (contrato).
DATA_EXTENSO_RE = re.compile(
    r'Itaja[íi]\s*[/(]?\s*SC\s*[)]?\s*,\s*(\d{1,2})\s+de\s+([a-zçã]+)\s+de\s+(\d{4})', re.I
)


def extract_data_extenso(text: str) -> str | None:
    """Data por extenso do FECHO do documento → 'dd/mm/aaaa'.

    Usa a ÚLTIMA ocorrência: o nome da cidade aparece várias vezes no corpo
    (endereço, foro, "editais promovidos pelo município de Itajaí"), mas a data de
    assinatura está no fecho, depois do "E, por estarem assim justas e contratadas".
    """
    ultimo = None
    for m in DATA_EXTENSO_RE.finditer(text):
        ultimo = m
    if not ultimo:
        return None
    dia, mes_nome, ano = ultimo.groups()
    mes = _MESES.get(mes_nome.lower())
    if not mes:
        return None
    return f"{int(dia):02d}/{mes:02d}/{ano}"


# Instante da assinatura no PDF: "D:20260621133730-03'00'" (o fuso é opcional).
DATA_SELO_RE = re.compile(
    r"D:(\d{14})(?:(Z|[+-])(\d{2})'?(\d{2})'?)?"
)


def _parse_selo(valor: str) -> datetime | None:
    """`/M` do dicionário de assinatura → datetime ciente do fuso (UTC quando ausente)."""
    m = DATA_SELO_RE.match(str(valor).strip())
    if not m:
        return None
    try:
        base = datetime.strptime(m.group(1), "%Y%m%d%H%M%S")
    except ValueError:
        return None
    sinal, hh, mm = m.group(2), m.group(3), m.group(4)
    if sinal in (None, "Z"):
        return base.replace(tzinfo=timezone.utc)
    delta = timedelta(hours=int(hh), minutes=int(mm))
    return base.replace(tzinfo=timezone(-delta if sinal == "-" else delta))


def extract_data_selo(path: Path) -> str | None:
    """Data do selo gov.br → 'dd/mm/aaaa' (None se o PDF não for assinado).

    O carimbo VISÍVEL do gov.br é imagem — o pdfplumber não enxerga nada dele. Mas o
    gov.br também assina o PDF de verdade, e o instante fica no campo `/M` do dicionário
    `/Sig`, no formato "D:YYYYMMDDHHMMSS±HH'MM'". Ler dali é imune a OCR, a mudança de
    layout do selo e a recorte da imagem.

    Um documento pode ter VÁRIOS selos — o contrato costuma trazer o do fornecedor e,
    dias depois, a contra-assinatura da FCI. Vale a MAIS RECENTE: só a partir dela o
    documento está assinado por todas as partes. A comparação é por instante (o fuso
    entra na conta), não pelo texto cru.

    Nunca levanta: PDF sem assinatura, criptografado ou corrompido devolve None e quem
    chama cai no fecho por extenso (ver extract_data_extenso).
    """
    try:
        campos = PdfReader(path).get_fields() or {}
    except Exception:  # noqa: BLE001 — pypdf levanta de tudo em PDF malformado
        return None

    selos = []
    for campo in campos.values():
        if not hasattr(campo, "get") or campo.get("/FT") != "/Sig":
            continue
        assinatura = campo.get("/V")
        if not hasattr(assinatura, "get") or not assinatura.get("/M"):
            continue
        quando = _parse_selo(assinatura["/M"])
        if quando:
            selos.append(quando)

    return max(selos).strftime("%d/%m/%Y") if selos else None


def extract_contrato_numero(text: str) -> str | None:
    """Número do contrato, ex.: 'CONTRATO Nº 054/2026' → '054/2026'."""
    m = CONTRATO_NUM_RE.search(text)
    return m.group(1) if m else None


def extract_contrato_documento(text: str) -> str | None:
    """CNPJ/CPF do CONTRATADO, pela ESTRUTURA do contrato — sem documento hardcoded.

    A FCI é a CONTRATANTE (1ª parte) e o credor é a CONTRATADA (2ª parte). O corte é
    o FIM da qualificação da contratante — 'doravante denominada … CONTRATANTE.' —,
    não o começo dela: o primeiro CNPJ que aparece DEPOIS desse fecho é o do
    contratado. Ancorar no começo ('CONTRATANTE … CONTRATADO') pegava o CNPJ da
    própria FCI nos contratos que rotulam as partes com 'CONTRATANTE:' / 'CONTRATADO(A):'.

    Se o fecho não existir, cai para o trecho entre CONTRATANTE e CONTRATAD[AO].
    """
    fecho = re.search(r'denominad[oa][^.]{0,40}?CONTRATANTE\s*\.', text, re.I)
    if fecho:
        resto = text[fecho.end():]
        m = CNPJ_RE.search(resto) or CPF_RE.search(resto)
        if m:
            return m.group(0)
    seg = re.search(r'CONTRATANTE\b(.*?)\bCONTRATAD[AO]\b', text, re.S | re.I)
    if not seg:
        return None
    m = CNPJ_RE.search(seg.group(1)) or CPF_RE.search(seg.group(1))
    return m.group(0) if m else None


def process_contrato(path: Path) -> dict:
    """Extrai do PDF do CONTRATO (CONTRATO*.pdf na pasta do INEX): `numero`
    ('NNN/YYYY') e `documento` (CNPJ/CPF do CONTRATADO)."""
    errors: list[str] = []
    result = {
        "filename": path.name,
        "pdf_path": str(path),
        "folder": str(path.parent),
        "numero": None,
        "documento": None,
        "assinatura": None,
        "extraction_errors": errors,
    }
    try:
        text, _ = load_pdf(path)
    except Exception as exc:
        errors.append(f"PDF open failed: {exc}")
        return result
    if not text.strip():
        errors.append("No text extracted — PDF may be image-only or encrypted")
        return result

    result["numero"] = extract_contrato_numero(text)
    if result["numero"] is None:
        errors.append("numero: no match for 'CONTRATO Nº NNN/YYYY'")

    result["documento"] = extract_contrato_documento(text)

    # Data de assinatura: o selo gov.br MAIS RECENTE (o contrato costuma ter dois — o do
    # fornecedor e a contra-assinatura da FCI, dias depois; só a segunda fecha o
    # contrato). Sem selo, cai no fecho "Itajaí (SC), 2 de junho de 2026." — que é a data
    # de REDAÇÃO e pode ser anterior à assinatura de fato. É opcional: quem consome
    # (src/session.py::get_data_contrato) aceita a data digitada no lugar.
    result["assinatura"] = extract_data_selo(path) or extract_data_extenso(text)
    if result["documento"] is None:
        errors.append("documento: no CNPJ/CPF (contratado) found")

    return result


CONTRATO_CODE = "03.01"  # código do texto do contrato (Passo 5)


def find_by_code(folder: Path, code: str) -> Path | None:
    """Acha o PDF de um texto pelo código no início do nome.

    Convenção do projeto: todo anexo é nomeado com o código do texto na frente
    ('02.09 TERMO DE REFERENCIA (TR).pdf' → texto 02.09). É o de-para inteiro:
    o código manda, o resto do nome é livre.
    """
    matches = sorted(Path(folder).glob(f"{code} *.pdf"))
    return matches[0] if matches else None


def find_contrato_pdf(folder: Path) -> Path | None:
    """Acha o PDF do contrato ('03.01 *.pdf') na pasta do INEX."""
    return find_by_code(Path(folder), CONTRATO_CODE)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def find_inex_pdfs() -> list[Path]:
    pdfs: list[Path] = []
    if not SOLICITACOES.exists():
        return pdfs
    for folder in sorted(SOLICITACOES.iterdir()):
        # Só pastas de INEX entram: as auxiliares (DOCs …, PARECERISTAS, CORRIGIR) ficam
        # de fora, e prefixar uma pasta — 'BROKEN - INEX 043-2026 …' — a tira de todas as
        # execuções sem precisar apagar nada. Para reativar, é só remover o prefixo.
        if not folder.is_dir() or not folder.name.upper().startswith("INEX"):
            continue
        matches = sorted(folder.glob("INEX*EDITAL*.pdf"))
        if matches:
            pdfs.append(matches[0])
    return pdfs


def main() -> None:
    show = "--show" in sys.argv
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    paths = [Path(a) for a in args] if args else find_inex_pdfs()

    if not paths:
        print("No INEX PDF files found in INEX/solicitacoes/.")
        return

    print()
    for path in paths:
        if not path.exists():
            print(f"FILE NOT FOUND: {path}")
            print('-' * 80)
            continue

        r = process_pdf(path)
        print(f"FILENAME:      {r['filename']}")
        print(f"NUMERO INEX:   {r['numero_inex']}")
        print(f"EDITAL:        {r['edital']}")
        print(f"CONTRATADO:    {r['contratado']}")
        print(f"DOCUMENTO:     {r['documento']}")
        print(f"VALOR TOTAL:   {r['valor_total']}  ({r['valor_extenso']})")
        print(f"ITENS:         {len(r['itens'])}")

        if show:
            print()
            print(f"OBJETO:        {r['objeto']}")
            print()
            for it in r["itens"]:
                print(
                    f"  • {it['subcategoria']} | qtd {it['quantidade']} | "
                    f"{it['modalidade']} | unit {it['valor_unit']} | total {it['valor_total']}"
                )
            print()
            print(f"JUSTIFICATIVA: {r['justificativa']}")

        if r["extraction_errors"]:
            for err in r["extraction_errors"]:
                print(f"  ERROR: {err}")
        print('-' * 80)


if __name__ == "__main__":
    main()
