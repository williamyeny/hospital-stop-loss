# US Hospital Stop-Loss and Hidden Pricing Shock Explorer

Federal price transparency rules require every US hospital to publish its negotiated insurer rates in a machine-readable file. Those files show a clean dollar figure for common procedures like childbirth, gallbladder surgery, or pneumonia. Inside free-text notes columns, however, hospitals hide if/then stop-loss overrides, extra-day daily fees, and surgical implant carve-outs that can multiply the allowed bill when a routine stay turns into a complication.

This project parses official hospital price transparency files nationwide, compiles every unique free-text pricing rule into executable math, double-checks every highlighted price shock with Gemini 4 Neon, and packages the findings into a standalone interactive explorer (`site/index.html`) and open dataset (`data/`).

## Key National Findings

- **National scope:** We parsed **5,314 unique US hospital price files** representing **7,766 facilities** across **all 50 states and DC**, scanning **4,060,578,414 (4.06 billion) insurer rate rows**. Of those rows, **64.7%** (2.63 billion rows) contain free-text notes or algorithms.
- **Hidden pricing rules:** **55.2%** of hospitals (2,931 of 5,314) publish at least one concrete executable pricing rule inside free-text columns. **31.5%** (1,673 hospitals) publish extra-day or per-diem dollar rates, **25.6%** (1,362 hospitals) publish concrete dollar stop-loss thresholds, and **15.8%** (841 hospitals) publish concrete implant or drug carve-out formulas.
- **The stop-loss blind spot:** **74.4%** of hospitals (3,952 of 5,314) publish no concrete stop-loss dollar threshold at all, including 576 hospitals that explicitly admit stop-loss or outlier rules exist while leaving out the dollar trigger.
- **Zero-claims boilerplate dominates free text:** Across rows reporting federal allowed-amount lookback counts, **93.8%** report `count = 0` (127.2 million zero-claim rows versus 8.5 million non-zero rows). Occurrence-weighted across all stored free-text cells, **50.9%** are zero-claims lookback boilerplate, **21.4%** are bundling or scope labels, **16.1%** are executable pricing rules (14.4% self-contained math and 1.7% requiring external fee schedules), **8.4%** are partial rules missing parameters, and **3.2%** are vague administrative text.
- **Ownership gap (acute care hospitals matched to Medicare records):** For-profit acute care hospitals publish concrete stop-loss thresholds at **39.4%** and extra-day per-diem rules at **47.8%** (n = 647), compared to **33.0%** and **38.9%** at nonprofit hospitals (n = 2,499) and **14.6%** and **19.6%** at government hospitals (n = 828).
- **CMS documentation copy-paste bug:** Only **0.6%** of hospitals (33 of 5,314) publish real contract provisions in the optional `general_contract_provisions` column. More hospitals (**38**) accidentally pasted CMS's sample placeholder text ("Platform Health Insurance" and "Region Health Insurance") directly into their live production files. All placeholder entries were excluded from verified shocks.
- **Expanded national stop-loss lookup (`site/index.html` and `data/stop_loss_contracts.*`):** Re-scanning all **4,398** clinical US hospital files with `scripts/05_extract_all_stoploss.py` (including MS-DRG, APR-DRG/DRG, blank flat-dollar rows, and `general_contract_provisions`) and compiling concrete stop-loss rules via regex + `gemini-3.8-flash` + verbatim-number verification + a 200-clause `gemini-4-neon` QA audit (banning ambiguous templates automatically) yields **3,088 hospital × insurer × plan stop-loss contracts** across **802 hospitals in 41 states + DC** (2,125 percentage-of-full-bill, 836 percentage-above-threshold, and 127 switch-to-daily-rate contracts), plus **24,277** expanded hospital × insurer × procedure rows in `data/stop_loss_contracts.csv`. The standalone `site/index.html` works offline via `file://` and includes interactive under/over-threshold formula visualizers, party trade-offs, a searchable lookup with per-contract procedure pickers, methodology, and browser-side CSV/JSON downloads.

## Compiler Accuracy and Fact-Check Audit

We ran a two-tier compilation pipeline on Vertex AI so national prevalence statistics cover 100% of stored templates while every published price shock is compiled from its exact verbatim hospital text rather than a masked template:

