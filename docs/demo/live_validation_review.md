# Live validation: manual review

Raw results: [`live_validation.json`](live_validation.json) holds the full tool calls, arguments, results and
sources. [`live_validation.md`](live_validation.md) is a readable version.
Produced by `python scripts/run_demo_queries.py` with model `gpt-4o-mini`, temperature 0, against
the committed catalog (20 products, 480 specifications).

I checked every factual claim in each answer against the query-engine results the model received.

| # | Question type | Tools called | Grounded (numeric check) | Review verdict |
|---|---|---|---|---|
| 1 | Lookup (ambiguous name) | `find_products` → `get_product` ×2 | ✅ | ⚠️ Correct values, **one unsupported attribution** |
| 2 | Compare | `get_product` ×2 | ✅ | ⚠️ Correct values, **incomplete**: Super-mode values were returned but omitted |
| 3 | Filter: operating temp −20 °C | `filter_products` | ✅ | ✅ Correct and complete |
| 4 | Filter: ≥ 2 PoE ports | `filter_products` | ✅ | ✅ Correct and complete |
| 5 | Not in catalog (Orin NX 8GB) | `find_products` | ✅ | ✅ Correct, explains the Aetina module reference |

No API errors. Latency was 5–13 s per question.

## 1. "Find the NVIDIA Jetson Orin Nano and summarise its key specifications."

- `find_products` returned **ambiguous**: Jetson Orin Nano 8GB (module) and Orin Nano Super Developer Kit.
  The model then called `get_product` for both and summarised each, as the prompt requires.
- These values match the tool results: 8 GB LPDDR5; 40 TOPS base, 67 TOPS Super (INT8 basis on the
  Super figure only, for the module); FP32 2.1 TFLOPS Super only; 1024 CUDA, 32 Tensor, 6 CPU cores;
  Ampere; 7–15 W base and 7–25 W Super; 68 GB/s base and 102 GB/s Super; 260-pin SO-DIMM; module Tj
  105 °C; dev kit 0–35 °C operating, 1 GbE, list price $249 (summary-derived).
- **Finding:** for the *Developer Kit* the answer says "CPU Cores: 6 (Cortex-A78AE)". The CPU core
  count is in the kit's results, but **"Cortex-A78AE" is not**. It comes only from the module's
  summary. The model carried it across products. The numeric grounding check cannot catch
  non-numeric claims.

## 2. "Compare Jetson AGX Orin 64GB and Jetson AGX Orin 32GB across performance, memory, power and connectivity."

- The model used `get_product` per product (not `compare_products`) with `ai_tops`, `memory_gb`,
  `power_max_w` and `connectivity`. `connectivity` now expands to concrete I/O fields, all correctly
  **not stated** for these modules.
- These values match: 275 vs 200 TOPS (both INT8 sparse); 64 vs 32 GB; 15–60 W vs 15–40 W.
- **Finding:** the tool also returned the 32GB's Super-mode values (**241 TOPS**, **15–60 W**), but the
  model left them out. The answer is not wrong, but it is incomplete for the 32GB. It also calls the
  power envelope "maximum power consumption", which is a loose wording.

## 3. "Which systems support operating temperatures of −20 °C?"

- `filter_products op_temp_min_c lte −20` → 5 matches: Aetina (−25 °C), AI Blox (−25 °C), Neousys (−25 °C),
  Seeed J2012 (−20 °C), Vecow EAC-2100 (−20 °C). All are correct, and each is cited (p.1).
- The 14 products with no stated operating temperature (modules state junction/TTP limits, not ambient)
  are listed as "not stated", not as failing. The Orin Nano Super DK (0 °C minimum) is correctly excluded.

## 4. "Which products have at least 2 PoE ports?"

- `filter_products poe_ports gte 2` → Aetina (2, p.1 row 14), Neousys (4, p.1 row 15), Vecow (2, p.1 row 14).
  All are correct, with page and row.
- Seeed (1 port) is correctly excluded. The 16 products without a stated PoE port count, including
  AI Blox (PoE = Yes, no count), are listed separately.
- In the first live run the model sent `op: ">="` and needed a retry. Operator symbols are now accepted
  (regression test `test_operator_symbol_does_not_fail_tool_call`).

## 5. "Does the catalog contain an Orin NX 8GB product?"

- `find_products` → not_found, with `related` results: **Aetina AIB-MN33-S1 uses "Jetson Orin NX 8GB" as its
  compute module** (relationship `not_in_catalog`), plus similarly named Orin Nano 8GB and Orin NX 16GB,
  which the answer explicitly says are different products.
- In the first live run the answer was a bare "no match". The `related` field was added after that
  (regression test `test_not_found_reports_related_products`).

## Issues found and fixed during validation (commits `30652b5`, `a6e6dc7`)

| Live symptom | Fix (assistant/query layer only) |
|---|---|
| Q1: model only asked "which one?" | Ambiguous lookups with ≤ 3 candidates include each candidate's key specs; the prompt asks the model to answer for each |
| Q2: `connectivity` reported as an unknown attribute, and the model presented that as "not stated" | Topic words (performance, memory, power, connectivity, thermal, mechanical) expand to real fields; the prompt distinguishes unknown from not stated |
| Q2: Super-mode values missing | Asking for a base attribute also returns its stated Super counterpart (the model still omitted it, see above) |
| Q4: `op: ">="` caused a failed tool round | Operator symbols mapped to named operators |
| Q3/Q4: model echoed `minItems` into the arguments | Confirmed it is harmlessly ignored (regression test) |
| Q5: bare "no match" | `not_found` returns related products (compute-module references, similar names) |

The ingestion pipeline and catalog data were not changed.

## Remaining limitations (for the Demo Pack)

1. **Non-numeric claims are not machine-checked.** The grounding check catches invented numbers, not
   invented words (Q1 "Cortex-A78AE" on the dev kit). Options: check enum-like terms (CPU types,
   architectures, memory types) against the results for the same product, or use a stronger model.
2. **`gpt-4o-mini` sometimes ignores tool output** (Q2 Super values) and prefers `get_product` over
   `compare_products`. For the live demo, consider a stronger model (`OPENAI_MODEL`), and re-run
   `scripts/run_demo_queries.py` first. The answers here come from one run and can vary between runs.
3. Answers from the API carry `grounded` / `ungrounded_values`, so a UI can show a warning badge.
