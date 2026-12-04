#!/usr/bin/env python3
"""
Stage 6 (Comprehensive): Compile every extracted inpatient stop-loss contract from
data/raw/stoploss_national.jsonl.gz using:
  1. Exact deterministic parsers for unambiguous high-volume vendor formats
  2. Vertex AI gemini-3.8-flash batch compilation for all remaining unique rule signatures
  3. Strict deterministic verbatim-number verification (every extracted threshold,
     percentage, and daily rate must literally appear in the verbatim hospital text)
  4. Stratified Gemini 4 Neon QA audit across top templates and random contracts

Outputs:
  - data/stop_loss_contracts.json (compact hospital x insurer x rule contracts with procedures)
  - data/stop_loss_contracts.csv  (flat expanded table: hospital x insurer x procedure x rule)
  - data/stop_loss_audit_summary.json (corpus stats, Neon QA precision, and Vertex spend)
"""

import argparse
import csv
import gzip
import html as html_lib
import json
import os
import random
import re
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import google.auth
import google.auth.transport.requests
import requests

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data" / "raw"
DATA_DIR = ROOT / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

PROJECT_ID = os.environ.get("GCP_PROJECT_ID", "will-withteleport")
LOCATION = "global"

PRICING_PER_M = {
    "gemini-3.8-flash": {"input": 0.75, "output": 3.75},
    "gemini-4-neon": {"input": 3.00, "output": 15.00},
}

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA",
    "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD",
    "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
    "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC",
    "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC",
}

QUATERNARY_DRGS = {
    "001", "002", "003", "004", "005", "006", "007", "008", "014",
    "216", "219", "231", "232", "234", "235", "236", "650", "651", "652",
}

UNPARSEABLE_RE = re.compile(
    r"cost[\s\-]+to[\s\-]+charge|\bccr\b|fixed[\s\-]+loss|medicare\s+outlier|"
    r"invoice\s+cost|acquisition\s+cost|platform\s+health\s+insurance|region\s+health\s+insurance|"
    r"trim\s+to\s+less(?:er|or)\s+of\s+claim|medicare\s+i/p\s+reimbursement:\s*acute\s+component|"
    r"lesser\s+of\s+the\s+drg\s+base\s+payment\s+and\s+the\s+drg\s+transfer\s+payment|"
    r"adds\s+an\s+outlier\s+to\s+normal\s+pricing\s+equal\s+to\s+the\s+per\s+diem\s+rate|"
    r"add\s+a\s+per\s+diem\s+outlier\s+payment\s+for\s+the\s+days|"
    r"not\s+to\s+exceed|excluding\s+rc\s+0001[\s\-]+0999|rc\s+0001[\s\-]+0999|"
    r"limited\s+to\s+\$[\d,]+(?:\.\d+)?\s+in\s+billed\s+charges|"
    r"service\s+line\s+reduced\s+to\s+\$|"
    r"if\s+the\s+(?:total\s+)?cost,?\s+(?:as\s+)?defined\s+by\s+[\d.]+%\s+of\s+(?:total\s+)?(?:billed|charges)|"
    r"expected\s+reimbursement\s+is\s+the\s+lesser\s+of\s+the\s+normal\s+pricing\s+or\s+the\s+drg\s+per\s+diem|"
    r"^if\s+the\s+length\s+of\s+stay\s+is\s+less\s+than|"
    r"^days\s+\d+\s*(?:[-–]\s*\d+|\+)\s*\.",
    re.IGNORECASE,
)

# Extract embedded DRG case rate from Experian/Craneware claim traces when standard_charge_dollar is NULL
EMBEDDED_TRACE_BASE_RE = re.compile(
    r"(?:DRG\s+Weight(?:\s+covering\s+[\d,]+\s+days)?|Case\s+Rate\)\s*\*\s*[\d.]+\s*\(DRG\s+Weight\))\s*=\s*\$([\d,]+(?:\.\d+)?)",
    re.IGNORECASE,
)