1. **Tier 1 (National Template Census on `gemini-3.8-flash`):** Masking numeric literals (`<USD>`, `<PCT>`, `<DEC>`, `<INT>`) compressed 3.37 billion stored free-text occurrences across 5,314 hospitals into **43,038 unique templates**, all 100% compiled with zero batch errors.
2. **Tier 2 (Exact Verbatim Shock Compilation on `gemini-3.8-flash`):** Recompiled **15,000** concrete verbatim hospital clauses at acute care, critical access, and children's hospitals so each facility keeps its own exact dollar thresholds, daily rates, and percentages.
3. **Tier 3 (Stratified QA Audit on `gemini-4-neon`, n = 150):** Comparing Flash against Neon across 150 stratified clauses measured **96.0% executable-rule precision**, **81.3% exact numeric parameter match** across all 150 clauses (68.0% on multi-number executable clauses), and **74.7% five-way classification agreement**.
4. **Stage 4 (100% Shock Verification on `gemini-4-neon`, n = 1,100):** Because multi-clause hospital contracts contain subtle caps, per-diem-versus-case-rate ambiguities, and ghost rates (for instance, rural hospitals listing bone marrow transplants or specialty hospitals listing childbirth), every single shock candidate was independently audited by Gemini 4 Neon for verbatim parameter match, arithmetic exactness, and clinical plausibility before publication. Of 1,100 audited candidates, 465 passed (42.3% raw pass rate) and 635 were rejected (216 unrealistic scenarios, 155 per-diem vs. case-rate confusions, 80 formula misinterpretations, 80 ghost-rate mismatches, 74 ambiguous clauses, 20 arithmetic mismatches, 8 missing external parameters, and 2 ignored caps). Merging 90 duplicate campus listings yielded the final 375 unique published shocks.

## Exact GCP Spend Log

All temporary Compute Engine resources were deleted immediately after extraction completed (`gcloud compute instances list` and `gcloud compute disks list` verified zero remaining VMs, disks, or buckets from this project).

| Resource / Stage | Model / Machine | Measured Usage | Exact / Est. USD |
| --- | --- | --- | ---: |
| National DuckDB extraction (VM 1, deleted 2026-11-24T03:41:35Z) | `n2-standard-16` Spot, `us-central1-a` | 39.6 min (0.660 hr) + 50 GB `pd-balanced` | $0.13 |
| National DuckDB extraction (VM 2, deleted 2026-11-24T04:13:20Z) | `n2-standard-32` Spot, `us-central1-a` | 51.6 min (0.861 hr) + 50 GB `pd-balanced` | $0.34 |
| Tier 1 national template compilation (43,038 templates) | `gemini-3.8-flash` (global standard) | 7,797,699 input / 6,236,416 output tokens | $29.23 |
| Tier 2 exact verbatim compilation (15,000 clauses) | `gemini-3.8-flash` (global standard) | 3,670,436 input / 3,170,180 output tokens | $14.64 |
| Tier 3 stratified QA audit (150 clauses) | `gemini-4-neon` (global standard) | 38,766 input / 81,996 output+thinking tokens | $1.35 |
| Stage 4 independent shock audit (1,100 candidates) | `gemini-4-neon` (global standard) | 612,435 input / 866,725 output+thinking tokens | $14.84 |
| **Total GCP Spend** | | | **$60.53** |

## Repository Layout and Deployment

- `site/index.html`: Self-contained static interactive explainer and lookup. Open it directly in any browser via `file://` with zero backend, or publish the `site/` folder directly to GitHub Pages, Cloudflare Pages, or Netlify.
- `data/stop_loss_contracts.json`, `data/stop_loss_contracts.csv`, and `data/stop_loss_audit_summary.json`: Expanded national open dataset of 3,088 hospital × insurer × plan stop-loss contracts across 802 hospitals in 41 states + DC (24,277 expanded procedure rows in CSV).
- `data/verified_price_shocks.csv` and `data/verified_price_shocks.json`: Original 375 Neon-verified hospital price shocks (including extra-day per-diem and implant carve-out examples).
- `data/national_summary.json`: National census rollups across all 5,314 hospitals, all 50 states and DC, hospital ownership cohorts, Signal-vs-Slop counts, and audit telemetry.
- `scripts/01_build_catalog.py`: Downloads and deduplicates Trilliant Health Oria's 7,916-facility MRF index into 5,417 unique hospital files and joins them with CMS Hospital General Information (`xubh-q36u`).
- `scripts/02_extract_national.py` and `scripts/02b_supplement_flagships.py`: Extracts 100% of rows from each hospital's pre-parsed DuckDB file (plus live `cms-hpt.txt` supplements for flagship academic centers absent or truncated in Oria) into checkpointed JSONL inside gitignored `data/raw/`.
- `scripts/03_compile_and_audit.py`: Runs Tier 1 template compilation, Tier 2 exact verbatim compilation, and the Tier 3 Gemini 4 Neon stratified QA audit.
- `scripts/04_simulate_and_verify.py`: Runs the deterministic Python pricing-rule simulator with ghost-rate filters and audits 100% of candidate shocks on Gemini 4 Neon.
- `scripts/05_extract_all_stoploss.py` and `scripts/06_compile_all_stoploss.py`: Comprehensive national stop-loss extractor and hybrid regex + Vertex Flash + Neon QA compiler producing `data/stop_loss_contracts.*`.
- `scripts/build_site.py`: Builds `site/index.html` from `data/stop_loss_contracts.json`, `data/stop_loss_audit_summary.json`, `data/verified_price_shocks.json`, and `data/national_summary.json`.

To rebuild the static site locally after modifying scripts or data:

```bash
.venv/bin/python scripts/build_site.py
open site/index.html
```
