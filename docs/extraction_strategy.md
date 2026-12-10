# Extraction Strategy

pdfplumber-based, deterministic, no LLM. All observations below were measured on the 20 PDFs
during Phase 2 probing (pdfplumber 0.11.11), not assumed.

## 1. What the documents look like

| Property | Observed |
|---|---|
| Generator | ReportLab, metadata Title `"<Manufacturer> <Product> datasheet (sample)"` |
| Pages | 15 × 1 page (NVIDIA), 5 × 2 pages (partner systems) |
| Text layer | Embedded fonts, no images, no OCR needed |
| Font roles | Title 20pt · "Specifications" heading 13pt · summary 10pt · table 9.5pt · footer 8pt |
| Tables | Exactly **1 ruled table per page**, 3 columns, header `Spec type \| Attribute \| Value` repeated on page 2 |
| Rows | **466 data rows** in total; 0 empty cells; 0 rows with ≠ 3 cells |
| Wrapped cells | Returned by pdfplumber as `\n` inside the cell (e.g. `"Max AI Performance, Super mode\n(TOPS)"`) |
| Page-2 continuation | Rows only. The AI Blox page 2 holds a single row |

## 2. Pipeline steps per PDF

```
open → metadata/sha256 → page loop → [title, summary] (page 1) → table rows (every page)
     → identity → normalise rows → summary rules → per-product validation
```

### 2.1 Open and fingerprint (`pdf_reader`)
- Compute `sha256` and `size_bytes` before opening. These are written to `Sources` even if opening fails.
- `pdfplumber.open(path)`: read `metadata["Title"]`, `metadata["Producer"]` and `len(pages)`.
- Failure (encrypted, corrupt, zero pages) → `SourceDocument(status="failed")` + `PDF_OPEN_FAILED`
  (error). Stop this PDF and continue with the next.

### 2.2 Title and summary (`pdf_reader`)
Primary method: **font-size roles** on page 1 chars, using text *above the first table's bbox*:
- Title = text in the largest font size (`round(size)==max`) → `title_text`.
- Summary = text in the body font size (10pt) between the title and the "Specifications"
  heading. Lines are joined with a space, whitespace collapsed, and hyphenation kept as printed.

Fallback if the font roles are not found (different generator): the first line above the table =
title, the remaining lines until a line equal to "Specifications" = summary, and an
`LAYOUT_FALLBACK_USED` warning. If there is still no title → `MISSING_PRODUCT_NAME` (error).

### 2.3 Tables (`table_extractor`)
```python
TABLE_SETTINGS = {"vertical_strategy": "lines", "horizontal_strategy": "lines"}
for page in pdf.pages:
    tables = page.find_tables(TABLE_SETTINGS)
```
- **Lines strategy.** The tables are fully ruled, so cell boundaries come from the drawn lines and
  not from text gaps. This is what keeps wrapped text inside its cell.
- **Expected one table per page.** 0 tables on page 1 → `NO_TABLE_FOUND` (error).
  0 tables on a later page → ignored (page has no specs). More than 1 → all are processed in
  top-to-bottom order, plus a `MULTIPLE_TABLES_ON_PAGE` warning.
- **Header detection.** A row whose whitespace-normalised cells equal
  `("Spec type","Attribute","Value")` (case-insensitive) is skipped on **every** page.
  This handles the repeated page-2 header without assuming its position.
- **Wrapped cells.** `cell.replace("\n", " ")` then collapse whitespace. This is the only edit to
  raw text.
- **Column count ≠ 3 / empty cell** → `TABLE_SHAPE_UNEXPECTED` (warning). The row is kept with what
  is available if `Attribute` and `Value` are both present, otherwise dropped *with* the issue
  recorded (never silently).
- **Provenance per row.** `RawRow(page=page.page_number, table_row=i, spec_group, attribute, value)`
  is created on the page where the row is printed, so page-2 rows carry `page=2`.
- **Rows split across a page break.** Not observed. Detection: a page-2 first row with an empty
  `Spec type`/`Attribute` → `ROW_SPLIT_ACROSS_PAGES` warning, and it is merged into the previous
  row with the provenance `page` set to the first page.

### 2.4 Identity (`product_parser`)
| Field | Resolution order | Issue when not from first choice |
|---|---|---|
| `product_name` | title text (2.2) | `MISSING_PRODUCT_NAME` (error) if absent |
| `manufacturer` | table `Identity/Manufacturer` → metadata Title prefix (Title minus `" datasheet (sample)"` minus `product_name`) → filename prefix before the product-name tokens | `MANUFACTURER_DERIVED` (info) with the source used; `MANUFACTURER_MISMATCH` (warning) if table and metadata disagree |
| `category` | `Identity/Device Type` mapped {System-on-Module, Developer Kit, Board Kit} → rule: no Device Type + Manufacturer row present + Compute Module Families present → `Edge AI System` | `CATEGORY_DERIVED` (info) |
| `display_name` | `product_name` if it already starts with the manufacturer, else `f"{manufacturer} {product_name}"` | — |
| `product_id` | slug(filename stem without `_datasheet`) | `DUPLICATE_PRODUCT` (error) on collision |
| `compute_module_product_id` | exact, case-insensitive match of `Compute Modules` value against catalog `product_name`s | `COMPUTE_MODULE_NOT_IN_CATALOG` (info), e.g. Aetina → "Jetson Orin NX 8GB" |