# Deterministic regexes for 100%-unambiguous machine-generated vendor formats
REGEX_RULES = [
    # HCA first-dollar: "If billable gross charges exceed threshold of $1231200.00, reimbursement will be 22.6% of billable gross charges instead of the contracted rate."
    (
        "hca_first_dollar",
        "stop_loss_first_dollar",
        re.compile(
            r"If\s+billable\s+gross\s+charges\s+exceed\s+threshold\s+of\s+\$([\d,]+(?:\.\d+)?),\s*"
            r"reimbursement\s+will\s+be\s+([\d.]+)%\s+of\s+billable\s+gross\s+charges\s+instead\s+of\s+the\s+contracted(?:ed)?\s+rate",
            re.IGNORECASE,
        ),
        lambda m: {"threshold_dollars": _num(m.group(1)), "pct_of_charges": _num(m.group(2))},
    ),
    # HCA excess-only: "If billable gross charges exceed threshold of $996569.52, charges over the threshold will be paid at 32.4% of billable gross charges in addition to the contracteded rate."
    (
        "hca_excess_only",
        "stop_loss_excess_only",
        re.compile(
            r"If\s+billable\s+gross\s+charges\s+exceed\s+threshold\s+of\s+\$([\d,]+(?:\.\d+)?),\s*"
            r"charges\s+over\s+the\s+threshold\s+will\s+be\s+paid\s+at\s+([\d.]+)%\s+of\s+billable\s+gross\s+charges\s+in\s+addition\s+to\s+the\s+contracted(?:ed)?\s+rate",
            re.IGNORECASE,
        ),
        lambda m: {"threshold_dollars": _num(m.group(1)), "pct_of_charges": _num(m.group(2))},
    ),
    # Craneware / Oklahoma Heart style: "Stop loss applied when total billed charges minus excluded charges exceed the threshold of $92,542. The stop loss is calculated as the total billed charges minus excluded charges multiplied by 64%."
    (
        "craneware_first_dollar",
        "stop_loss_first_dollar",
        re.compile(
            r"Stop\s+loss\s+applied\s+when\s+total\s+billed\s+charges(?:\s+minus\s+excluded\s+charges)?\s+exceed\s+the\s+threshold\s+of\s+\$([\d,]+(?:\.\d+)?)\.\s*"
            r"The\s+stop\s+loss\s+is\s+calculated\s+as\s+the\s+total\s+billed\s+charges(?:\s+minus\s+excluded\s+charges)?\s+multiplied\s+by\s+([\d.]+)%",
            re.IGNORECASE,
        ),
        lambda m: {"threshold_dollars": _num(m.group(1)), "pct_of_charges": _num(m.group(2))},
    ),
    # Bon Secours / Epic excess outlier: "Billed amount less exclusions exceeding $730,762.01 is considered an outlier and adds an outlier payment of 51% of the excess amount."
    (
        "epic_excess_outlier",
        "stop_loss_excess_only",
        re.compile(
            r"Billed\s+amount(?:\s+less\s+exclusions)?\s+exceeding\s+\$([\d,]+(?:\.\d+)?)\s+is\s+considered\s+an\s+outlier\s+and\s+adds\s+an\s+outlier\s+payment\s+of\s+([\d.]+)%\s+of\s+the\s+excess\s+amount",
            re.IGNORECASE,
        ),
        lambda m: {"threshold_dollars": _num(m.group(1)), "pct_of_charges": _num(m.group(2))},
    ),
    # CommonSpirit / CHI first-dollar: "Reimbursed at 75% of billed charges when stop loss threshold of $368,012 is exceeded"
    (
        "commonspirit_first_dollar",
        "stop_loss_first_dollar",
        re.compile(
            r"Reimbursed\s+at\s+([\d.]+)%\s+of\s+(?:total\s+)?(?:eligible\s+)?billed\s+charges\s+when\s+(?:stop[\s\-]?loss(?:\s+threshold)?|outlier(?:\s+threshold)?|eligible\s+charges|total\s+billed\s+charges)\s+(?:of\s+\$([\d,]+(?:\.\d+)?)\s+is\s+exceeded|exceed(?:s)?\s+\$([\d,]+(?:\.\d+)?))",
            re.IGNORECASE,
        ),
        lambda m: {"threshold_dollars": _num(m.group(2) or m.group(3)), "pct_of_charges": _num(m.group(1))},
    ),
    # CommonSpirit / Deaconess stop-loss to per diem: "Reimbursed $23,709 per diem when billed charges exceed $401,468"
    (
        "commonspirit_to_per_diem",
        "stop_loss_to_per_diem",
        re.compile(
            r"Reimbursed\s+\$([\d,]+(?:\.\d+)?)\s+per\s+diem\s+when\s+(?:total\s+)?billed\s+charges\s+exceed\s+\$([\d,]+(?:\.\d+)?)",
            re.IGNORECASE,
        ),
        lambda m: {"threshold_dollars": _num(m.group(2)), "per_diem_dollars": _num(m.group(1))},
    ),
    # Deaconess style to per diem: "When total billed charges reach $79,242, then reimbursement will be $5,428 per diem for the entire admission"
    (
        "deaconess_to_per_diem",
        "stop_loss_to_per_diem",
        re.compile(
            r"When\s+(?:total\s+)?billed\s+charges\s+(?:reach|exceed)\s+\$([\d,]+(?:\.\d+)?),?\s+then\s+reimbursement\s+will\s+be\s+\$([\d,]+(?:\.\d+)?)\s+per\s+diem(?:\s+for\s+the\s+entire\s+(?:admission|stay))?",
            re.IGNORECASE,
        ),
        lambda m: {"threshold_dollars": _num(m.group(1)), "per_diem_dollars": _num(m.group(2))},
    ),
    # Deaconess style first dollar: "When total billed charges reach $52,200, then reimbursement will be 75% of total billed charges"
    (
        "deaconess_first_dollar",
        "stop_loss_first_dollar",
        re.compile(
            r"When\s+(?:total\s+)?billed\s+charges\s+(?:reach|exceed)\s+\$([\d,]+(?:\.\d+)?),?\s+then\s+reimbursement\s+will\s+be\s+([\d.]+)%\s+of\s+(?:total\s+)?billed\s+charges",
            re.IGNORECASE,
        ),
        lambda m: {"threshold_dollars": _num(m.group(1)), "pct_of_charges": _num(m.group(2))},
    ),
    # Temple / Aetna excess-only prose: "exceed $125,000.00 (\"Threshold\") ... plus 54.6% of the Hospital's eligible billed charges that exceed the Threshold"
    (
        "aetna_excess_only",
        "stop_loss_excess_only",
        re.compile(
            r"exceed\s+\$([\d,]+(?:\.\d+)?).*?plus\s+([\d.]+)%\s+of\s+(?:the\s+)?(?:hospital'?s\s+)?(?:eligible\s+)?billed\s+charges\s+(?:that\s+exceed|in\s+excess\s+of|over|above)\s+the\s+threshold",
            re.IGNORECASE,
        ),
        lambda m: {"threshold_dollars": _num(m.group(1)), "pct_of_charges": _num(m.group(2))},
    ),
    # HCA pure stop-loss to per diem (NOT Days X-Y tiered per diem!)
    (
        "hca_to_per_diem",
        "stop_loss_to_per_diem",
        re.compile(
            r"^(?:Additional\s+Notes:\s*)?If\s+billable\s+gross\s+charges\s+exceed\s+threshold\s+of\s+\$([\d,]+(?:\.\d+)?),\s*"
            r"reimbursement\s+will\s+be\s+\$([\d,]+(?:\.\d+)?)\s+per\s+diem\s+instead\s+of\s+the\s+contracted(?:ed)?\s+rate",
            re.IGNORECASE,
        ),
        lambda m: {"threshold_dollars": _num(m.group(1)), "per_diem_dollars": _num(m.group(2))},
    ),
    # Epic excess outlier formula: "The outlier payment amount is calculated as the (adjusted )?billed amount minus the DRG reimbursement amount ($176,000) where the difference is multiplied by the percent of outlier that is reimbursed (56%). If the calculated outlier amount is greater than 0, it is added to the reimbursement total."
    (
        "epic_calc_excess_outlier",
        "stop_loss_excess_only",
        re.compile(
            r"The\s+outlier\s+payment\s+amount\s+is\s+calculated\s+as\s+the\s+(?:adjusted\s+)?billed\s+amount\s+minus\s+the\s+DRG\s+reimbursement\s+amount\s*\(\$([\d,]+(?:\.\d+)?)\)\s+where\s+the\s+difference\s+is\s+multiplied\s+by\s+the\s+percent\s+of\s+outlier\s+that\s+is\s+reimbursed\s*\(([\d.]+)%\)\.\s*If\s+the\s+calculated\s+outlier\s+amount\s+is\s+greater\s+than\s+0,\s+it\s+is\s+added\s+to\s+the\s+reimbursement\s+total",
            re.IGNORECASE,
        ),
        lambda m: {"threshold_dollars": _num(m.group(1)), "pct_of_charges": _num(m.group(2))},
    ),
    # Clean first-dollar prose: "When total billed charges exceed the threshold of $235,000, then reimbursement will be 57.44% of total billed charges"
    (
        "when_threshold_first_dollar",
        "stop_loss_first_dollar",
        re.compile(
            r"When\s+(?:total\s+)?(?:eligible\s+)?billed\s+charges\s+(?:exceed|reach)\s+the\s+threshold\s+of\s+\$([\d,]+(?:\.\d+)?),?\s+then\s+reimbursement\s+will\s+be\s+([\d.]+)%\s+of\s+(?:total\s+)?(?:eligible\s+)?billed\s+charges",
            re.IGNORECASE,
        ),
        lambda m: {"threshold_dollars": _num(m.group(1)), "pct_of_charges": _num(m.group(2))},
    ),
    # Experian / Baptist Health FL excess-only trace: "Billed charges threshold of $197,739.00 met; Increased by 33% of ($223,410.56 (Total Billed Charges) - $197,739.00 (Threshold))"
    (
        "experian_excess_trace",
        "stop_loss_excess_only",
        re.compile(
            r"Billed\s+charges\s+threshold\s+of\s+\$([\d,]+(?:\.\d+)?)\s+met;\s*Increased\s+by\s+([\d.]+)%\s+of\s+\(",
            re.IGNORECASE,
        ),
        lambda m: {"threshold_dollars": _num(m.group(1)), "pct_of_charges": _num(m.group(2))},
    ),
    # Experian / HSHS IL first-dollar trace: "Claim Limit was met, Total Billed Charges of $164,568.00 exceed Claim Limit Threshold of $150,000.00 48% of $164,568.00 (Total Billed Charges)"
    (
        "experian_claim_limit_first_dollar",
        "stop_loss_first_dollar",
        re.compile(
            r"Claim\s+Limit\s+was\s+met,\s*Total\s+Billed\s+Charges\s+of\s+\$[\d,]+(?:\.\d+)?\s+exceed\s+Claim\s+Limit\s+Threshold\s+of\s+\$([\d,]+(?:\.\d+)?)\s+([\d.]+)%\s+of\s+\$[\d,]+(?:\.\d+)?\s+\(Total\s+Billed\s+Charges\)",
            re.IGNORECASE,
        ),
        lambda m: {"threshold_dollars": _num(m.group(1)), "pct_of_charges": _num(m.group(2))},
    ),
    # Experian / OHSU OR excess-only trace: "High Cost Outlier: ($37,308.88 (Contract Charge) + 78% (High Outlier Pct) of ($89,405.15 (in Billed Charges) - $83,944.97 (FFS High Outlier Threshold))"
    (
        "experian_high_cost_outlier_excess",
        "stop_loss_excess_only",
        re.compile(
            r"High\s+Cost\s+Outlier:\s*\(\$([\d,]+(?:\.\d+)?)\s*\(Contract\s+Charge\)\s*\+\s*([\d.]+)%\s*\(High\s+Outlier\s+Pct\)\s*of\s*\(\$[\d,]+(?:\.\d+)?\s*\(in\s+Billed\s+Charges\)\s*-\s*\$([\d,]+(?:\.\d+)?)\s*\(FFS\s+High\s+Outlier\s+Threshold\)",
            re.IGNORECASE,
        ),
        lambda m: {"threshold_dollars": _num(m.group(3)), "pct_of_charges": _num(m.group(2))},
    ),
    # Simple stop-loss prose: "STOP LOSS: if billed charges exceed $136,120, Hospital will be reimbursed at 64% of charges."
    (
        "simple_first_dollar",
        "stop_loss_first_dollar",
        re.compile(
            r"^(?:stop[\s\-]?loss\s*[:\-]\s*)?(?:if|once|when)\s+(?:total\s+)?(?:eligible\s+)?billed\s+charges\s+(?:exceed|reach|are\s+greater\s+than(?:\s+or\s+equal\s+to)?)\s+\$([\d,]+(?:\.\d+)?),?\s*(?:hospital\s+will\s+be\s+reimbursed\s+at|reimbursement\s+(?:is|will\s+be)|claim\s+will\s+be\s+paid(?:\s+at)?|pay)\s+([\d.]+)%\s+of\s+(?:total\s+)?(?:eligible\s+)?(?:billed\s+)?charges\.?$",
            re.IGNORECASE,
        ),
        lambda m: {"threshold_dollars": _num(m.group(1)), "pct_of_charges": _num(m.group(2))},
    ),
]

