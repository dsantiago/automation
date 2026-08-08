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

## Why is a browser engine still required?

The e-Publica site is an **AngularJS single-page application (SPA)**. The SPA talks to a
REST backend (`/epublica/rest/{alias}/secure/...`) — there IS an API, it just isn't public
or documented. Chamar esse backend direto é mais rápido e muito mais resiliente do que
dirigir o DOM, e é para lá que os fluxos estão migrando (ver "Migração para HTTP").

O navegador continua necessário por **um** motivo: **o login**. Os endpoints de
autenticação têm proteção anti-bot que barra httpx/curl_cffi (a criptografia da senha é
replicável; o gate comportamental não). Então o padrão é:

```python
login(page)                       # Playwright, headless
sess   = session_from_page(page)  # lê o JWT do localStorage
client = make_client(page, alias=ALIAS)
browser.close()                   # daqui pra frente é 100% HTTP
```

Os fluxos ainda não migrados continuam dirigindo o DOM e dependem de interações de
navegador: `press_sequentially()` (para o ng-model do AngularJS commitar), duplo clique em
linha de tabela, dropdowns customizados (ui-select, chosen), modais e espera pela
renderização assíncrona do Angular.

## Migração para HTTP

Estado atual:

| Fluxo | Caminho |
|---|---|
| Liquidação de Empenho | **HTTP** (`run_liquidacao.py` + `src/liquidacao_api.py`), paralelo |
| INEX — os 5 passos | **HTTP** (`inex.py` + `src/inex_api.py`), paralelo por INEX |
| Convênio, Anexos, Vincular/Publicar Texto | Playwright |

O INEX completo (Solicitação → Inexigibilidade → Liberar → Homologação → Contratação)
caiu de **~440 s para ~60 s por INEX**, e `--workers N` agora distribui os INEX entre N
threads (antes cada worker era um Chromium inteiro). O que continua lento é servidor: o
Liberar sozinho leva ~35 s do lado do e-Publica.

Peças de apoio:

- `src/api.py` — ponte da sessão: `session_from_page`, `make_client` (→ `EpublicaClient`,
  que carrega alias/exercício) e `attach_capture` (grava req+resp dos XHR em JSONL).
- `src/epublica_rest.py` — núcleo comum: trace-como-template, formatação BR,
  `REPLACE_PROPERTY` e o wrapper `Rest`.
- Traces capturados: `EMPENHOS/create_trace.jsonl`, `INEX/inex_trace.jsonl`. **São
  obrigatórios** — sem eles os fluxos HTTP falham com `FileNotFoundError` logo na primeira
  chamada. Quem for rodar o projeto em outra máquina precisa recebê-los junto (regenerá-los
  exige credenciais, o navegador e executar um fluxo de verdade — ver `src/capture_trace.py`).
- `src/slim_trace.py` poda e anonimiza um trace recém-capturado para poder versioná-lo:
  descarta o que não é template, deduplica, remove os corpos de resposta que ninguém lê e
  troca CPF/CNPJ por pseudônimos estáveis. **Rode sempre depois de recapturar** — a captura
  crua traz listas inteiras de fornecedores e pessoas do município nas respostas de
  `listAll`. O `.jsonl.orig` que ele deixa é o backup cru e está no `.gitignore`.

      uv run python -m src.slim_trace INEX/inex_trace.jsonl --keep-response tiporegistro/listAll \
        --keep-doc 02.362.976/0001-30 --mask-text "<nome do fornecedor>"
      uv run python -m src.slim_trace EMPENHOS/create_trace.jsonl --keep-doc 02.362.976/0001-30

**Receita para migrar um passo:** capturar o fluxo real com `uv run python -m src.capture_trace
<destino>.jsonl` (abre o navegador logado com o gravador ligado — você executa o fluxo na
mão), ler no trace a sequência de chamadas, replicá-la com httpx usando os `request_body`
como templates, e validar com `commit=False` antes de persistir.

⚠️ A captura precisa ser do **tráfego do SPA**: os fluxos já migrados falam HTTP direto e
não passam pelo navegador, então não há como gravar um trace novo a partir de um run
nosso. O `src/capture_trace.py` recusa sobrescrever um arquivo existente, justamente para não
destruir o trace em uso.

**Soft-validation ("Atenção"):** quando uma regra pede confirmação o servidor responde
**409** com uma lista de objetos `CONFIRM`; o reenvio é a MESMA requisição acrescida do
header `x-epublica-confirms` (o JSON da lista, URL-encoded, com `confirmed: true`).
O `Rest.call` faz isso sozinho — é o equivalente HTTP de clicar nos modais de Atenção.

## Convenções das pastas de dados (INEX)

`INEX/solicitacoes/` guarda uma pasta por INEX. **Só entram no processamento as pastas cujo
nome começa com `INEX`** (`find_inex_pdfs`) — as auxiliares (`CORRIGIR`, `PARECERISTAS`,
`DOCs …`) ficam de fora automaticamente.