Family-only links (e.g. Vecow lists the family "Jetson Xavier NX" but no module) are **not**
resolved to a specific module, because Vecow has 8 GB and the catalog only has the 16 GB module.

`module_relationship` values (implemented in `product_parser.link_modules`):

| Value | Rule | Products (current data) |
|---|---|---|
| `is_module` | category is System-on-Module | 12 NVIDIA modules |
| `linked` | `Compute Modules` matches exactly one catalog module by name (case/punctuation-insensitive) | Neousys → AGX Xavier 32GB; Seeed → Xavier NX 16GB |
| `not_in_catalog` | module named, no matching catalog module | Aetina → "Jetson Orin NX 8GB" (the catalog has only the 16GB) |
| `family_only` | only a family is printed. Same-family catalog modules are listed in `module_family_candidates` and **never chosen** | AI Blox, Vecow, both dev kits, IGX Orin 700 |
| `not_stated` | neither printed | — |

### 2.5 Normalise (`normalizer`)
Per `normalization_rules.md`. The output is `ProductSpecification` with full `Provenance`.

### 2.6 Summary rules (`summary_extractor`)
Rules S01–S11 from `normalization_rules.md` §5, applied to the verbatim summary. The page is
the page that holds the summary (always 1 here, but taken from the char positions, not hardcoded).

## 3. Why these choices

- **pdfplumber `find_tables` with line strategy, not text-layout parsing.** With
  `pdftotext -layout`, wrapped cells spill onto the next text line and break row alignment. A
  ruled-cell bbox has no such problem.
- **Font size for title/summary.** Every file uses the same template, so this is exact. The
  position fallback keeps it from being the single point of failure.
- **Rows keep their page and row index.** "Where is this value in the datasheet?" is one
  of the three problems named by Sales; `file p.N, row M` answers it precisely.

## 4. Logging

Python `logging`, one logger per module, `INFO` by default:

```
INFO  pipeline  [ 7/20] NVIDIA_Jetson_Orin_NX_16GB_datasheet.pdf  pages=1 rows=20 specs=23 issues(e/w/i)=0/0/2
WARN  validator nvidia-jetson-orin-nano-8gb  SUMMARY_TABLE_CONFLICT memory_bandwidth summary=… table=…
INFO  pipeline  done: 20 sources (20 ok, 0 failed) · 466 table rows · N summary rows · issues e/w/i=…
```

## 5. Failure modes and handling

| Failure | Detection | Result |
|---|---|---|
| Corrupt / unreadable PDF | exception on open | Source `failed`, error issue, run continues |
| No table on page 1 | `find_tables` empty | Source `failed`, `NO_TABLE_FOUND` |
| Unknown label | registry miss | Kept as `unmapped__<slug>` text, `UNKNOWN_ATTRIBUTE` warning |
| Unparseable value | parser returns None | Row kept with `value_raw`, `VALUE_PARSE_FAILED` warning |
| Same key+mode twice in one product | validator | Both kept, `DUPLICATE_ATTRIBUTE` warning; `Products` uses the first one and notes it |
| Non-PDF in input folder | extension / magic bytes | Skipped with `NON_PDF_INPUT` info |
| Unsafe ZIP member (traversal, absolute, symlink, duplicate, oversize) | member validation before any write | Run aborts, nothing extracted (exit 1) |
| Nested archive / non-PDF in ZIP | member name | Skipped with a warning |

## 6. Validation (`validator`)

Runs after all PDFs are processed. It only reports, and never changes values.