FLASH_PROMPT = """You are a hospital contracting actuary extracting ONLY unambiguous inpatient stop-loss / high-charge outlier rules from US hospital price-transparency notes.

You will receive a JSON array of objects: `[{"id": 1, "text": "..."}]`.
For EACH item, classify whether the text defines a CONCRETE, SELF-CONTAINED inpatient stop-loss rule triggered by total billed charges exceeding a specific dollar threshold:

Allowed `category` values:
1. `"stop_loss_first_dollar"`: When total billed charges exceed `$T`, the flat/base rate is REPLACED and the entire claim is paid at `P%` of total billed charges (note: if the text says "a D% reduction/discount off billed charges", then `pct_of_charges = 100 - D`, e.g. "40% discount off charges" -> `pct_of_charges = 60`).
2. `"stop_loss_excess_only"`: When total billed charges exceed `$T`, the hospital receives the base rate PLUS `P%` of ONLY the billed charges ABOVE `$T`.
3. `"stop_loss_to_per_diem"`: When total billed charges exceed `$T`, the flat/base rate is REPLACED by a fixed `$R` per-diem (daily) rate for the stay.
4. `"not_stop_loss"`: Use this for ANYTHING ELSE — including:
   - Missing dollar threshold or missing percentage/daily rate
   - Length-of-stay-only rules (extra days without a billed-charges dollar threshold)
   - Cost-to-charge ratio (CCR) or Medicare fixed-loss cost outliers
   - Implant / drug carve-outs without an inpatient admission stop-loss
   - Ambiguous text where you CANNOT tell whether `P%` applies to the entire bill (first-dollar) vs. only charges above the threshold (excess-only) — e.g. bare `"Charges > $100,000 paid at 65%"` with no "entire claim", "total billed charges", "in lieu of", "instead of", "reverts to", or "excess/over threshold" wording.
   - Rules where the threshold depends on an unknown multiplier (e.g. "2x DRG payment" without a fixed dollar threshold, OR "DRG + $50,000" where the threshold isn't a fixed billed-charge dollar amount).

Return a JSON array with one object per input:
- `id`: integer matching input id
- `category`: one of `"stop_loss_first_dollar"`, `"stop_loss_excess_only"`, `"stop_loss_to_per_diem"`, `"not_stop_loss"`
- `threshold_dollars`: number or null (the exact billed-charges dollar threshold `$T`)
- `pct_of_charges`: number or null (effective % paid of charges, 5..100, for first_dollar or excess_only)
- `is_discount_wording`: boolean (true ONLY if the verbatim text states a discount/reduction % like "40% off charges", so 100 - pct appears in text)
- `per_diem_dollars`: number or null (exact daily rate `$R` for stop_loss_to_per_diem)
- `max_cap_dollars`: number or null (only if an explicit dollar "not to exceed" ceiling exists)
- `reason`: brief 5-10 word note

Return ONLY a valid JSON array. No markdown fences."""

