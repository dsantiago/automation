"""
Abilio – extractor for Nota de Empenho PDFs (FCI / e-Publica).

Imported by future Playwright automation that re-registers each empenho into
the e-Publica system. Run as a script to print all EMPENHOS/*.pdf extractions.
"""

import re
import sys
import unicodedata
from pathlib import Path

import pdfplumber


# ---------------------------------------------------------------------------
# Compiled regex patterns
# ---------------------------------------------------------------------------

NUMERO_RE = re.compile(r'N[úu]mero:\s*(\d{1,4}/20\d{2})')
VALOR_LIQUIDO_RE = re.compile(r'VALOR\s+L[ÍI]QUIDO:\s*R\$\s*([\d.,]+)')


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

def extract_numero(text: str) -> str | None:
    m = NUMERO_RE.search(text)
    return m.group(1) if m else None


def extract_valor_liquido(text: str) -> str | None:
    m = VALOR_LIQUIDO_RE.search(text)
    return m.group(1).strip() if m else None


# ---------------------------------------------------------------------------
# Per-document processing
# ---------------------------------------------------------------------------

def process_pdf(path: Path) -> dict:
    errors: list[str] = []
    result = {
        "filename": path.name,
        "numero": None,
        "valor_liquido": None,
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

    result["numero"] = extract_numero(text)
    if result["numero"] is None:
        errors.append("numero: no match for 'Número: NNN/YYYY'")

    result["valor_liquido"] = extract_valor_liquido(text)
    if result["valor_liquido"] is None:
        errors.append("valor_liquido: no match for 'VALOR LÍQUIDO: R$ ...'")

    return result


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    folder = Path("EMPENHOS")
    pdfs = sorted(folder.glob("*.pdf"))

    if not pdfs:
        print("No PDF files found in EMPENHOS/.")
        return

    results = [process_pdf(pdf_path) for pdf_path in pdfs]

    print()
    for result in results:
        print(f"FILENAME:       {result['filename']}")
        print(f"NUMERO:         {result['numero']}")
        print(f"VALOR LIQUIDO:  {result['valor_liquido']}")
        if result["extraction_errors"]:
            for err in result["extraction_errors"]:
                print(f"  ERROR: {err}")
        print('-' * 80)


if __name__ == "__main__":
    main()