| Check | Code | Severity | Rule |
|---|---|---|---|
| Duplicate products | `DUPLICATE_PRODUCT` | error | `product_id` unique; also same `sha256` twice → warning `DUPLICATE_SOURCE` |
| Missing product name | `MISSING_PRODUCT_NAME` | error | Title empty |
| Missing manufacturer | `MISSING_MANUFACTURER` | error | No source in the resolution chain produced one |
| Derived identity | `MANUFACTURER_DERIVED`, `CATEGORY_DERIVED` | info | Records which non-table source was used |
| Invalid numeric | `VALUE_PARSE_FAILED` | warning | Type says numeric/range but parse failed |
| Out-of-range numeric | `VALUE_OUT_OF_BOUNDS` | warning | Plausibility bounds per key (e.g. memory 0.5–1024 GB, temperature −60…150 °C, cores ≥ 0). Catches parsing slips such as a dropped decimal point |
| Range order | `RANGE_INVERTED` | warning | `min > max`; `device_op_temp_min >= device_op_temp_max` |
| Unit mismatch | `UNIT_MISMATCH` | warning | Label unit vs value unit vs canonical unit |
| Unexpected enum | `UNEXPECTED_ENUM_VALUE` | warning | Not in `allowed_values` |
| Missing provenance | `MISSING_PROVENANCE` | error | Any spec row without `source_file` + `page ≥ 1` (also enforced by the model) |
| Provenance check | `VALUE_NOT_ON_PAGE` | error | Table `value_raw` not found in that page's normalised text |
| Summary/table conflict | `SUMMARY_TABLE_CONFLICT` | warning | Summary claim matches no table value for that key in any mode |
| Summary-only fact | `SUMMARY_ONLY_FACT` | info | Value stored with `source_region=summary` |
| Super below base | `SUPER_BELOW_BASE` | warning | TOPS / FP32 / bandwidth / power max |
| Missing core attribute | `MISSING_CORE_ATTRIBUTE` | warning | e.g. module without `memory_capacity` or `gpu_architecture`; system without `memory_capacity` (AI Blox) |
| Missing vs zero | (structural) | — | No row = not stated; enforced by: no default values in models, pivot never fills, booleans never `False` unless printed `"No"`. A unit test asserts Thor has no `gpu_tensor_cores` row and Nano has `0` |
| Unresolved module link | `COMPUTE_MODULE_NOT_IN_CATALOG` | info | |
| Basis unknown | `PERF_BASIS_NOT_STATED` | info | `ai_perf_tops` present but no precision from table or summary |
| Unmapped label | `UNKNOWN_ATTRIBUTE` | warning | |

Severity policy: `error` means the catalog cannot be trusted for that product → non-zero exit.
`warning` means a human should look. `info` is transparency about derived data.

### 6.1 Implemented validator (`ingestion/validator.py`)

The validator is read-only (a test asserts specs and identities are unchanged) and deterministic. Each issue
carries `code`, `severity`, `product_id`, `attribute_key`, `source_file`, `page`, `message` and,
where useful, `suggested_action`.

| Area | Codes (severity) |
|---|---|
| Numeric | `INVALID_NUMBER` (E), `VALUE_OUT_OF_BOUNDS` (W; per-key physical bounds; skipped when `UNIT_MISMATCH` is already flagged) |
| Ranges / cross-field | `RANGE_INVERTED` (W), `SUPER_BELOW_BASE` (W), `IO_COUNT_INCONSISTENT` (W: PoE > Ethernet ports, DI+DO ≠ DIO total, M.2 count ≠ listed slots) |
| Duplicates | `DUPLICATE_ATTRIBUTE` (W if values differ, I if identical; table rows, same key + mode) |
| Missing data | `MISSING_CORE_ATTRIBUTE` (W, registry `core_for` only), `PERF_BASIS_NOT_STATED` (I). Other absences are not reported |
| Provenance | `MISSING_PROVENANCE`, `PROVENANCE_FILE_MISMATCH`, `PAGE_OUT_OF_RANGE`, `VALUE_NOT_ON_PAGE` (all E; table values re-found in page text, summary values in summary text) |
| Registry / parsing | `UNKNOWN_ATTRIBUTE` (W), `VALUE_PARSE_FAILED` (W), `UNREGISTERED_KEY`, `VALUE_TYPE_MISMATCH`, `UNIT_INCONSISTENT`, `VALUE_INVENTED` (E) |
| References / relationships | `INVALID_PRODUCT_REFERENCE`, `INVALID_MODULE_RELATIONSHIP`, `ORPHAN_SPECIFICATION` (E); `MODULE_FAMILY_MISMATCH`, `LINKED_MODULE_MEMORY_MISMATCH` (W); `FAMILY_CANDIDATE_DIFFERS` (I) |
| Catalog | `DUPLICATE_PRODUCT`, `DUPLICATE_SOURCE_FILE`, `NO_SPECIFICATIONS` (E; not for failed PDFs) |

`UNKNOWN_ATTRIBUTE` and `VALUE_PARSE_FAILED` are owned by the validator (`VALIDATOR_OWNED_CODES`). The
pipeline drops the normaliser's drafts with these codes, so each one is reported once.

Result on the 20 datasheets (480 specs): **0 errors, 1 warning, 13 info**. The warning is that AI Blox
prints no memory. The info notes are 12 TOPS rows without a stated precision, and Vecow 8 GB ≠ its
Xavier NX 16GB family candidate.
