# Architecture

Status: **implemented**. Written as the Phase 2 design and kept up to date; §14 describes the assistant layer, §13 is a forward-looking plan. See the top-level README for usage.

## 1. Goal

Turn 20 manufacturer datasheet PDFs (NVIDIA Jetson / IGX modules, dev kits, and partner
edge systems) into **one Excel catalog** that an AI agent can use to look up specs, compare
products, filter by requirements and recommend products. Every value must be traceable to its datasheet and page.

Two hard constraints shape everything:

1. **No LLM between PDF and Excel.** Ingestion is deterministic Python only.
2. **No invented data.** Missing stays missing, conflicts are reported, derived values are labelled as derived.

## 2. Design principles

| Principle | What it means here |
|---|---|
| Long table is the source of truth | Every extracted value is one row in `Specifications` with its own provenance. The wide `Products` sheet is *generated* from it. |
| Raw and normalised side by side | `value_raw` keeps the exact PDF text. Normalised fields (`value_num`, `value_min`/`value_max`, `unit` …) sit next to it, never in place of it. |
| Absent ≠ zero ≠ false | No row means "not stated". An explicit `0` stays `0`. A "Yes" flag that is not printed is *unknown*, not `No`. |
| Different meaning ⇒ different key | TTP, junction and ambient temperature are three attributes. INT8 TOPS and FP4 TFLOPS belong to different comparability families. Base and Super mode are separate rows that share a key and differ in `mode`. |
| Fail loudly, never silently | A PDF that fails to parse still appears in `Sources` (status `failed`) and in `Issues`. Unknown attributes are kept (key derived from the label), not dropped. |
| Rules as data | Attribute knowledge (labels, types, units, families) lives in one registry, so a new datasheet layout or vendor means editing the registry, not the parser. |
| Deterministic | Sorted inputs, no randomness, no network. Two runs give identical data sheets (tested). |

## 3. Repository structure

```text
rapidflare-fde/
├── data/
│   ├── input/                    # fde-datasheets.zip or PDFs        (gitignored)
│   ├── extracted/                # zip extraction target             (gitignored)
│   └── output/
│       └── product_catalog.xlsx  # pipeline output                   (committed)
├── docs/
│   ├── architecture.md           # this file
│   ├── catalog_schema.md         # workbook sheets + Pydantic models
│   ├── normalization_rules.md    # per-attribute rules (all 77)
│   └── extraction_strategy.md    # pdfplumber strategy + validation
├── src/rapidflare_fde/
│   ├── catalog/
│   │   ├── schema.py             # Pydantic models (shared by every layer)
│   │   ├── catalog_loader.py     # Excel -> models (used by agent + tests)
│   │   └── query_engine.py       # deterministic lookup / filter / compare
│   ├── ingestion/
│   │   ├── pdf_reader.py         # open PDF, metadata, sha256, title/summary by font role
│   │   ├── table_extractor.py    # pdfplumber tables -> RawRow(page,row,group,attr,value)
│   │   ├── attribute_registry.py # 77 AttributeDefinitions + summary-derived ones
│   │   ├── normalizer.py         # typed parsers: int, number, range, dims, list, bool…
│   │   ├── summary_extractor.py  # regex rules over summary paragraph
│   │   ├── product_parser.py     # identity: name, manufacturer, category, links
│   │   ├── validator.py          # cross-row / cross-product checks -> ExtractionIssue
│   │   ├── products_view.py      # Specifications (long) -> Products (wide)
│   │   ├── excel_writer.py       # openpyxl workbook, formats, provenance comments
│   │   └── pipeline.py           # orchestration, per-PDF error isolation, logging
│   ├── agent/                    # Phase 5
│   │   ├── prompts.py
│   │   ├── tools.py              # OpenAI tool schemas -> query_engine
│   │   └── assistant.py
│   └── api/
│       └── main.py               # FastAPI: /chat, /products, /products/{id}
├── scripts/
│   └── run_ingestion.py          # CLI entry point
├── tests/
│   ├── unit/
│   ├── integration/
│   └── fixtures/golden/          # hand-verified expected values per product
├── .env.example
├── .gitignore
├── pyproject.toml                # package + pytest config
├── requirements.txt
└── README.md
```

Changes from the initial proposal, and why:

- **`src/rapidflare_fde/` package.** Top-level packages named `catalog` or `api`
  could clash with third-party names. A single installable package (`pip install -e .`)
  also makes imports work the same in scripts, tests and the API.
