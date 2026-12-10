# Demo Pack: NVIDIA Marketplace product assistant

**For:** the Rapidflare Sales rep, before the demo call with NVIDIA Marketplace (Director of
Applications Engineering + 2 Sales). **Length of call:** 30 min.

## The prospect's problem, in their words

- Applications engineers spend most of the day answering the same questions from distributors and
  customers: *which product fits a spec*, *how two products compare*, *where a value is in the datasheet*.
- Customers find it hard to pick the right product on the website, so they email instead.
- Users: mainly **customers on the website**, plus their own **Sales team**.
- They are also evaluating a **generic chatbot vendor**. We need to show that we understand their products.

## What we built from their 20 datasheets

| | |
|---|---|
| **Catalog** | [`data/output/product_catalog.xlsx`](../../data/output/product_catalog.xlsx): 20 products (12 modules, 2 developer kits, 1 board kit, 5 partner edge systems), 480 specifications, **each with the PDF and page it came from** |
| **How** | Deterministic pipeline (no AI between PDF and Excel). The format is explained in the [project README](../../README.md#4-catalog-format-and-why) |
| **Assistant** | Answers only from the catalog, cites the datasheet page, says "not stated" instead of guessing, and keeps Super-mode, precision and sparsity distinctions |
| **Proof** | 5 demo questions run live 3 times each with `gpt-4o-mini`. The answers were checked by hand against the catalog ([review](live_validation_review.md)) |

## Use cases for NVIDIA Marketplace

| Use case | Who asks | Demo query |
|---|---|---|
| Look up a product's key specs | Customer on the website, distributor | #1 |
| Compare two candidates for a design | Applications engineer, customer | #2 |
| Shortlist by an environmental requirement | Industrial customer | #3 |
| Shortlist by an interface requirement | System integrator | #4 |
| Answer honestly about what is *not* in the catalog | Anyone; this is the trust moment | #5 |

---

## The five demo queries (actual live answers)

The answers below are from the final validated run (`gpt-4o-mini`, temperature 0), abridged for length.
The full text, tool calls and sources are in [`live_validation.md`](live_validation.md) and
[`live_validation.json`](live_validation.json).

### 1. Lookup: *"Find the NVIDIA Jetson Orin Nano and summarise its key specifications."*
**Demonstrates:** ambiguous product names, per-product accuracy, and base vs Super mode.

> Two products match: the **Jetson Orin Nano 8GB** (System-on-Module) and the **Jetson Orin Nano Super
> Developer Kit** (Developer Kit).
> - **Module:** 8 GB LPDDR5 · 40 TOPS base / **67 TOPS Super mode (INT8)** · 2.1 TFLOPS FP32 (Super mode) ·
>   Ampere, 1024 CUDA cores, 6 CPU cores · 7–15 W, 25 W max in Super mode · operating temperature *not stated*
>   (NVIDIA_Jetson_Orin_Nano_8GB_datasheet.pdf, p. 1)
> - **Developer Kit:** same compute figures · operating temperature 0–35 °C
>   (NVIDIA_Jetson_Orin_Nano_Super_Developer_Kit_datasheet.pdf, p. 1)

**Talking point:** "It noticed the name covers two products and answered for each. It did not copy
the module's data onto the dev kit. The module datasheet gives only a junction temperature, so the
module's operating temperature is 'not stated'. The dev kit's 0–35 °C is reported separately."
*(Behind the scenes, the first draft attributed the module's CPU type to the dev kit in every run.
The automatic product-level check caught it and the answer was rewritten. This is a good story if
they ask how we prevent hallucinations.)*

### 2. Compare: *"Compare Jetson AGX Orin 64GB and Jetson AGX Orin 32GB across performance, memory, power and connectivity."*
**Demonstrates:** side-by-side comparison, Super-mode values, honest "not stated".

> | | AGX Orin 64GB | AGX Orin 32GB |
> |---|---|---|
> | Max AI performance | 275 TOPS (INT8, sparse) | 200 TOPS (INT8, sparse); **241 TOPS (Super mode)** |
> | Memory | 64 GB | 32 GB |
> | Power envelope (max) | 60 W (15–60 W) | 40 W (15–40 W); **60 W (Super mode)** |
> | Connectivity | Not stated | Not stated |

**Talking point:** "Only the 32GB datasheet lists a Super mode, and the assistant shows it without
inventing one for the 64GB. Connectivity is 'not stated' because these are modules: the I/O lives on
the carrier board. A generic chatbot would fill that cell in."

### 3. Filter: *"Which systems support operating temperatures of -20 °C?"*
**Demonstrates:** requirement-based search with sources.

> | Product | Min operating temp | Source |
> |---|---|---|
> | Aetina AIB-MN33-S1 | −25 °C | Aetina_AIB_MN33_S1_datasheet.pdf, p. 1 |
> | AI Blox Blox - MX1010-1 | −25 °C | AI_Blox_Blox_MX1010_1_datasheet.pdf, p. 1 |
> | Neousys NRU-120S | −25 °C | Neousys_NRU_120S_datasheet.pdf, p. 1 |
> | Seeed Studio reComputer Industrial J2012 | −20 °C | Seeed_..._J2012_datasheet.pdf, p. 1 |
> | Vecow EAC-2100 | −20 °C | Vecow_EAC_2100_datasheet.pdf, p. 1 |
>
> Products whose datasheet does not state an operating temperature could not be evaluated.

**Talking point:** "Every row links to the page. Modules aren't silently excluded or included:
their datasheets give junction limits, not ambient temperature, and the assistant says so."

### 4. Filter: *"Which products have at least 2 PoE ports?"*
**Demonstrates:** interface shortlist, missing data handled honestly.

> Aetina AIB-MN33-S1 (2 ports), Neousys NRU-120S (4 ports), Vecow EAC-2100 (2 ports), each cited on p. 1.
> Products whose PoE port count is not stated could not be evaluated.

**Talking point:** "Seeed has 1 PoE port, so it's excluded. AI Blox says 'PoE: Yes' but gives no count,
so the assistant doesn't assume 1 or 2. It reports it as not stated."

### 5. Not in catalog: *"Does the catalog contain an Orin NX 8GB product? If not, explain what the catalog says."*
**Demonstrates:** "I don't know" done right, and knowledge of relationships between products.

> The catalog does not contain an "Orin NX 8GB" product. **Aetina AIB-MN33-S1 uses the Jetson Orin NX
> 8GB as its compute module.** Similar names in the catalog are the Jetson Orin Nano 8GB and the
> Jetson Orin NX 16GB, which are different products.

**Talking point:** "It doesn't swap in the 16GB. It tells you where the 8GB appears, as the module
inside a partner system. That's the kind of answer their applications engineers give today."

---

## How to run the demo

```bash
# one-time setup
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt && pip install -e ".[assistant,dev]"
cp .env.example .env   # add OPENAI_API_KEY

# start the assistant
uvicorn rapidflare_fde.api.main:app --port 8000
# open http://localhost:8000/docs → POST /chat → "Try it out"
```

Without an API key, the deterministic endpoints still work and make a good fallback if the network fails:
`GET /products?q=AGX Orin` (ambiguity with candidates) and `GET /products/nvidia-jetson-orin-nx-16gb`
(every spec with file/page/row).

**Dry run before the call:** `python scripts/run_demo_queries.py --repeat 3` re-runs all five questions
live and rewrites `live_validation.md`. Check that every answer is grounded and nothing was omitted.

**Suggested flow (about 12 minutes of the 30):**
1. Show the Excel catalog: open a Products cell comment to show its page reference (1 min).
2. Queries 1 → 5, two minutes each, using the talking points above.
3. Close with "Why us" (below).

## Why Rapidflare, not a generic chatbot

- **Built from their datasheets, structured first.** Filters and comparisons run on exact values,
  not text similarity.
- **Every answer is traceable** to the PDF and page, which is what their engineers need.
- **Knows what it doesn't know:** "not stated" instead of a guess, no Super-mode values invented,
  no INT8 TOPS compared with FP4 TFLOPS.
- **Checks itself:** each answer is verified product by product before it is shown.
- **Repeatable:** new datasheets go through the same pipeline, and anything it can't read is
  reported on an Issues sheet, never dropped.

## Be upfront about (if asked)

- The pipeline was built for this datasheet layout. New layouts (scanned PDFs, borderless tables,
  multi-SKU tables) need extractor and vocabulary work. Anything unread is reported, not lost.
- Pricing, availability and lead times are not in the datasheets (one exception: the $249 dev kit
  list price in its summary). These need a connection to their ERP or e-commerce data.
- Answers come from an LLM and can vary in wording between runs. The values are checked, but
  qualitative phrasing is not.
- The API has no authentication or rate limiting yet. Both are needed before a website launch.

## Questions for the Sales rep (before the call)

1. Which audience leads, **website customers** or **internal Sales**? This changes tone, the depth of
   answers and whether EOL products are shown.
2. How many datasheets do they have, and in what formats (vendor PDFs, scans, multi-SKU sheets)?
   Do they already have a PIM or structured product data?
3. Should **EOL products** (Jetson TX2, Neousys NRU-120S, Seeed J2012) be recommended, flagged or hidden?
4. Do they want pricing, availability or lead times in answers? If so, from which system?
5. How should partner systems present performance? Partner datasheets repeat the module's TOPS.
6. What did the generic chatbot vendor show them, and where did it fail?
7. Which product lines matter most to the Director (industrial/rugged, robotics/Thor, entry-level)?
   We can tailor the demo queries.
8. Who owns catalog updates, and how often do datasheets change?

## Assumptions made

- The 20 datasheets supplied are the source of truth. Where a datasheet's table and its summary
  disagree, the table wins (no disagreements were found).
- One PDF = one product. Partner systems' performance figures are taken as printed (module figures).
- A value missing from a datasheet means "not stated", never zero or "no".
- TOPS figures are compared only with their stated precision/sparsity, or with a caveat.
- English only. Website integration would go through the same `/chat` API (no widget built).
- `gpt-4o-mini` was used for the validation runs. The model is configurable.
