# Rapidflare FDE take-home: datasheet catalog + grounded product assistant

This project turns 20 NVIDIA Jetson / IGX and partner-system datasheet PDFs into **one Excel product
catalog** with a deterministic Python pipeline (no LLM between PDF and Excel). An **AI assistant**
then answers product questions from that catalog only: it looks up specs, compares and filters
products, and handles missing data explicitly, citing the source PDF and page for every value.

| Deliverable | Where |
|---|---|
| Excel catalog produced by the pipeline | [`data/output/product_catalog.xlsx`](data/output/product_catalog.xlsx) |
| Ingestion pipeline (CLI) | [`scripts/run_ingestion.py`](scripts/run_ingestion.py) → [`src/rapidflare_fde/ingestion/`](src/rapidflare_fde/ingestion) |
| Assistant + API | [`src/rapidflare_fde/agent/`](src/rapidflare_fde/agent), [`src/rapidflare_fde/api/main.py`](src/rapidflare_fde/api/main.py) |
| Demo Pack (for Sales) | [`docs/demo/README.md`](docs/demo/README.md) |
| Live validation of the demo queries | [`docs/demo/live_validation_review.md`](docs/demo/live_validation_review.md) |
| Design docs | [`docs/`](docs): architecture, catalog schema, normalization rules, extraction strategy |

**Status:** 686 automated tests pass. The catalog holds 20 products and 480 specifications
(466 from spec tables, 14 from summary paragraphs). Validation found 0 errors, 1 warning and 40 info notes.

---

## 1. Architecture

There are two separate paths. Ingestion runs offline and writes the workbook. The assistant only
reads the workbook. The same diagram is in [`docs/architecture.mmd`](docs/architecture.mmd).

```mermaid
flowchart TB
    subgraph ING["Ingestion pipeline (offline, deterministic, no LLM)"]
        direction TB
        IN["PDF datasheets<br/>ZIP archive or folder"]
        SAFE["Safe extraction<br/>validate every ZIP member first"]
        PDF["PDF extraction (pdfplumber)<br/>metadata, SHA-256, title, summary<br/>ruled tables with page + row"]
        NORM["Normalisation + identity<br/>labels → keys, base / Super mode, units<br/>manufacturer, category, module links<br/>summary rules cross-checked"]
        VAL["Validation<br/>provenance, plausibility, references"]
        XLSX[("product_catalog.xlsx<br/>6 sheets")]
        IN --> SAFE --> PDF --> NORM --> VAL --> XLSX
    end
    subgraph QA["Query and assistant path (online)"]
        direction TB
        LOAD["Catalog loader"]
        QE["Deterministic query engine<br/>find · get · filter · compare"]
        LLM["OpenAI tool-calling assistant"]
        GRD["Grounding + completeness checks"]
        API["FastAPI"]
        CLIENT["Client"]
        LOAD --> QE
        LLM -- "tool calls" --> QE
        QE -- "values + sources" --> LLM
        LLM -- "draft" --> GRD
        GRD -- "revision request" --> LLM
        GRD -- "checked answer" --> API
        QE -- "deterministic lookups" --> API
        API <--> CLIENT
    end
    XLSX --> LOAD
```

```text
src/rapidflare_fde/
├── ingestion/            PDF → Excel (no LLM)
│   ├── inputs.py           safe ZIP extraction, PDF discovery
│   ├── pdf_reader.py       metadata, SHA-256, title/summary by font size, page text
│   ├── table_extractor.py  ruled spec tables → rows with page + row number
│   ├── attribute_registry.py  77 datasheet labels → 73 attribute keys (+ base/Super mode)
│   ├── normalizer.py       numbers, ranges, units, lists, form factors, TOPS basis
│   ├── product_parser.py   product id, manufacturer, category, lifecycle, module links
│   ├── summary_extractor.py  summary rules S01–S11 + cross-checks against the table
│   ├── spec_assembler.py   table + summary → ProductSpecification records
│   ├── validator.py        read-only catalog validation → Issues
│   ├── products_view.py    Specifications → one row per product (67 columns)
│   ├── excel_writer.py     six-sheet workbook (openpyxl)
│   └── pipeline.py         build_catalog(): orchestration, per-PDF error isolation
├── catalog/              shared models + read side
│   ├── schema.py           Pydantic models (the contract between all layers)
│   ├── catalog_loader.py   workbook → typed objects
│   └── query_engine.py     deterministic lookup / filter / compare
├── agent/                LLM layer
│   ├── tools.py            OpenAI function tools + argument validation
│   ├── prompts.py          grounding rules
│   ├── assistant.py        tool-calling loop, revision round
│   └── grounding.py        per-product grounding + completeness checks
├── api/main.py           FastAPI app
└── cli.py                ingestion CLI (exit codes, logging)
scripts/  run_ingestion.py, run_demo_queries.py
tests/    unit/ (no PDFs needed), integration/ (real PDFs / committed catalog), fixtures/
docs/     design docs, demo/ (Demo Pack + live validation)
```