NEON_QA_PROMPT = """You are auditing extracted inpatient stop-loss rules against exact verbatim hospital contract text before publication.

You will receive a JSON array of extracted rules: `[{"id": 1, "text": "...", "category": "...", "threshold_dollars": ..., "pct_of_charges": ..., "per_diem_dollars": ...}]`.

For EACH item, verify ALL THREE checks strictly:
1. Exact category match: Is `stop_loss_first_dollar` truly first-dollar (% of entire claim / total billed charges replacing base rate), `stop_loss_excess_only` truly base + % of charges ABOVE threshold, and `stop_loss_to_per_diem` truly switching to a daily rate when billed charges cross the threshold? Reject ambiguous wording!
2. Exact numbers: Do `threshold_dollars` and `pct_of_charges` (or 100 - discount%) or `per_diem_dollars` match the verbatim text exactly?
3. Self-contained: Is it a billed-charges stop-loss (NOT cost-to-charge ratio, NOT DRG-plus-threshold where threshold varies per DRG, NOT an implant-only carveout)?

Return a JSON array with:
- `id`: integer
- `pass`: boolean
- `issue`: short string if `pass` is false, else `""`

Return ONLY a valid JSON array. No markdown fences."""


def _num(s: str) -> float:
    return float(str(s).replace(",", "").strip())


def try_regex_parse(sig: str) -> dict | None:
    if UNPARSEABLE_RE.search(sig):
        return None
    # Guard against clauses that also mention "lesser of" or "not to exceed" or "plus per diem" in an ambiguous way
    low = sig.lower()
    if "not to exceed" in low or "cost-to-charge" in low or "cost to charge" in low:
        return None
    for rule_name, cat, pat, extractor in REGEX_RULES:
        m = pat.search(sig)
        if m:
            params = extractor(m)
            thr = params.get("threshold_dollars")
            pct = params.get("pct_of_charges")
            pd = params.get("per_diem_dollars")
            if not (thr and 15_000 <= thr <= 5_000_000):
                continue
            if cat in ("stop_loss_first_dollar", "stop_loss_excess_only"):
                if not (pct and 5.0 <= pct <= 100.0):
                    continue
            if cat == "stop_loss_to_per_diem":
                if not (pd and 500 <= pd <= 100_000):
                    continue
            return {
                "category": cat,
                "threshold_dollars": round(thr, 2),
                "pct_of_charges": round(pct, 2) if pct is not None else None,
                "per_diem_dollars": round(pd, 2) if pd is not None else None,
                "max_cap_dollars": None,
                "source": f"regex:{rule_name}",
            }
    return None


def extract_numbers_in_text(text: str) -> list[float]:
    nums = []
    for m in re.finditer(r"\$?\s*(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)", text):
        try:
            nums.append(float(m.group(1).replace(",", "")))
        except ValueError:
            pass
    return nums


def number_appears_verbatim(val: float, nums: list[float], tol: float = 0.05) -> bool:
    for n in nums:
        if abs(n - val) <= max(tol, val * 1e-4):
            return True
    return False


def validate_compiled_against_text(text: str, comp: dict) -> tuple[bool, str]:
    """Strict deterministic check: every extracted parameter must appear verbatim in text."""
    cat = comp.get("category")
    if cat not in ("stop_loss_first_dollar", "stop_loss_excess_only", "stop_loss_to_per_diem"):
        return False, "not_stop_loss"
    if UNPARSEABLE_RE.search(text):
        return False, "unparseable_kw"

    nums = extract_numbers_in_text(text)
    thr = comp.get("threshold_dollars")
    if thr is None:
        return False, "missing_threshold"
    try:
        thr = float(thr)
    except Exception:
        return False, "bad_threshold"
    if not (15_000 <= thr <= 5_000_000):
        return False, "threshold_out_of_range"
    if not number_appears_verbatim(thr, nums, tol=1.0):
        return False, "threshold_not_verbatim"

    if cat in ("stop_loss_first_dollar", "stop_loss_excess_only"):
        pct = comp.get("pct_of_charges")
        if pct is None:
            return False, "missing_pct"
        try:
            pct = float(pct)
        except Exception:
            return False, "bad_pct"
        if not (5.0 <= pct <= 100.0):
            return False, "pct_out_of_range"
        is_disc = bool(comp.get("is_discount_wording"))
        ok_pct = number_appears_verbatim(pct, nums, tol=0.1) or (
            is_disc and number_appears_verbatim(round(100.0 - pct, 2), nums, tol=0.1)
        )
        if not ok_pct:
            return False, "pct_not_verbatim"
    elif cat == "stop_loss_to_per_diem":
        if "in addition to" in text.lower():
            return False, "per_diem_addon_not_switch"
        pd = comp.get("per_diem_dollars")
        if pd is None:
            return False, "missing_per_diem"
        try:
            pd = float(pd)
        except Exception:
            return False, "bad_per_diem"
        if not (500 <= pd <= 100_000):
            return False, "per_diem_out_of_range"
        if not number_appears_verbatim(pd, nums, tol=1.0):
            return False, "per_diem_not_verbatim"

    return True, "ok"


