# Live validation: manual review

Raw results: [`live_validation.json`](live_validation.json) holds all runs, answers, drafts, tool calls,
arguments, tool results and sources. [`live_validation.md`](live_validation.md) is a readable version of run 1
plus a consistency table.
Produced by `python scripts/run_demo_queries.py --repeat 3` with model `gpt-4o-mini`, temperature 0,
against the committed catalog (20 products, 480 specifications). There were 15 live answers and no
API errors.

Every final answer was checked in three ways:
- automatically: a numeric check, plus the product-aware grounding and completeness checker
  (`agent/grounding.py`);
- **manually**, against the query-engine results the model received;
- for consistency across the 3 runs.

## Summary (final code, 3 runs)

| # | Question | Tools (all runs) | Draft revised? | Final: grounded / unsupported / omitted | Manual verdict | Consistent? |
|---|---|---|---|---|---|---|
| 1 | Find the Jetson Orin Nano and summarise | `find_products` → `get_product` ×2 | **Yes, 3/3** (draft put module CPU type on dev kit) | ✅ / 0 / 0 | ✅ correct per product | ✅ same facts each run |
| 2 | Compare AGX Orin 64GB vs 32GB | `get_product` ×2 | No | ✅ / 0 / 0 | ✅ includes Super values; ⚠️ one loose note | ✅ identical text 3/3 |
| 3 | Systems supporting −20 °C | `filter_products` | No | ✅ / 0 / 0 | ✅ | ✅ same 5 systems |
| 4 | ≥ 2 PoE ports | `filter_products` | No | ✅ / 0 / 0 | ✅ | ✅ same 3 products |
| 5 | Orin NX 8GB in catalog? | `find_products` | No | ✅ / 0 / 0 | ✅ | ✅ same explanation |

## Per-question review

### 1. "Find the NVIDIA Jetson Orin Nano and summarise its key specifications."
- `find_products` is ambiguous (module and Super Developer Kit). The model fetches both and answers
  for each.
- **Draft (every run):** the dev kit section repeated "Cortex-A78AE", which only the module's datasheet
  states. The checker flagged it as an unsupported `term` for
  `nvidia-jetson-orin-nano-super-developer-kit`. The model rewrote the answer with tools disabled.
- **Final (run 1), verified:**
  - Module: 8 GB LPDDR5; 40 TOPS base and 67 TOPS Super (INT8); FP32 2.1 TFLOPS Super; Ampere;
    1024 CUDA; 6 CPU cores; 7–15 W base and 25 W Super max; operating temperature "not stated"
    (correct, modules state only Tj).
  - Dev kit: the same values but **no INT8 label** (its datasheet states no basis), plus 0–35 °C
    operating temperature.
  - Each product cites its own datasheet.
- The revision also dropped the module's own CPU type. That is a safe omission, not an error.

### 2. "Compare Jetson AGX Orin 64GB and Jetson AGX Orin 32GB across performance, memory, power and connectivity."
- The model requests `ai_tops`, `memory_gb`, `power_max_w` and `connectivity` per product. The engine
  adds the stated Super counterparts.
- **Final (identical in all 3 runs), verified:**
  - 275 vs 200 TOPS (INT8, sparse)
  - **32GB Super: 241 TOPS**
  - 64 vs 32 GB
  - 60 W (15–60 W) vs 40 W (15–40 W)
  - **32GB Super max: 60 W**
  - Connectivity "not stated" for both (correct: the module datasheets list no I/O)
- ⚠️ Minor wording: the closing note says "performance figures are based on INT8 precision with
  sparsity noted for both models". The 32GB's Super-mode 241 TOPS has no stated basis, so the note
  over-generalises slightly. No value is wrong. The checker cannot detect this kind of
  generalisation.

### 3. "Which systems support operating temperatures of −20 °C?"
- `filter_products op_temp_min_c lte −20` returns 5 systems in all runs, each cited on p.1:
  - Aetina, AI Blox and Neousys: −25 °C
  - Seeed and Vecow: −20 °C
- Products without a stated ambient temperature are listed as "not stated", not as failing.

### 4. "Which products have at least 2 PoE ports?"
- Results in all runs, cited with page and row: Aetina 2 (p.1 row 14), Neousys 4 (p.1 row 15),
  Vecow 2 (p.1 row 14).
- Seeed (1 port) is excluded. The 16 products with no stated PoE count, including AI Blox
  (PoE = Yes, no count), are listed separately.

### 5. "Does the catalog contain an Orin NX 8GB product?"
- The answer is No in all runs. It explains that the **Aetina AIB-MN33-S1 uses the Jetson Orin NX 8GB
  as its compute module**, and names Orin NX 16GB and Orin Nano 8GB only as differently named products.

## What changed in this pass

| Issue (from earlier live runs) | Fix | Commit |
|---|---|---|
| Module CPU type attributed to the dev kit; the numeric check missed it | `agent/grounding.py` splits the answer by product and checks numbers, catalog terms, feature keywords and cited PDFs against **that product's** tool evidence only. Failing drafts get one revision with tools disabled | `056ea1b` |
| Super-mode values returned but omitted | Completeness check: every value returned for requested attributes (including Super counterparts and TOPS precision/sparsity) must appear under its product. Missing values trigger revision. Anything still missing is appended as a deterministic footnote | `056ea1b` |
| "unspecified … Ethernet, USB" flagged as claims (false positive in a repeat run); footnote doubled the mode label | Negation vocabulary extended; footnote shows units and a single mode label | `085d2a6` |
| Prompt | Rules for per-product attribution (module ≠ dev kit), Super values, "not stated" vs not requested, TOPS basis per value | `056ea1b` |

The new fields on `/chat` are `unsupported_claims`, `omitted_values` and `revised`. `grounded` is now false
if any number **or** product claim is unsupported.

The ingestion pipeline and catalog data were not changed.

## Remaining limitations

1. **The checker uses catalog vocabulary.** It verifies numbers, technical terms that occur in the
   catalog (CPU cores, GPU architectures, memory types, standards, certifications, JetPack versions,
   IP ratings), feature keywords (HDMI, Wi-Fi, PoE, CAN, 5G, …) and citations. Free-form qualitative
   claims ("ideal for drones", "rugged") and over-generalisations (Q2 note) are not machine-checked.
2. **Scoping is heuristic.** Headings, bold items, tables and name mentions work for the formats seen
   here. A single prose sentence about several products is checked against their combined evidence,
   which is weaker than per-product.
3. **Revision costs a second LLM call**, about 3–5 s on Q1 in every run with `gpt-4o-mini`. A stronger
   model may make fewer first-draft errors. Revision can also drop valid detail (the module's CPU
   type in Q1).
4. **The footnote fallback** guarantees that returned values are not silently dropped, but it reads less
   naturally than a model-written answer. It was not needed in the final runs.
5. **Results are from 3 runs at temperature 0** and may vary with model updates. Re-run
   `scripts/run_demo_queries.py --repeat 3` before the demo.