---

## 2. Setup

Prerequisites: Python **3.11+** (developed on 3.12), and the datasheet ZIP for ingestion. The
committed catalog is enough to run the assistant.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt      # pinned versions used in development
pip install -e ".[assistant,dev]"    # installs the package (src/ layout) + extras
```

The pipeline itself needs only `pdfplumber`, `pydantic` and `openpyxl`. The extras add
`openai`, `fastapi`, `uvicorn`, `python-dotenv` (assistant) and `pytest`, `httpx` (dev).

---

## 3. Build the Excel catalog (ingestion)

```bash
# from the ZIP (members are validated, then PDFs are extracted to data/extracted/)
python scripts/run_ingestion.py --input data/input/fde-datasheets.zip

# from a folder of PDFs
python scripts/run_ingestion.py --input data/extracted/datasheets/

# custom output path
python scripts/run_ingestion.py --input data/input/fde-datasheets.zip \
    --output data/output/custom_catalog.xlsx
```

The default output is `data/output/product_catalog.xlsx`. Other options are `--extract-dir` and
`--log-level`. The input PDFs and ZIP are not committed (`data/input/`, `data/extracted/` are
gitignored).

Example log (about 1 s for 20 PDFs):
```
INFO    input: ZIP data/input/fde-datasheets.zip (extracted to data/extracted) -> 20 PDF(s) discovered
INFO    [ 1/20] AI_Blox_Blox_MX1010_1_datasheet.pdf pages=2 table_rows=34
...
INFO    PDFs: 20 processed (19 ok, 1 with warnings, 0 failed)
INFO    products: 20 | specifications: 480 (table 466, summary 14)
INFO    issues: 0 error, 1 warning, 40 info
INFO    workbook: .../data/output/product_catalog.xlsx
```

| Exit code | Meaning |
|---|---|
| 0 | Success, no error-severity issues (warnings allowed) |
| 1 | Invalid input or configuration (missing path, not a ZIP/folder, no PDFs, unsafe ZIP, non-.xlsx output) |
| 2 | Pipeline finished, but the catalog has error-severity issues (the workbook is still written) |
| 3 | Unexpected failure, or the output could not be written |

A corrupt or unreadable PDF does not stop the run. It still gets a Sources row (`status=failed`),
a Products row and error issues, and every other PDF is processed normally.

---

## 4. Catalog format (and why)

One workbook with six sheets:

| Sheet | Rows | Purpose |
|---|---|---|
| **Products** | 20 × 67 columns | One row per product with typed columns for filtering and comparison. *Generated* from Specifications and identity resolution, never hand-edited. Every filled cell has an Excel comment with its source (file, page, table row) or how it was derived; header comments explain meaning and unit. |
| **Specifications** | 480 | **Source of truth.** One row per product × attribute × mode, holding the exact printed text (`value_raw`), the normalised value, unit, qualifiers (e.g. TOPS precision/sparsity) and full provenance (`source_file`, `page`, `table_row`, `source_region`, `method`). |
| **Attributes** | 78 | Dictionary of attribute keys: meaning, type, canonical unit, comparability family, Products column and coverage. |
| **Sources** | 20 | One row per PDF: SHA-256, metadata, rows extracted, issue counts, status. |
| **Issues** | 41 | Validation findings with severity, location and a suggested action. |
| **README** | — | How to read the workbook, conventions and counts. |

Why a **long table plus a generated wide view**:
- The brief asks for both "one row per product" and "the source of every value". A wide sheet
  cannot hold per-value provenance, so the long `Specifications` sheet is authoritative and
  `Products` is a deterministic projection of it.
- Products share only about 15 attributes. Partner systems add about 50 I/O, mechanical and
  compliance fields that modules never have. All 77 fields as columns would be mostly empty, so
  `Products` carries a curated 67 and `Specifications` carries everything.
- `Attributes` tells a person or an agent what each field means, which matters where fields sound
  alike (module TTP vs junction vs ambient operating temperature).

Details: [`docs/catalog_schema.md`](docs/catalog_schema.md) and
[`docs/normalization_rules.md`](docs/normalization_rules.md).

### Provenance and missing values
- **Every value is traceable.** Each Specifications row carries file, page and table row (or
  `summary` plus the regex rule id). Validation re-finds each table value in its page's text and
  each summary value in the summary.
- **Empty means "not stated in the datasheet".** It is never 0, "No" or False. An explicit `0`
  stays `0` (e.g. Jetson Nano Tensor cores). Thor modules print no Tensor-core row, so the cell is empty.
- **"Yes" flags are never inverted.** AI Blox prints PoE = Yes with no port count, so `poe_ports`
  is empty rather than 1.
- **Base and Super-mode values are separate rows and separate `*_super` columns.** Super values are
  never copied from base.
- **Metrics are never merged.** INT8 TOPS, FP4 TFLOPS and FP32 TFLOPS are separate attributes in
  separate comparability families. TOPS precision and sparsity are recorded only where the
  datasheet states them (8 of 20 TOPS values).
- **The table beats the summary.** The 58 summary claims that restate a table value were all
  checked; they all match, with 0 conflicts.
- **Derived values are labelled.** Examples are a manufacturer taken from PDF metadata and the
  "Edge AI System" category assigned by rule; both appear as info issues.

---

## 5. Assistant and API

### Configure
```bash
cp .env.example .env    # then set OPENAI_API_KEY=... (.env is gitignored)
```
| Variable | Default | |
|---|---|---|
| `OPENAI_API_KEY` | — | Required for `/chat` only |
| `OPENAI_MODEL` | `gpt-4o-mini` | Any chat model that supports tool calling |
| `CATALOG_PATH` | `data/output/product_catalog.xlsx` | |

### Run
```bash
uvicorn rapidflare_fde.api.main:app --port 8000
# Swagger UI: http://localhost:8000/docs
```

| Endpoint | Description |
|---|---|
| `GET /health` | Service, catalog and LLM configuration status (never shows the key) |
| `POST /chat` | Natural-language question → grounded answer with sources |
| `GET /products?q=` | Deterministic name resolution (no LLM) |
| `GET /products/{product_id}` | Deterministic product detail with provenance (no LLM) |

```bash
curl localhost:8000/health
# {"status":"ok","version":"0.1.0","catalog":{"path":"data/output/product_catalog.xlsx",
#  "loaded":true,"products":20,"specifications":480},"llm":{"configured":true,"model":"gpt-4o-mini"}}