class TokenManager:
    def __init__(self):
        self._lock = threading.Lock()
        self._token = ""
        self._ts = 0.0

    def get(self, force: bool = False) -> str:
        with self._lock:
            now = time.time()
            if force or not self._token or (now - self._ts) > 2400:
                creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
                creds.refresh(google.auth.transport.requests.Request())
                self._token = creds.token
                self._ts = now
            return self._token


def call_vertex_json(model: str, system_prompt: str, items: list[dict], tm: TokenManager, retries: int = 4) -> tuple[list[dict], dict]:
    url = (
        f"https://aiplatform.googleapis.com/v1/projects/{PROJECT_ID}/locations/{LOCATION}"
        f"/publishers/google/models/{model}:generateContent"
    )
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": json.dumps(items, ensure_ascii=False)}]}],
        "generationConfig": {
            "temperature": 0.0,
            "responseMimeType": "application/json",
            "maxOutputTokens": 16384,
        },
    }
    last_err = ""
    for attempt in range(retries):
        try:
            tok = tm.get(force=(attempt > 0 and "401" in last_err))
            r = requests.post(
                url,
                headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                json=payload,
                timeout=180,
            )
            if r.status_code in (429, 500, 502, 503, 504):
                last_err = f"HTTP {r.status_code}"
                time.sleep(min(20, 2 ** (attempt + 1) + random.random()))
                continue
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:260]}")
            body = r.json()
            usage = body.get("usageMetadata", {})
            cands = body.get("candidates", [])
            if not cands:
                raise RuntimeError("No candidates")
            txt = "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", [])).strip()
            if txt.startswith("```"):
                txt = re.sub(r"^```(?:json)?\s*", "", txt)
                txt = re.sub(r"\s*```$", "", txt)
            parsed = json.loads(txt)
            if not isinstance(parsed, list):
                raise RuntimeError("Expected JSON list")
            return parsed, {
                "prompt": int(usage.get("promptTokenCount", 0)),
                "cand": int(usage.get("candidatesTokenCount", 0)),
                "thought": int(usage.get("thoughtsTokenCount", 0)),
            }
        except Exception as ex:
            last_err = f"{type(ex).__name__}: {str(ex)[:180]}"
            time.sleep(min(15, 2 ** attempt + random.random()))
    raise RuntimeError(f"Vertex failed after {retries} retries: {last_err}")