Isso também dá o mecanismo de desativação: prefixar a pasta com algo — a convenção é
**`BROKEN - INEX 043-2026 …`** — tira aquele INEX de todos os passos sem apagar nada. Para
reativar, basta remover o prefixo. (Uso real: um INEX cujo PDF de contrato é só imagem, do
qual o pdfplumber não extrai número nem CNPJ.)

Dentro de cada pasta, **os anexos levam o código do texto na frente do nome** — é esse
código que faz o de-para com o e-Publica (`find_by_code`):

| arquivo | vira o texto |
|---|---|
| `INEX 041-2026 - EDITAL ….pdf` | 02.06.05 (é o PDF do próprio INEX — **sem** código no nome; é por ele que a pasta é descoberta) |
| `02.28 JUSTIFICATIVA FORNECEDOR ….pdf` | 02.28 |
| `02.30 COMPROVAÇÃO DE HABILITAÇÃO ….pdf` | 02.30 |
| `03.01 CONTRATO ….pdf` | 03.01 (contrato, Passo 5) |

Os textos comuns a todo o lote ficam em `INEX/globais/`, com a mesma regra (`02.09 …`,
`02.12 …`, `02.25 …`, `02.26 …`, `02.31 …`, `02.32 …`, `02.34 …`). Remessas chegam às vezes
sem os prefixos — nesse caso renomeie os arquivos, não o código.

As pastas de dados não são versionadas (ver `.gitignore`): o repositório guarda o
`info.toml` de cada lote e os traces anonimizados.

## Cross-platform compatibility

The code is fully cross-platform and works on:

- **macOS** (Intel and Apple Silicon)
- **Windows** (10/11)
- **Linux** (Ubuntu, Debian, etc.)

No platform-specific code is used. The only requirement is Python, uv, and the Playwright Chromium browser.

## Project structure

Na raiz ficam só os dois pontos de entrada: `inex.py` e `automacao.py`. Todo o resto vive
em `src/` — as automações do launcher (despachadas in-process pelo `automacao.py`), os
helpers e as duas ferramentas de manutenção do trace. Essas duas são rodadas à mão, mas
**como módulo**, para que o `import src.*` enxergue a raiz:

    uv run python -m src.capture_trace <destino>.jsonl
    uv run python -m src.slim_trace <trace>.jsonl --keep-response tiporegistro/listAll

```
Abilio/
├── .env                    # Credenciais (não commitado; ver .env.example)
├── inex.py                 # Entrypoint: fluxo INEX (menu guiado de 6 passos)
├── automacao.py            # Entrypoint: launcher TUI das demais automações
├── src/                    # Todo o resto (os dois entrypoints acima são a raiz)
│   ├── config.py           # Cfg + load_cfg(INEX/info.toml)
│   ├── session.py          # Runner: login → JWT → browser.close() → threads
│   ├── login.py            # Login + seleção de entidade (FCI)
│   ├── api.py              # Ponte sessão Playwright → httpx (JWT) + attach_capture
│   ├── epublica_rest.py    # Núcleo REST comum (template, Rest, confirms)
│   ├── inex_api.py         # INEX via HTTP (os 5 passos)
│   ├── liquidacao_api.py   # Liquidação via HTTP (wizard replay)
│   ├── run_liquidacao.py   # Automação 1 do launcher (HTTP, paralelo)
│   ├── create_convenio.py  # Automação 2 (+ helpers Playwright compartilhados)
│   ├── create_anexos.py    # Automação 3
│   ├── link_texto.py       # Automação 4
│   ├── publish_texto.py    # Automação 5
│   ├── create_liquidacao.py # Legado (Playwright): só exporta helpers
│   ├── create_inex.py      # Helpers da Solicitação (formatação, TEXTOS…)
│   ├── create_processo.py  # Helpers do Processo (DOCUMENTOS_EXIGIDOS, TEXTOS…)
│   ├── ui.py               # Fachada: reexporta helpers dos módulos legados
│   ├── extract_inex.py     # Extração de PDF — INEX e contrato
│   ├── extract_pdf.py      # Extração de PDF — convênio
│   ├── extract_empenho.py  # Extração de PDF — empenho
│   ├── capture_trace.py    # Ferramenta: grava um trace dirigindo a UI no navegador
│   ├── slim_trace.py       # Ferramenta: poda e anonimiza um trace para versionar
│   └── steps/              # Um módulo por passo do menu do inex.py
│       ├── solicitacao.py · inexigibilidade.py · liberar.py
│       └── homologacao.py · contratacao.py · tudo.py
├── INEX/                   # Dados do fluxo INEX
│   ├── info.toml           # Config do lote (test, emissao, códigos…)
│   ├── inex_trace.jsonl    # Templates dos payloads (anonimizado; obrigatório)
│   ├── solicitacoes/INEX*/ # um PDF de INEX por pasta + anexos (02.28, 02.30, 03.01)
│   └── globais/NN.NN *.pdf # Documentos globais enviados como Textos
├── EMISSOES/ · EMPENHOS/   # Dados dos outros fluxos (cada um com info.toml)
├── pyproject.toml          # Dependências
└── uv.lock                 # Versões travadas
```