curl "localhost:8000/products?q=Orin%20NX%208GB"
# {"query":"Orin NX 8GB","status":"not_found","related":[{"product":{"product_id":"aetina-aib-mn33-s1",...},
#   "relation":"uses_as_compute_module",...}, ...], "message":"no catalog product matches 'Orin NX 8GB'; ..."}

curl localhost:8000/products/nvidia-jetson-orin-nx-16gb
# {..., "specifications":[ ..., {"attribute":"gpu_cuda_cores","value":1024,"value_raw":"1,024","unit":"cores",
#   "source":{"source_file":"NVIDIA_Jetson_Orin_NX_16GB_datasheet.pdf","page":1,"table_row":10,"region":"table"}}, ...]}

curl -X POST localhost:8000/chat -H 'content-type: application/json' \
  -d '{"message":"Which products have at least 2 PoE ports?"}'
# {"answer":"...Aetina AIB-MN33-S1 2 ports ... Neousys NRU-120S 4 ports ... Vecow EAC-2100 2 ports ...",
#  "grounded":true,"ungrounded_values":[],"unsupported_claims":[],"omitted_values":[],"revised":false,
#  "tool_calls":[{"name":"filter_products","arguments":"{...\"poe_ports\"...\">=\"...}","error":null}],
#  "sources":[{"source_file":"Aetina_AIB_MN33_S1_datasheet.pdf","page":1,"table_row":14,"region":"table"}, ...],
#  "model":"gpt-4o-mini"}
```
The `/chat` response above is abridged from a live run. Full outputs are in
[`docs/demo/live_validation.json`](docs/demo/live_validation.json).

`/chat` errors: `422` for an invalid request, `503` for a missing key or catalog, `502` for an
OpenAI failure (no key or upstream message is echoed). Request logs record only method, path,
status and latency, never message bodies or headers.

### How the query engine works (deterministic, no LLM)
`catalog/query_engine.py` reads only the workbook.
- **`find_products`** returns `matched`, `ambiguous` (with candidates, plus key specs when there
  are 3 or fewer) or `not_found` (with `related` products, e.g. a system that uses the name as its
  compute module).
- **`get_product`** returns specs with sources. Requested values the datasheet doesn't state come
  back as `not_stated`; names that aren't attributes come back as `unknown_attributes`. Topic words
  (performance, memory, power, connectivity, thermal, mechanical) expand to real fields. Asking for
  a base value also returns its stated Super-mode counterpart.
- **`filter_products`** supports `gt/gte/lt/lte/eq/ne/contains/in/exists/not_exists` (symbols such
  as `>=` are accepted) and an optional Super mode. Products whose value is not stated are returned
  separately, never as passing or failing.
- **`compare_products`** returns side-by-side values plus notes when TOPS bases differ or are not
  stated, when metric families are mixed, or when temperature types are mixed.
- **`list_attributes`** shows what can be asked, with units and coverage.

### How OpenAI tool calling works
- `agent/tools.py` exposes the five engine operations as OpenAI function tools. Arguments are
  validated with Pydantic. Malformed or unknown calls return a structured error to the model,
  which can correct itself.
- `agent/assistant.py` runs the loop at temperature 0 with at most 6 tool rounds. The model never
  sees PDFs; its only data source is tool results.
- **Grounding** (`agent/grounding.py`). After the draft answer:
  1. A global check requires every number to occur in the tool results or the user's question.
  2. A **per-product** check splits the answer by product (headings, list items, product-column
     and product-row tables) and verifies the product's numbers, catalog terms (CPU cores, GPU
     architecture, memory types, standards, certifications, JetPack, IP ratings), features
     (HDMI, Wi-Fi, PoE, CAN, 5G, …) and cited PDFs against **that product's** tool results.
     A module's values therefore never count for its developer kit.
  3. A **completeness** check requires every value returned for the attributes asked about
     (including Super-mode values and TOPS precision/sparsity) to appear under its product.

  A failing draft gets one rewrite with tools disabled. Anything still unsupported or missing is
  appended as a footnote, and `grounded` / `unsupported_claims` / `omitted_values` / `revised` are
  returned to the client.

No vector store, embeddings or RAG are used. The catalog is small and structured, so exact queries
are more reliable and fully traceable.

---

## 6. Tests

```bash
pytest -q            # 686 tests, ~20 s; no OpenAI key needed (OpenAI is mocked)
```
- **Unit tests** need no PDFs.
- **Integration tests** run on the real datasheets. They are found via `DATASHEETS_DIR` /
  `DATASHEETS_ZIP`, `data/extracted/datasheets`, `data/input/fde-datasheets.zip`, or
  `../datasheets` and `../fde-datasheets.zip`, and are skipped if none exists. Assistant and query
  tests use the committed catalog.
- Highlights: all 466 table values re-found on their cited page; the identity, summary and
  validation counts per product; workbook structure and logical determinism; ZIP traversal and
  corrupt-PDF handling; every CLI exit code; per-product grounding regressions built from recorded
  live answers.

Live validation against OpenAI (needs a key; writes to `docs/demo/`):
```bash
python scripts/run_demo_queries.py --repeat 3
```

---

## 7. Where extraction falls short, and where an LLM would help

**What the pipeline relies on.** These 20 PDFs share one ReportLab template:
- the title in a 20 pt font
- a summary paragraph
- one ruled 3-column table per page

Title detection, table detection and the 77-label vocabulary are fitted to that template. Results
here: 0 extraction issues, all 466 rows extracted and re-found on their page, 0 summary/table conflicts.

**What would break with a different layout:**
- spec tables without ruling lines, or tables as images (needs OCR)
- multi-column pages
- one datasheet covering several SKUs, with a column per variant (we assume one PDF = one product)
- footnoted values (`¹`) and values split across pages (only a basic continuation rule exists)
- new label names: these are kept as `unmapped__*` with an `UNKNOWN_ATTRIBUTE` warning, never
  dropped, but they aren't normalised until added to `attribute_registry.py`
- summary phrasing not covered by the 11 narrow regex rules: it is kept verbatim but not extracted

**Known gaps in this catalog:**
- **TOPS basis:** precision is stated for only 8 of 20 TOPS values, so cross-product TOPS
  comparisons carry a caveat.
- **Summary claims not extracted:**
  - Seeed's summary says "2x RJ45 (PoE opt)" while its table says 1 PoE port.
  - IGX Orin 700: "up to 125 W without dGPU".
  - Feature words (ECC, Wi-Fi 6E, functional safety) stay in the verbatim summary.
- **Module links:** only exact names are linked (Neousys → AGX Xavier 32GB, Seeed → Xavier NX 16GB).
  - Aetina's "Orin NX 8GB" is not in the catalog.
  - AI Blox and Vecow state only a module family.
  - The IGX Thor DK Mini's "built on the IGX T5000" appears only in its summary and is not used.

**Where an LLM would help: at build time, with human review, not in the run-time pipeline:**
- proposing label → attribute-key mappings and unit rules for new vendors' vocabularies
- turning summary sentences into candidate attributes (ECC, functional safety, dGPU support),
  where negations make regexes fragile
- recognising layout types (which extractor to use) and spotting variant tables
- reviewing the Issues sheet and drafting fixes

Every LLM proposal would be reviewed, become a rule or registry entry, and be covered by golden tests.

## 8. What reviewing the catalog showed, and what I would change

**Observations:**
- Partner systems repeat the module's performance (e.g. Vecow 21 TOPS = Xavier NX). The catalog
  stores what is printed and doesn't infer.
- Lifecycle status is stated for only 5 of 20 products (TX2, Neousys and Seeed are EOL; Aetina and
  Vecow are Active), so "not stated" dominates. IGX Orin 700 has only a commitment year ("until 2033")
  from its summary.
- Some source oddities are kept as printed:
  - Seeed is "Fanless" but "Requires airflow".
  - AI Blox prints identical shock and vibration strings.
  - The Orin Nano 8GB summary quotes Super-mode figures.
  - AI Blox prints no memory value, which is the single validation warning.

**What I would change:**
1. Split Products into a module view and a system view (or add views per category). One wide
   sheet mixes module-only and system-only columns, leaving about half the cells empty.
2. Model SKUs/variants and module ↔ carrier ↔ system relationships as a table of their own,
   instead of a single `compute_module` column.
3. Store qualifiers and lists as JSON in the workbook (or ship a JSON/Parquet export next to it)
   for downstream agents, keeping Excel for people.
4. Move the attribute registry to versioned YAML per domain, with CI failing on `unmapped__*` labels.

## 9. Security considerations
- **No LLM in ingestion.** The PDF → Excel path is deterministic and offline.
- **ZIP input is validated before anything is written.** The whole archive is rejected on
  absolute paths, `..` segments (either separator), symlinks or special files, duplicate paths,
  paths resolving outside the target, or size limits (zip-bomb guard). Nested archives and
  non-PDFs are skipped.
- **Secrets:** `OPENAI_API_KEY` comes from the environment or `.env` (gitignored) and is held as a
  `SecretStr`. It is never logged, returned by `/health` or included in errors. The demo runner
  refuses to write the key into any output.
- **API:** inputs are validated (length limits, roles). Logs contain no request bodies or headers.
  Upstream error text is not echoed.
- **The LLM cannot reach data except through validated, read-only tools.** There is no code
  execution and no file access.
- **Not implemented:** authentication, rate limiting and CORS policy on the API. These are
  required before exposing it publicly.

## 10. Known limitations
- The extractor is fitted to this datasheet template (see §7).
- The grounding check covers numbers, catalog terms, feature keywords and citations, not free-form
  qualitative claims or over-generalisations. A single sentence about several products is checked
  against their combined evidence.
- Product-name matching is token-based, with no spelling tolerance.
- Live answers come from `gpt-4o-mini` and can vary between runs and model versions. Re-run
  `scripts/run_demo_queries.py` before a demo. A rewrite (when the draft fails a check) adds
  about 3–5 s.
- `/chat` is stateless (the client sends `history`). There is no authentication or rate limiting.
- Pricing and availability are not in the datasheets, except one list price ($249, Orin Nano Super
  Developer Kit, from its summary).