def compute_usd(model: str, u: dict) -> float:
    p = PRICING_PER_M[model]
    return (u["prompt"] / 1e6) * p["input"] + ((u["cand"] + u["thought"]) / 1e6) * p["output"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default=str(RAW_DIR / "stoploss_national_v2.jsonl.gz"))
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--batch-size", type=int, default=25)
    ap.add_argument("--neon-sample", type=int, default=200)
    args = ap.parse_args()

    in_path = Path(args.input)
    opener = gzip.open if str(in_path).endswith(".gz") else open
    hospitals = []
    with opener(in_path, "rt", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                hospitals.append(json.loads(line))
    print(f"Loaded {len(hospitals):,} clinical hospitals from {in_path.name}")

    # 1. Collect all unique rule_signatures nationwide
    sig_counts = Counter()
    sig_templates = {}
    for h in hospitals:
        for c in h.get("contracts") or []:
            sig = c["rule_signature"]
            sig_counts[sig] += 1
            sig_templates[sig] = c["template_key"]

    unique_sigs = [s for s, _ in sig_counts.most_common()]
    print(f"Total hospital x payer contract groups: {sum(sig_counts.values()):,} -> {len(unique_sigs):,} unique rule signatures")

    # 2. Step 1: Deterministic exact regex fast-path
    compiled: dict[str, dict] = {}
    regex_hits = 0
    unparseable_skips = 0
    for sig in unique_sigs:
        if UNPARSEABLE_RE.search(sig):
            compiled[sig] = {"category": "not_stop_loss", "source": "skip:unparseable"}
            unparseable_skips += 1
            continue
        rx = try_regex_parse(sig)
        if rx:
            ok, why = validate_compiled_against_text(sig, rx)
            if ok:
                compiled[sig] = rx
                regex_hits += 1

    print(f"Regex fast-path compiled: {regex_hits:,} | Unparseable skipped: {unparseable_skips:,}")

    # Load Flash checkpoint if resuming
    ckpt_path = RAW_DIR / "stoploss_flash_compiled.jsonl"
    if ckpt_path.exists():
        with open(ckpt_path, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    obj = json.loads(line)
                    if obj["sig"] not in compiled:
                        compiled[obj["sig"]] = obj["result"]

    todo_sigs = [s for s in unique_sigs if s not in compiled]
    print(f"Remaining unique signatures for Vertex gemini-3.8-flash: {len(todo_sigs):,}")

    tm = TokenManager()
    flash_usage = {"prompt": 0, "cand": 0, "thought": 0}
    flash_errs = 0

    if todo_sigs:
        batches = [todo_sigs[i : i + args.batch_size] for i in range(0, len(todo_sigs), args.batch_size)]
        t0 = time.time()
        lock = threading.Lock()
        done_b = 0

        def run_batch(b_sigs: list[str]):
            items = [{"id": i, "text": s[:1200]} for i, s in enumerate(b_sigs)]
            res, u = call_vertex_json("gemini-3.8-flash", FLASH_PROMPT, items, tm)
            return b_sigs, res, u

        with open(ckpt_path, "a", encoding="utf-8") as fout:
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                futs = {pool.submit(run_batch, b): bi for bi, b in enumerate(batches)}
                for fut in as_completed(futs):
                    try:
                        b_sigs, res_list, u = fut.result()
                        by_id = {int(x["id"]): x for x in res_list if isinstance(x, dict) and "id" in x}
                        with lock:
                            for k in flash_usage:
                                flash_usage[k] += u[k]
                            for idx, sig in enumerate(b_sigs):
                                r = by_id.get(idx) or {"category": "not_stop_loss", "reason": "missing_output"}
                                r["source"] = "gemini-3.8-flash"
                                compiled[sig] = r
                                fout.write(json.dumps({"sig": sig, "result": r}, ensure_ascii=False) + "\n")
                            fout.flush()
                            done_b += 1
                            if done_b % 20 == 0 or done_b == len(batches):
                                usd = compute_usd("gemini-3.8-flash", flash_usage)
                                print(f"  Flash [{done_b}/{len(batches)} batches] | ${usd:.2f} | {(time.time()-t0):.0f}s", flush=True)
                    except Exception as ex:
                        with lock:
                            flash_errs += 1
                            print(f"  Flash batch err: {ex}", flush=True)

    flash_usd = compute_usd("gemini-3.8-flash", flash_usage)
    print(f"Flash compilation done (${flash_usd:.2f}, {flash_errs} batch errors).")

    # 3. Deterministic verbatim verification across ALL compiled signatures
    valid_sigs: dict[str, dict] = {}
    drop_reasons = Counter()
    for sig, comp in compiled.items():
        ok, why = validate_compiled_against_text(sig, comp)
        if ok:
            valid_sigs[sig] = comp
        else:
            drop_reasons[why] += 1

    print(f"Deterministically validated stop-loss signatures: {len(valid_sigs):,} | Drop breakdown: {dict(drop_reasons)}")
    print("Valid signature categories:", dict(Counter(v["category"] for v in valid_sigs.values())))

    # 4. Stratified Gemini 4 Neon QA audit across top templates + random sample
    neon_usage = {"prompt": 0, "cand": 0, "thought": 0}
    neon_ckpt = RAW_DIR / "stoploss_neon_qa.jsonl"
    neon_verdicts = {}
    if neon_ckpt.exists():
        with open(neon_ckpt, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    o = json.loads(line)
                    neon_verdicts[o["sig"]] = o

    # Pick top 100 highest-volume valid signatures + 100 stratified random across all 3 categories
    valid_sorted = sorted(valid_sigs.keys(), key=lambda s: -sig_counts[s])
    qa_pool = list(valid_sorted[: min(100, len(valid_sorted))])
    qa_set = set(qa_pool)
    rng = random.Random(42)
    for cat in ("stop_loss_to_per_diem", "stop_loss_excess_only", "stop_loss_first_dollar"):
        cat_sigs = [s for s in valid_sorted if valid_sigs[s]["category"] == cat and s not in qa_set]
        rng.shuffle(cat_sigs)
        take = cat_sigs[:40]
        qa_pool.extend(take)
        qa_set.update(take)
    qa_pool = qa_pool[: args.neon_sample]
    qa_todo = [s for s in qa_pool if s not in neon_verdicts]

    if qa_todo:
        print(f"Running Gemini 4 Neon QA audit on {len(qa_todo)} signatures...")
        q_batches = [qa_todo[i : i + 15] for i in range(0, len(qa_todo), 15)]
        with open(neon_ckpt, "a", encoding="utf-8") as fout:
            with ThreadPoolExecutor(max_workers=8) as pool:
                def run_qa(bs: list[str]):
                    items = []
                    for i, s in enumerate(bs):
                        c = valid_sigs[s]
                        items.append({
                            "id": i,
                            "text": s[:1200],
                            "category": c["category"],
                            "threshold_dollars": c.get("threshold_dollars"),
                            "pct_of_charges": c.get("pct_of_charges"),
                            "per_diem_dollars": c.get("per_diem_dollars"),
                        })
                    res, u = call_vertex_json("gemini-4-neon", NEON_QA_PROMPT, items, tm)
                    return bs, res, u

                for fut in as_completed([pool.submit(run_qa, b) for b in q_batches]):
                    bs, res_list, u = fut.result()
                    for k in neon_usage:
                        neon_usage[k] += u[k]
                    by_id = {int(x["id"]): x for x in res_list if isinstance(x, dict) and "id" in x}
                    for i, s in enumerate(bs):
                        v = by_id.get(i) or {"pass": False, "issue": "missing"}
                        rec = {"sig": s, "template": sig_templates[s], "pass": bool(v.get("pass")), "issue": v.get("issue", "")}
                        neon_verdicts[s] = rec
                        fout.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    fout.flush()

    neon_usd = compute_usd("gemini-4-neon", neon_usage)
    qa_checked = [neon_verdicts[s] for s in qa_pool if s in neon_verdicts]
    qa_pass_n = sum(1 for x in qa_checked if x["pass"])
    qa_pct = round(qa_pass_n / max(len(qa_checked), 1) * 100, 1)
    print(f"Neon QA audit: {qa_pass_n}/{len(qa_checked)} passed ({qa_pct}%) | ${neon_usd:.2f}")

    # Drop any signature or template that failed Neon QA!
    failed_sigs = {s for s, v in neon_verdicts.items() if not v["pass"]}
    failed_tmpls = Counter(v["template"] for v in neon_verdicts.values() if not v["pass"])
    passed_tmpls = Counter(v["template"] for v in neon_verdicts.values() if v["pass"])
    # Ban a template if Neon rejected it more often than it passed it
    banned_tmpls = {t for t, fc in failed_tmpls.items() if fc > passed_tmpls.get(t, 0)}
    print(f"Excluded {len(failed_sigs)} failed signatures and {len(banned_tmpls)} bad templates via Neon QA.")

    # 5. Assemble clean national contracts dataset
    # Import clean formatting helpers from build_site
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    import build_site as bs

    # Also check Medical City / HCA per-diem rows that slipped in under empty/other methodology
    # (when base is under $4,000 AND per_diem is > base on a major inpatient DRG, it's usually a per-diem base row)
    # Enforce per-hospital x payer x category deduplication cleanly for the web lookup (keeping top 1 representative
    # contract per (hospital, state, payer, category) so 1 hospital doesn't flood 115 DRG-specific rows!)
    def norm_hosp_key(name: str) -> str:
        s = re.sub(r",?\s+(ltd|inc|llc|lp|llp)\.?\b", "", name.lower())
        s = re.sub(r"\bst\.?\s+", "st ", s)
        s = re.sub(r"[^a-z0-9]+", " ", s).strip()
        return s

    # Clean up trailing LTD on hospital names too
    def tidy_hosp(name: str) -> str:
        s = bs.clean_hospital_name(name)
        s = re.sub(r",?\s+LTD\.?$", "", s, flags=re.I)
        s = re.sub(r"\bSt\s+", "St. ", s)
        return s.strip(" ,")

    contracts_out = []
    seen_dedup = set()
    flat_csv_rows = []
    next_id = 1

    for h in hospitals:
        if h.get("error"):
            continue
        state = (h.get("state") or h.get("meta", {}).get("mrf_state") or "").strip().upper()
        if state not in US_STATES:
            continue
        hosp_name = tidy_hosp(h.get("display_name") or h.get("meta", {}).get("mrf_hospital_name") or "")
        if not hosp_name:
            continue
        city = bs.clean_city(h.get("city") or h.get("meta", {}).get("mrf_city") or "")
        ownership = (h.get("cms_ownership") or "Unknown").strip() or "Unknown"
        ctype = (h.get("cms_hospital_type") or "").strip()
        is_cah = "critical access" in ctype.lower()
        system = (h.get("health_system") or "Independent / Regional").strip()
        mrf_url = (h.get("meta", {}).get("mrf_url") or "").strip()
        mrf_updated = (h.get("meta", {}).get("last_updated_on") or "").strip()

        for c in h.get("contracts") or []:
            sig = c["rule_signature"]
            if sig not in valid_sigs or sig in failed_sigs or sig_templates.get(sig) in banned_tmpls:
                continue
            comp = valid_sigs[sig]
            cat = comp["category"]
            thr = round(float(comp["threshold_dollars"]), 2)
            pct = round(float(comp["pct_of_charges"]), 2) if comp.get("pct_of_charges") is not None else None
            pd = round(float(comp["per_diem_dollars"]), 2) if comp.get("per_diem_dollars") is not None else None
            cap = round(float(comp["max_cap_dollars"]), 2) if comp.get("max_cap_dollars") is not None else None

            payer_disp = bs.clean_payer_display(c.get("payer_name") or "")
            if not payer_disp:
                continue
            if "regence" in payer_disp.lower() or "blue shield – id" in payer_disp.lower():
                payer_disp = "Regence BlueShield"
            payer_grp = bs.clean_payer_group(c.get("payer_group") or "", payer_disp)

            # Extract fallback embedded base rate from Experian/Craneware trace when standard_charge_dollar is NULL
            emb_m = EMBEDDED_TRACE_BASE_RE.search(c.get("verbatim_clause") or sig)
            emb_base_fallback = _num(emb_m.group(1)) if emb_m else None

            # Filter procedures for clinical hygiene (now also supporting APR-DRG / DRG and NULL-base contracts!)
            clean_procs = []
            seen_codes = set()
            for d in c.get("drgs") or []:
                code = str(d.get("code") or "").strip()
                if not code or code in seen_codes:
                    continue
                if is_cah and code in QUATERNARY_DRGS:
                    continue
                if "per diem" in (d.get("meth") or "").lower():
                    continue
                raw_b = d.get("base")
                base = float(raw_b) if raw_b is not None else emb_base_fallback
                if base is not None:
                    if not (500 <= base <= 1_500_000):
                        continue
                    if cat == "stop_loss_to_per_diem" and base < 5000 and pd and pd > base * 1.4:
                        continue
                    if thr <= base:
                        continue
                    if cat == "stop_loss_first_dollar" and pct and (pct / 100.0) * thr < base * 0.5:
                        continue
                else:
                    # Without a listed base rate, excess-only cannot be summed into a total,
                    # whereas first-dollar and switch-to-daily are 100% computable over threshold!
                    if cat == "stop_loss_excess_only":
                        continue
                seen_codes.add(code)
                ctype_code = (d.get("code_type") or "MS-DRG").strip()
                pname = bs.clean_procedure_name(code if ctype_code == "MS-DRG" else "", d.get("desc") or "")
                if not pname:
                    pname = f"Inpatient admission ({ctype_code} {code})"
                pgroup = bs.procedure_group(code if ctype_code == "MS-DRG" else "", pname)
                med = d.get("med")
                corrob = bool(med and base and med > base * 1.05)
                clean_procs.append({
                    "code": code,
                    "name": pname,
                    "group": pgroup,
                    "base": round(base, 2) if base is not None else None,
                    "med": round(float(med), 2) if med else None,
                    "cnt": d.get("cnt") or "",
                    "corrob": corrob,
                })

            if not clean_procs:
                continue

            preferred_groups = {
                "Heart surgery & heart attack": 0,
                "Pneumonia": 1,
                "Sepsis & ICU ventilation": 2,
                "Bowel & abdominal surgery": 3,
                "Childbirth & C-section": 4,
                "Joint & spine surgery": 5,
                "Stroke & brain hemorrhage": 6,
                "Newborn intensive care": 7,
                "Transplants & other": 8,
            }
            clean_procs.sort(key=lambda p: (0 if p["corrob"] else 1, preferred_groups.get(p["group"], 9), p["code"]))

            # Collapse DRG-specific duplicate rows under the same (hospital, state, payer, category)
            # keeping the highest-coverage / best-corroborated contract per (hospital, payer, category)
            dedup_key = (norm_hosp_key(hosp_name), state, payer_disp.lower(), cat, round(thr), round(pct or 0, 1), round(pd or 0))
            if dedup_key in seen_dedup:
                continue
            seen_dedup.add(dedup_key)

            rec = {
                "id": next_id,
                "oria_id": h["oria_id"],
                "hospital": hosp_name,
                "city": city,
                "state": state,
                "system": system,
                "ownership": ownership,
                "hospital_type": ctype,
                "payer": payer_disp,
                "payer_group": payer_grp,
                "plan": html_lib.unescape((c.get("plan_name") or "").strip()),
                "category": cat,
                "threshold": thr,
                "pct": pct,
                "per_diem": pd,
                "max_cap": cap,
                "drg_count": int(c.get("drg_count") or len(clean_procs)),
                "procs": clean_procs,
                "field": c.get("field") or "",
                "updated": mrf_updated,
                "mrf_url": mrf_url,
                "verbatim": c.get("verbatim_clause") or sig,
                "compiler": comp.get("source") or "",
            }
            contracts_out.append(rec)
            next_id += 1

            for p in clean_procs:
                flat_csv_rows.append({
                    "contract_id": rec["id"],
                    "hospital": hosp_name,
                    "city": city,
                    "state": state,
                    "health_system": system,
                    "ownership": ownership,
                    "payer": payer_disp,
                    "payer_group": payer_grp,
                    "plan": rec["plan"],
                    "billing_code": p["code"],
                    "procedure": p["name"],
                    "procedure_group": p["group"],
                    "rule_type": bs.rule_type_label(cat),
                    "category": cat,
                    "listed_flat_price": p["base"],
                    "stop_loss_threshold": thr,
                    "stop_loss_pct": pct if pct is not None else "",
                    "stop_loss_per_diem": pd if pd is not None else "",
                    "past_median_paid": p["med"] if p["med"] is not None else "",
                    "reported_count": p["cnt"],
                    "mrf_field": rec["field"],
                    "mrf_updated": mrf_updated,
                    "mrf_url": mrf_url,
                    "verbatim_clause": rec["verbatim"],
                })

    # Build a clean de-spammed lookup index: up to 3 genuinely distinct plans/thresholds
    # per (hospital, state, payer, category) so distinct plans (e.g. PPO vs LocalPlus) stay visible
    # while per-DRG threshold spam (115 identical BCBS rows) collapses cleanly!
    by_hpc: dict[tuple, list[dict]] = defaultdict(list)
    for rec in contracts_out:
        k = (norm_hosp_key(rec["hospital"]), rec["state"], rec["payer"].lower(), rec["category"])
        by_hpc[k].append(rec)

    def score_rec(r):
        has_cor = 1 if any(p["corrob"] for p in r["procs"]) else 0
        has_base = 1 if any(p["base"] is not None for p in r["procs"]) else 0
        return (has_cor, has_base, len(r["procs"]), r["drg_count"], -r["threshold"])

    lookup_contracts = []
    for grp_recs in by_hpc.values():
        grp_recs.sort(key=score_rec, reverse=True)
        # Keep up to 3 distinct plan/threshold combos (only if plan name or pct/pd genuinely differs, not DRG-only clones)
        kept_here = []
        seen_plans = set()
        for r in grp_recs:
            # Avoid adding DRG-specific clones that all share the same plan name and same pct/pd
            pkey = ((r["plan"] or "").lower(), round(r["pct"] or 0, 1), round(r["per_diem"] or 0))
            if kept_here and pkey in seen_plans:
                continue
            kept_here.append(r)
            seen_plans.add(pkey)
            if len(kept_here) >= 3:
                break
        lookup_contracts.extend(kept_here)
    print(f"De-spammed hospital x insurer x plan lookup contracts: {len(lookup_contracts):,} (from {len(contracts_out):,} raw rule groups)")

    h_cnt = len({(c["hospital"].lower(), c["state"]) for c in contracts_out})
    st_cnt = len({c["state"] for c in contracts_out})
    cat_cnts = Counter(c["category"] for c in contracts_out)
    corrob_cnt = sum(1 for c in contracts_out if any(p["corrob"] for p in c["procs"]))

    print(
        f"\nFINAL NATIONAL STOP-LOSS DATASET:\n"
        f"  Unique hospital x insurer stop-loss contracts: {len(contracts_out):,}\n"
        f"  Expanded hospital x insurer x procedure rows:  {len(flat_csv_rows):,}\n"
        f"  Unique hospitals: {h_cnt:,} across {st_cnt} states+DC\n"
        f"  Categories: {dict(cat_cnts)}\n"
        f"  Contracts with past claims median > base: {corrob_cnt:,}\n"
        f"  Neon QA precision: {qa_pct}% ({qa_pass_n}/{len(qa_checked)})\n"
        f"  Vertex AI spend: Flash=${flash_usd:.2f}, Neon=${neon_usd:.2f} (Total=${flash_usd+neon_usd:.2f})"
    )

    (DATA_DIR / "stop_loss_contracts.json").write_text(
        json.dumps(lookup_contracts, separators=(",", ":"), ensure_ascii=False), encoding="utf-8"
    )

    if flat_csv_rows:
        with open(DATA_DIR / "stop_loss_contracts.csv", "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(flat_csv_rows[0].keys()))
            w.writeheader()
            w.writerows(flat_csv_rows)

    summary = {
        "unique_contracts": len(contracts_out),
        "expanded_procedure_rows": len(flat_csv_rows),
        "unique_hospitals": h_cnt,
        "states_covered": st_cnt,
        "categories": dict(cat_cnts),
        "claims_corroborated_contracts": corrob_cnt,
        "neon_qa": {
            "audited": len(qa_checked),
            "passed": qa_pass_n,
            "precision_pct": qa_pct,
            "failed_samples": [x for x in qa_checked if not x["pass"]][:20],
        },
        "spend_usd": {
            "flash": round(flash_usd, 2),
            "neon": round(neon_usd, 2),
            "total": round(flash_usd + neon_usd, 2),
        },
    }
    (DATA_DIR / "stop_loss_audit_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"Saved data/stop_loss_contracts.json, data/stop_loss_contracts.csv, and data/stop_loss_audit_summary.json")


if __name__ == "__main__":
    main()
