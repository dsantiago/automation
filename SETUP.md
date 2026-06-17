# Abilio — Setup & Deployment Guide

## What is Abilio?

Abilio automates the creation of convênios on [itajai.e-publica.net](https://itajai.e-publica.net) for Fundação Cultural de Itajaí (FCI). It extracts data from TEC (Termo de Execução Cultural) PDF files and fills the "Emissão de Convênio" form automatically.

## Requirements

- Python 3.13+
- [uv](https://docs.astral.sh/uv/) (Python package manager)
- Chromium browser engine (installed via Playwright)

## Installation

### macOS / Linux

```bash
# Install uv (if not already installed)
curl -LsSf https://astral.sh/uv/install.sh | sh

# Clone the project and install dependencies
cd Abilio
uv sync

# Install the Chromium browser engine (required)
uv run playwright install chromium
```

### Windows

```powershell
# Install uv (if not already installed)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"

# Clone the project and install dependencies
cd Abilio
uv sync

# Install the Chromium browser engine (required)
uv run playwright install chromium
```

## Configuration

Create a `.env` file in the project root with your credentials:

```env
SITE_ALIAS=itajai
SITE_CPF=your.cpf.here
SITE_PASSWORD=your_password_here
SITE_ENTITY_CLIENT_ID=401
```

## Usage

### Running the automation

```bash
uv run python create_convenio.py
```

This will:

1. Extract data from the PDF file (`EMISSOES/2026-03/121_2026.pdf`)
2. Read dates from `EMISSOES/2026-03/info.toml`
3. Log in to e-Publica and select the FCI entity
4. Navigate to Emissão de Convênios and open a new form
5. Fill all fields (Número, Papel da UG, Tipo, Categoria, Valor, Objeto, Responsável, dates)
6. Add two Participantes (FCI as Concedente + entity from PDF as Convenente)
7. Save the form

### PDF data extraction only

```bash
uv run python main.py
```

## Headless vs Visible Mode

By default, the browser opens **visibly** (`headless=False`) so you can watch the automation run. This is useful for testing and debugging.

For production/automated runs (no screen needed), change in `create_convenio.py`:

```python
# Visible (for testing/debugging)
browser = p.chromium.launch(headless=False)

# Headless (for production/automation — no window, runs in background)
browser = p.chromium.launch(headless=True)
```

## Why is a browser engine required?

The e-Publica site is an **AngularJS single-page application (SPA)**. All forms, modals, and data are rendered dynamically by JavaScript in the browser. There is no public API or static HTML to POST to.

The automation relies on browser-level interactions:

- Typing into fields with `press_sequentially()` (required for AngularJS ng-model updates)
- Double-clicking table rows to trigger edit mode
- Interacting with custom dropdowns (ui-select, chosen)
- Handling modal dialogs (search, confirmation)
- Waiting for Angular to render DOM elements asynchronously

**Without a browser engine, none of this is possible.** Playwright's Chromium runs the full JavaScript engine just like a real browser, but can operate invisibly in headless mode — no monitor or display required.

## Cross-platform compatibility

The code is fully cross-platform and works on:

- **macOS** (Intel and Apple Silicon)
- **Windows** (10/11)
- **Linux** (Ubuntu, Debian, etc.)

No platform-specific code is used. The only requirement is Python, uv, and the Playwright Chromium browser.

## Project structure

Entrypoints (com `argparse`, rodados via `uv run X.py`) ficam na raiz; os módulos
de suporte (sem `argparse`) ficam em `src/`.

```
Abilio/
├── .env                    # Credenciais (não commitado)
├── inex.py                 # Entrypoint: fluxo INEX (menu guiado de 5 passos)
├── create_convenio.py      # Entrypoint: convênios (+ helpers compartilhados)
├── create_anexos.py        # Entrypoint: anexos de convênio
├── create_liquidacao.py    # Entrypoint: liquidação de empenho
├── create_inex.py          # Entrypoint/back-end: Solicitação INEX (helpers)
├── link_texto.py           # Entrypoint: vincular textos
├── publish_texto.py        # Entrypoint: publicar textos
├── src/                    # Módulos de suporte (sem argparse)
│   ├── config.py           # Cfg + load_cfg(INEX/info.toml)
│   ├── ui.py               # Fachada: reexporta helpers de create_*/create_convenio
│   ├── session.py          # Runner: login-once, workers, resumo rich
│   ├── lookup.py           # Localização cross-step (solicitação/processo)
│   ├── login.py            # Login + seleção de entidade (FCI)
│   ├── extract_inex.py     # Extração de PDF — INEX
│   ├── extract_pdf.py      # Extração de PDF — convênio
│   ├── extract_empenho.py  # Extração de PDF — empenho
│   ├── create_processo.py  # Back-end INEX: Processo (Inexigibilidade)
│   └── steps/              # Um módulo por passo do menu
│       ├── solicitacao.py · inexigibilidade.py · liberar.py
│       └── homologacao.py · contratacao.py (stub)
├── INEX/                   # Dados do fluxo INEX
│   ├── info.toml           # Config do lote (test, emissao, códigos…)
│   ├── solicitacoes/<caso>/INEX*EDITAL*.pdf
│   └── globais/NNN *.pdf   # Documentos globais enviados como Textos
├── EMISSOES/ · EMPENHOS/   # Dados dos outros fluxos (cada um com info.toml)
├── pyproject.toml          # Dependências
└── uv.lock                 # Versões travadas
```