- **`attribute_registry.py`, `summary_extractor.py`, `products_view.py`, `excel_writer.py`
  are separate modules.** Each one changes for a different reason: new attributes, new
  summary patterns, a new wide view, or Excel formatting.
- **`catalog/schema.py` holds all models.** Ingestion writes these models and the agent
  reads them back, so there is one contract.
- **No `pandas`.** See trade-off T3.

## 4. End-to-end data flow

```mermaid
flowchart TD
    subgraph IN["Input"]
        Z["fde-datasheets.zip / PDF folder"]
    end

    subgraph ING["Ingestion pipeline — deterministic, no LLM"]
        A["pdf_reader<br/>metadata · sha256 · page count<br/>title (20pt) · summary (10pt)"]
        B["table_extractor<br/>pdfplumber find_tables (ruled lines)<br/>per page → RawRow(page,row,group,attr,value)<br/>join wrapped cells · drop repeated header"]
        C["summary_extractor<br/>regex rules S01–S11<br/>claims + summary-only facts"]
        D["product_parser<br/>name · manufacturer · category<br/>product_id · compute-module link"]
        E["normalizer + attribute_registry<br/>label → key + mode<br/>value_raw → typed value + unit"]
        V["validator<br/>duplicates · provenance · units<br/>ranges · summary/table conflicts"]
        W["products_view<br/>long → wide pivot<br/>curated columns, no fill-down"]
        X["excel_writer (openpyxl)"]
    end

    subgraph OUT["product_catalog.xlsx"]
        P["Products (wide)"]
        S["Specifications (long, authoritative)"]
        AT["Attributes"]
        SO["Sources"]
        IS["Issues"]
        RM["README"]
    end

    subgraph AG["AI assistant — Phase 5"]
        L["catalog_loader"]
        Q["query_engine<br/>lookup · filter · compare"]
        T["OpenAI tool calls"]
        API["FastAPI /chat"]
    end

    Z --> A --> B
    A --> C
    A --> D
    B --> D
    B --> E
    C --> E
    D --> E
    E --> V --> W --> X
    V --> X
    X --> P & S & AT & SO & IS & RM
    S --> L
    P --> L
    L --> Q --> T --> API

    A -. "open/parse failure" .-> V
```

## 5. Module responsibilities

| Module | Input → Output | Notes |
|---|---|---|
| `pdf_reader` | path → `RawDocument` (metadata, sha256, pages, title, summary + their pages) | Tells text roles apart by font size (title 20pt, summary 10pt, heading 13pt, table 9.5pt, footer 8pt), with a position fallback (see extraction_strategy.md). |
| `table_extractor` | `pdfplumber.Page` → `list[RawRow]` | One ruled table per page; header row detected and skipped on every page. |
| `attribute_registry` | — → `dict[label, AttributeDefinition]` | Single place for label aliases, value type, unit, comparability family, wide column. |
| `normalizer` | `RawRow` + definition → `ProductSpecification` | Pure functions; a parse failure gives `value_*=None` + an issue, and the raw value is always kept. |
| `summary_extractor` | summary text → claims / summary-only specs | Claims are used to cross-check the table; facts that appear only in the summary are stored with `source_region=summary`. |
| `product_parser` | `RawDocument` + rows → `Product` identity | Order for manufacturer: table → PDF metadata Title → filename. |
| `validator` | all products + specs → `list[ExtractionIssue]` | Never changes data; it only reports. |
| `products_view` | specs → `list[Product]` | Plain pivot driven by `AttributeDefinition.product_columns`. |
| `excel_writer` | models → `.xlsx` | Typed cells, autofilter, frozen panes, provenance as cell comments. |
| `inputs` | ZIP/dir → PDF paths | Safe ZIP extraction (validate every member, then stream PDFs only); non-recursive PDF discovery. |
| `pipeline` | PDF paths → `Catalog` | `build_catalog()`: per-PDF isolation, issue ids, validation, Products view. |
| `cli` | args → workbook + exit code | Thin wrapper: validate input, call `build_catalog` + `write_workbook`, log stats. |

## 6. Running

```bash
python scripts/run_ingestion.py --input data/input/fde-datasheets.zip      # ZIP
python scripts/run_ingestion.py --input data/extracted/datasheets/         # directory
python scripts/run_ingestion.py --input <zip|dir> \
    --output data/output/custom_catalog.xlsx \
    [--extract-dir data/extracted] [--log-level INFO]
```

