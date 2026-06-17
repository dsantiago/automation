"""
Abilio – structured data extractor for Portuguese PDF legal documents.
"""

import re
import sys
import unicodedata
from pathlib import Path

import pdfplumber


# ---------------------------------------------------------------------------
# Compiled regex patterns
# ---------------------------------------------------------------------------

DOC_NUMBER_RE = re.compile(r'n[º°o]\.?\s*(\d{1,4}/20\d{2})', re.IGNORECASE)
BARE_NUMBER_RE = re.compile(r'\b(\d{1,4}/20\d{2})\b')

ENTITY_RE = re.compile(
    r'([A-ZÁÉÍÓÚÀÂÊÔÃÕÜÇÑ][A-ZÁÉÍÓÚÀÂÊÔÃÕÜÇÑ0-9\s\-\.&]+?)'
    r',?\s*pessoa\s+(?:jur[íi]dica|f[íi]sica)\s+de\s+direito\s+\w+'
    r'.{0,200}CNPJ\s+n[º°o]\.?\s*([\d]{2}\.[\d]{3}\.[\d]{3}/[\d]{4}-[\d]{2})',
    re.IGNORECASE | re.DOTALL,
)

OBJECTIVE_RE = re.compile(
    r'CL[ÁA]USULA\s+SEGUNDA\s*(?:[–\-—]\s*)?DO\s+OBJETO\s*\n(.*?)'
    r'(?=CL[ÁA]USULA\s+TERCEIRA)',
    re.IGNORECASE | re.DOTALL,
)

VALUE_RE = re.compile(
    r'valor\s+global\s+deste\s+Termo\s+[ée]\s+de\s+(R\$\s*[\d.,]+)',
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Text extraction and normalization
# ---------------------------------------------------------------------------

def extract_text(path: Path) -> str:
    pages: list[str] = []
    with pdfplumber.open(path) as pdf:
        for i, page in enumerate(pdf.pages):
            try:
                raw = page.extract_text(x_tolerance=3, y_tolerance=3)
                if raw:
                    pages.append(raw)
            except Exception as exc:
                print(f"  [WARN] page {i} error in {path.name}: {exc}", file=sys.stderr)
    return "\n\n".join(pages)


def normalize_text(raw: str) -> str:
    text = unicodedata.normalize("NFC", raw)
    text = text.replace("\xa0", " ").replace("\t", " ")
    text = re.sub(r'-\n(\S)', r'\1', text)
    text = re.sub(r'(?<![.\n])\n(?!\n)(?![A-ZÁÉÍÓÚÀ])', ' ', text)
    text = re.sub(r' {2,}', ' ', text)
    return text


# ---------------------------------------------------------------------------
# Field extractors
# ---------------------------------------------------------------------------

def extract_doc_number(text: str) -> str | None:
    m = DOC_NUMBER_RE.search(text)
    if m:
        return m.group(1)
    m = BARE_NUMBER_RE.search(text[:500])
    return m.group(1) if m else None


def extract_entity_and_cnpj(text: str) -> tuple[str | None, str | None]:
    m = ENTITY_RE.search(text)
    if not m:
        return None, None
    raw_name = re.sub(r'\s+', ' ', m.group(1)).strip().rstrip(',')
    # The entity name is all-caps — extract the last all-caps block (strips any preceding mixed-case text)
    caps_match = re.search(r'([A-ZÁÉÍÓÚÀÂÊÔÃÕÜÇÑ][A-ZÁÉÍÓÚÀÂÊÔÃÕÜÇÑ0-9 \-&]+)$', raw_name)
    name = caps_match.group(1).strip() if caps_match else raw_name
    return name, m.group(2)


def extract_objective(text: str) -> str | None:
    m = OBJECTIVE_RE.search(text)
    if not m:
        return None
    objective = re.sub(r'\s+', ' ', m.group(1)).strip()
    return objective or None


def extract_value(text: str) -> str | None:
    m = VALUE_RE.search(text)
    return m.group(1).strip() if m else None


# ---------------------------------------------------------------------------
# Per-document processing
# ---------------------------------------------------------------------------

def process_pdf(path: Path) -> dict:
    errors: list[str] = []
    result = {
        "filename": path.name,
        "doc_number": None,
        "entity_name": None,
        "cnpj": None,
        "objective": None,
        "value": None,
        "extraction_errors": errors,
    }

    try:
        raw_text = extract_text(path)
    except Exception as exc:
        errors.append(f"PDF open failed: {exc}")
        return result

    if not raw_text.strip():
        errors.append("No text extracted — PDF may be image-only or encrypted")
        return result

    text = normalize_text(raw_text)

    result["doc_number"] = extract_doc_number(text)
    if result["doc_number"] is None:
        errors.append("doc_number: no match")

    entity_name, cnpj = extract_entity_and_cnpj(text)
    result["entity_name"] = entity_name
    result["cnpj"] = cnpj
    if entity_name is None:
        errors.append("entity_name/cnpj: no match for 'pessoa jurídica/física' pattern")

    result["objective"] = extract_objective(text)
    if result["objective"] is None:
        errors.append("objective: no match for CLÁUSULA SEGUNDA")

    result["value"] = extract_value(text)
    if result["value"] is None:
        errors.append("value: no match for 'valor global deste Termo'")

    return result


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    folder = Path("EMISSOES")
    pdfs = sorted(folder.glob("*.pdf"))

    if not pdfs:
        print("No PDF files found in the current directory.")
        return

    results = [process_pdf(pdf_path) for pdf_path in pdfs]

    # import pprint
    # pprint.pprint(results, sort_dicts=False)

    print()
    for result in results:
        print(f"FILENAME:    {result['filename']}")
        print(f"DOC NUMBER:  {result['doc_number']}")
        print(f"ENTITY NAME: {result['entity_name']}")
        print(f"CNPJ:        {result['cnpj']}")
        print(f"VALUE:       {result['value']}")
        print()
        print(f"OBJECTIVE:   {result['objective']}")
        print('-' * 80)


if __name__ == "__main__":
    main()