- `--input` accepts a ZIP or a folder. With a ZIP, **every member is validated before anything
  is written**. The whole archive is rejected (exit 1) on absolute paths, drive letters, `..`
  segments (`/` or `\` separators), symlink/special entries, duplicate paths, paths resolving
  outside `--extract-dir`, or size limits (zip-bomb guard). Nested archives, non-PDFs and
  `__MACOSX`/hidden files are skipped with a warning. Approved PDFs are streamed to explicit
  paths, never via `extractall`.
- The log has one line per PDF (pages, table rows, or FAILED with the reason). It ends with totals:
  PDFs ok/warning/failed, products, specifications (table/summary), issues by severity,
  workbook path and elapsed time. No spec values are printed.

## 7. Error handling and reliability

- **Per-PDF isolation.** Each PDF runs in its own `try` block. On failure the run still
  writes a `SourceDocument(status="failed", error=...)` row and a `PDF_OPEN_FAILED` /
  `NO_TABLE_FOUND` issue, then moves on. The product is never silently missing.
- **Per-row isolation.** A value that cannot be parsed keeps its row with
  `value_raw` and `warnings=["VALUE_PARSE_FAILED"]`.
- **Unknown labels.** They are kept with `attribute_key = "unmapped__<slug>"`,
  `value_type=text`, and an `UNKNOWN_ATTRIBUTE` warning. This is what makes new layouts
  visible instead of lost.
- **Exit status.** `0` = success, no error-severity issues (warnings allowed);
  `1` = invalid input or configuration (missing path, not a ZIP/dir, no PDFs, unsafe ZIP,
  non-.xlsx output); `2` = pipeline completed but the catalog has error-severity issues
  (workbook is still written); `3` = unexpected pipeline failure or output not writable.

## 8. Determinism

- Files are processed in sorted filename order, and rows keep their page and row order.
- No timestamps inside the data sheets. `generated_at` and the pipeline version appear
  only on the `README` sheet. Workbook `created`/`modified` properties are pinned, so
  identical input gives byte-stable data sheets.
- A test runs the pipeline twice and compares every cell of the data sheets.

## 9. Agent outline (Phase 5, for context only)

The agent never reads PDFs. It calls deterministic tools on `query_engine`:

| Tool | Purpose |
|---|---|
| `find_products(query)` | Match product names and aliases |
| `get_product(product_id)` | All specs, with file and page |
| `filter_products(conditions)` | e.g. `op_temp_min_c <= -20 AND poe_ports >= 2` |
| `compare_products(ids, attributes)` | Side-by-side; refuses to compare across `metric_family` (e.g. FP4 vs INT8) |
| `list_attributes()` | Attribute dictionary, so the model uses valid keys |

The system prompt requires citations (`file p.N`), an explicit "not stated in the
datasheet" for missing values, and no recommendations without a supporting spec.

## 10. Testing strategy

### Unit tests (`tests/unit/`, no PDFs needed)

| Area | Representative cases (taken from real values) |
|---|---|
| Number parsing | `"1,792"`→1792 (int), `"204.8"`→204.8, `"0.236 TFLOPS"`→0.236 TFLOPS, `"1,035 TOPS"`→1035 |
| Ranges | `"15–40 W"` (en dash), `"40-130 W"` (hyphen), `"7.5–15 W"`, `"8–35 V"`; reject min>max |
| Temperatures | `"-25 °C"`, `"105 °C"`, `"0 °C"` (explicit zero kept) |
| Dimensions / form factor | `"243.19 × 112.4 × 56.88 mm"`, `"699-pin B2B (100x87mm)"`, `"260-pin SO-DIMM (69.6x45mm)"` |
| Lists | `"CE, FCC Class A, EN 55032"` → 3 items; `"Desktop, DIN rail, Wall mount, VESA"` |
| Ethernet | `"1GbE"`→1 Gbps, `"25GbE"`→25 Gbps |
| Booleans | `"Yes"`→True; anything else → parse warning, never False |
| Mode parsing | `"Max AI Performance, Super mode (TOPS)"` → `ai_perf_tops`, `mode=super`, unit TOPS |
| Unit checks | label unit `(GB/s)` vs value unit; a value unit that contradicts the label → `UNIT_MISMATCH` |
| Registry | every label in the golden fixtures resolves; keys unique; each wide column fed by exactly one key+mode |
| Summary regex | each rule S01–S11 with positive and negative strings (e.g. `"dual-Denver + 4-core Cortex-A57"`) |
| Identity | manufacturer from table; from metadata Title (`"AI Blox Blox - MX1010-1 datasheet (sample)"` minus title → `"AI Blox"`); filename fallback |
| Pivot | missing → empty cell; `0` stays `0`; Super column not filled from base; ints stay ints |
| Validator | synthetic inputs that trigger each issue code |

### Integration tests (`tests/integration/`, real PDFs; skipped if `DATASHEETS_DIR` is unset)

Golden fixtures. Values were checked by hand against the rendered PDF pages:

| Fixture | Why it was chosen | Example assertions |
|---|---|---|
| `NVIDIA_Jetson_AGX_Orin_64GB` | Standard NVIDIA module | 16 rows; `memory_gb=64`, `cuda_cores=2048`, `ai_tops=275`; no Super rows; manufacturer `NVIDIA` from metadata (`MANUFACTURER_DERIVED` info) |
| `NVIDIA_Jetson_Orin_Nano_Super_Developer_Kit` | Developer kit + Super mode | category Developer Kit; power base 7–15 W, super 7–25 W; `op_temp_max_c=35` (device temperature, not junction) |
| `NVIDIA_Jetson_Orin_NX_16GB` | Super-mode module | `ai_tops=100`, `ai_tops_super=157`; memory bandwidth base and super both 102; basis `INT8` (summary-corroborated) |
| `Aetina_AIB_MN33_S1` | Two-page partner system, wrapped cells | 46 rows (31 p1 + 15 p2); vibration value joined across the wrap; `ai_tops_super=117` on **page 2**; compute module `Jetson Orin NX 8GB` → `COMPUTE_MODULE_NOT_IN_CATALOG` |
| `Seeed_Studio_reComputer_Industrial_J2012` | Partner industrial system | `op_temp` −20…60 °C; mounting has 4 items; lifecycle EOL on page 2; link to `nvidia-jetson-xavier-nx-16gb` |
| `AI_Blox_Blox_MX1010_1` | Page 2 holds one orphan row | `compute_module_family` on page 2; no `memory` row → `memory_gb` empty |

Whole-run tests:

- **Counts.** 20 `Sources` rows, all `ok`/`warning`; 20 unique `product_id`s; **466 table rows**
  in `Specifications` with `source_region=table` (baseline measured in Phase 2 probing).
- **Provenance.** Every spec row has `source_file` + `page`. For table rows, the
  whitespace-normalised `value_raw` must appear in the text of that page (re-read from the PDF).
- **Determinism.** Two runs give identical data sheets.
- **Round trip.** `catalog_loader` reads the workbook back into models equal to the in-memory ones.
- **Failure isolation.** A corrupt file in the input folder gives a `failed` source + an error
  issue, and the other 20 products are still written.

## 11. Trade-offs

| # | Decision | Alternative | Why |
|---|---|---|---|
| T1 | Hybrid workbook (long source of truth + generated wide view) | Wide only | Wide-only cannot carry per-value page provenance or 77 sparse attributes cleanly. The brief asks for both "one row per product" and "source of every value". |
| T2 | pdfplumber only | PyMuPDF / camelot / both | The tables are ruled; pdfplumber's line-based cell detection handles wrapped cells and gives per-page objects + chars with font size. One dependency instead of two. PyMuPDF would be faster, but speed does not matter at 20 files. |
| T3 | No pandas | pandas pivot | 466 rows. pandas turns int columns with missing cells into float (`1792.0`) and uses `NaN` for "not stated", which blurs the missing-vs-zero rule. A plain-Python pivot is ~30 lines and keeps exact types. pandas can still be used in the agent layer if it helps. |
| T4 | Attribute registry in Python | YAML/JSON config | Typed, validated by Pydantic at import, no extra dependency. Moving it to YAML later is mechanical, and that is the right step for many vendors (see limitations). |
| T5 | Summary: verbatim + ~11 narrow regex rules | Ignore summary / broad NLP | Valuable facts (lifecycle 2033, FP16 figures, CPU type, price) exist only there. Narrow regex is deterministic and auditable. Everything else stays readable for the agent as verbatim text. |
| T6 | Table beats summary on conflict, conflict is logged | Pick the "better" value | We cannot know which is right; reporting keeps the human in the loop. |
| T7 | No confidence scores | Heuristic confidence | A made-up confidence number implies a precision we don't have. `source_region` (table / summary / derived) is the honest signal. |
| T8 | Category for partner systems derived by rule ("Edge AI System") | Leave blank | Filtering by category is core to the demo. The rule is explicit and flagged `CATEGORY_DERIVED`. |
| T9 | Excel cell comments for provenance in `Products` | Extra `*_page` column per metric | It roughly halves the column count. Full provenance stays in `Specifications`. |

## 12. Known limitations (design-time)

1. **Template-fitted.** All 20 PDFs are ReportLab "(sample)" files with one layout. Real
   vendor datasheets would break the font-size role detection, the 3-column table
   assumption and the label vocabulary. Expected failures: multi-column layouts, spec
   tables without ruling lines, tables as images (needs OCR), footnoted values (`¹`),
   values split across pages, multiple variants per datasheet (columns = SKUs).
2. **Label vocabulary is closed.** New labels land as `unmapped__*` with a warning. They are
   kept but not normalised until someone adds them to the registry. An LLM would help here
   at **build time** (proposing label → key mappings for human review), not at run time.
3. **Summary regex is narrow.** It catches the patterns seen in these 20 summaries. New
   phrasing is missed, which is safe but incomplete.
4. **Performance basis is often unstated.** Only 2/20 tables state the TOPS basis. The
   summary corroborates a few more. The rest stay "not stated", and the agent must not compare
   TOPS across products with different or unknown bases as if they were like-for-like.
5. **Partner performance figures are module-derived.** The datasheets give TOPS for the
   system, which is really the module's figure. We store what is printed and do not infer.
6. **Dimensions have no axis labels.** They are stored as three numbers in printed order;
   we do not guess which is L/W/H.
7. **No variant modelling.** One PDF = one product. Real catalogs have SKU variants
   (memory, temperature grade) inside one datasheet.

## 13. Scaling to many companies (forward-looking)

What we would automate next, in order:

1. Move the registry to versioned YAML per domain, with a CI check that fails on
   `unmapped__*` labels.
2. Layout adapters behind one interface (`extract(page) -> RawRow[]`): ruled-table,
   borderless-table, key-value list, OCR. Pick the adapter per document by layout fingerprint.
3. Offline LLM-assisted mapping proposals for new labels and units, reviewed by a human.
   The run-time path stays deterministic.
4. A golden-set regression suite per customer, built from a handful of hand-checked datasheets.

## 14. Assistant layer (implemented, Phase 5)

```
product_catalog.xlsx ──catalog_loader──▶ LoadedCatalog ──▶ CatalogQueryEngine (deterministic)
                                                              ▲
FastAPI /chat ──▶ CatalogAssistant ──OpenAI tool calls──▶ execute_tool (Pydantic-validated)
                         │
                         └─ grounding check: numbers in the answer must appear in tool results
```

- **`catalog/catalog_loader.py`** reads the workbook back into `ProductSpecification` models, Products
  rows and per-cell source comments. It round-trips the pipeline's 480 specs exactly (tested).
- **`catalog/query_engine.py`** provides `find_products` (matched / ambiguous / not_found),
  `get_product`, `filter_products`, `compare_products` and `list_attributes`. Every value carries a
  `SourceRef` (file, page, table row or summary, or a derivation note). Values that are not stated
  are reported separately (`not_stated`) and never treated as 0/False. Super-mode values are
  separate attributes. Comparisons add notes when TOPS bases differ or are unstated, or when
  metric families or temperature types are mixed.
- **`agent/`** holds 5 OpenAI function tools over the engine. Malformed or unknown tool calls return
  structured errors to the model. The system prompt enforces citations, "not stated" and
  comparability rules. The loop runs at temperature 0 with at most 6 tool rounds. After the
  final answer a deterministic check flags any number that does not appear in the tool results or
  the user's messages (`grounded=false`, `ungrounded_values`). Integers 0–10 are exempt, as ordinals.
- **`api/main.py`** (FastAPI) exposes `GET /health`, `POST /chat`, plus deterministic
  `GET /products?q=` and `GET /products/{id}`. Configuration comes from env/.env (`OPENAI_API_KEY`,
  `OPENAI_MODEL`, `CATALOG_PATH`). Request logs show method, path, status and latency only.

No vector store, embeddings or RAG: the catalog is small and structured, so exact queries are
more reliable and fully traceable.
