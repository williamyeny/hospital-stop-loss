#!/usr/bin/env python3
"""
Stage 4: Deterministic pricing-rule simulator + 100% Gemini 4 Neon fact-check audit.

1. Reads all cleanly parsed US hospitals + Tier-2 exact verbatim compiled rules.
2. Evaluates realistic, standardized patient complication scenarios in pure Python
   (strictly enforcing hospital-type ghost-rate hygiene).
3. Selects a diverse, nationwide slate of ~550 high-impact hospital price shocks
   spanning as many US states, hospital systems, payers, and rule types as exist.
4. Sends 100% of candidate shocks to Gemini 4 Neon for independent verbatim math,
   clause-semantics, cap/lesser-of, and clinical ghost-rate verification.
5. Exports ONLY Neon-verified shocks + compact national/state/ownership summaries
   to committed data/ files for the interactive static web explorer and open downloads.
"""

import argparse
import csv
import gzip
import json
import math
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

PROJECT_ID = os.environ.get("GCP_PROJECT_ID", "")
LOCATION = "global"
NEON_PRICE = {"input": 3.00, "output": 15.00}

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA",
    "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD",
    "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
    "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC",
    "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC",
}

NON_ACUTE_KEYWORDS = (
    "psychiatric", "behavioral", "rehabilitation", "rehab", "mental health",
    "specialty/behavioral", "long-term", "rural emergency", "encompass",
    "acadia", "addiction", "recovery", "freestanding", "urgent care",
    "kindred hospital", "select specialty", "pam health", "cornerstone specialty",
)

# Quaternary DRGs that small Critical Access Hospitals (<=25 beds) do NOT perform
QUATERNARY_DRGS = {
    "001", "002", "003", "004", "005", "006", "007", "008", "010", "011", "012",
    "013", "014", "015", "016", "017", "018", "019", "020", "021", "022", "023",
    "024", "025", "026", "027", "215", "216", "217", "218", "219", "220", "221",
    "231", "232", "233", "234", "235", "236", "266", "267", "650", "651", "652",
}

CHILDBIRTH_DRGS = {"765", "766", "767", "768", "783", "784", "785", "786", "787", "788", "805", "806", "807"}
NICU_DRGS = {"789", "790", "791", "792", "793", "794", "795"}
IMPLANT_DRGS = {
    "216", "219", "220", "221", "222", "223", "224", "225", "226", "227", "228", "229",
    "231", "232", "233", "234", "242", "243", "244", "246", "247", "248", "249", "250", "251",
    "266", "267", "453", "454", "455", "459", "460", "466", "467", "468", "469", "470",
    "471", "472", "473", "480", "481", "482", "483", "518", "519", "520",
}
MARQUEE_DRGS = CHILDBIRTH_DRGS | NICU_DRGS | IMPLANT_DRGS | {
    "280", "281", "282", "870", "871", "872", "329", "330", "331",
    "338", "339", "340", "341", "342", "343", "417", "418", "419",
    "061", "062", "063", "064", "065", "066", "193", "194", "195", "207", "208",
    "003", "004",
}

NEON_VERIFIER_PROMPT = """You are a senior investigative healthcare data journalist and medical billing actuary fact-checking hospital price-shock examples before publication.

You will receive a JSON array of candidate hospital price-shock records. Each record contains:
- Hospital name, city, state, CMS hospital type, ownership
- Insurance payer, plan, billing code (MS-DRG / CPT), procedure description
- The EXACT VERBATIM free-text clause from the hospital's official CMS Machine-Readable File (MRF)
- The naive listed dollar rate (`negotiated_dollar`) and any hospital-reported v3 allowed-amount stats (`median_amount`, `percentile_90th`, `count`)
- Our simulated realistic complication scenario inputs (`length_of_stay_days`, `total_billed_charges`, `implant_billed_charges`)
- Our deterministic Python calculation (`compiled_contract_price`, `delta_dollars`, `delta_pct`, and `formula_trace`)

For EACH candidate (matching `id`), strictly audit ALL FOUR checks:
1. VERBATIM PARAMETER ACCURACY: Do the exact numbers in our formula (dollar threshold, percentage, included days, per-diem rate, carve-out threshold/%) appear verbatim in the clause text? Did we correctly distinguish FIRST-DOLLAR stop-loss ("entire claim paid at X% of charges") vs EXCESS-ONLY outlier ("base rate + X% of charges exceeding $T") vs STOP-LOSS-TO-PER-DIEM vs CASE-RATE-PLUS-PER-DIEM vs TIERED-PER-DIEM? Did we ignore a "lesser of", "not to exceed", or ceiling cap that would invalidate the shock? Did we mistake a per-diem rate for a flat case rate, or vice versa?
2. ARITHMETIC EXACTNESS: Does our `compiled_contract_price` match the exact math implied by the verbatim clause and scenario inputs?
3. CLINICAL & GHOST-RATE PLAUSIBILITY: Is it clinically plausible that THIS hospital performs THIS procedure? Reject obvious ghost rates (e.g., psychiatric/rehab/orthopedic/specialty-only hospitals listing childbirth or heart surgery, 25-bed Critical Access Hospitals listing ECMO/transplants/open-heart bypass, or CMS documentation placeholder payers like "Platform Health Insurance" / "Region Health Insurance"). Also reject if the scenario LOS or billed charges are wildly unrealistic for that procedure/hospital!
4. CLARITY & NON-AMBIGUITY: Is the clause self-contained and unambiguous enough to defend publicly in a newspaper article? If the clause requires an unlisted external fee schedule, unknown cost-to-charge ratio, unknown invoice cost, or contradicts itself, mark `verified: false`!

Return a JSON array with one object per input item:
- `id`: integer matching input id
- `verified`: boolean (`true` ONLY if ALL 4 checks pass cleanly with zero defects!)
- `failure_reason`: string (`""` if verified, otherwise one of: `"formula_misinterpretation"`, `"ignored_cap_or_lesser_of"`, `"per_diem_vs_case_rate_confusion"`, `"missing_external_param"`, `"arithmetic_mismatch"`, `"ghost_rate_mismatch"`, `"unrealistic_scenario"`, `"cms_placeholder_text"`, `"ambiguous_clause"`)
- `failure_detail`: short specific explanation if `verified` is false, else `""`
- `verified_category`: one of `"stop_loss_first_dollar"`, `"stop_loss_excess_only"`, `"stop_loss_to_per_diem"`, `"case_rate_plus_per_diem"`, `"tiered_per_diem"`, `"implant_or_drug_carveout"`, `"percent_of_billed_charges"`
- `plain_english_summary`: if verified, write 1 to 2 crisp, plain-English sentences explaining what happens to the bill for a normal reader (no healthcare jargon, no em dashes, no promotional language; state the concrete trigger and dollar effect directly). If not verified, `""`.

Return ONLY a valid JSON array. No markdown fences."""


def is_clinical_hospital(h: dict) -> bool:
    ctype = (h.get("cms_hospital_type") or "").lower()
    name = f"{h.get('display_name', '')} {h.get('hospital_name', '')}".lower()
    if any(k in ctype for k in NON_ACUTE_KEYWORDS):
        return False
    if any(k in name for k in NON_ACUTE_KEYWORDS):
        return False
    return True


def is_ghost_rate_pair(h: dict, sample: dict, clause_text: str) -> tuple[bool, str]:
    """Deterministic ghost-rate hygiene filter before simulation."""
    ctype = (h.get("cms_hospital_type") or "").lower()
    name = f"{h.get('display_name', '')} {h.get('hospital_name', '')}".lower()
    drg = (sample.get("ms_drg") or "").strip().zfill(3) if sample.get("ms_drg") else ""
    desc = (sample.get("description") or "").lower()
    payer = (sample.get("payer_name") or "").lower()
    txt_l = clause_text.lower()

    # Reject CMS sample dummy payers
    if any(p in txt_l or p in payer for p in ("platform health insurance", "region health insurance", "sample payer")):
        return True, "cms_placeholder"

    # Reject non-clinical facilities
    if not is_clinical_hospital(h):
        return True, "non_acute_facility"

    # Reject psych/rehab DRGs or descriptions
    if any(w in desc for w in ("psychos", "psychiatric", "depressive", "rehabilitation", "detox", "alcohol/drug", "mental")):
        return True, "psych_or_rehab_service"

    # Reject quaternary DRGs at Critical Access Hospitals (<=25 beds)
    if "critical access" in ctype and drg in QUATERNARY_DRGS:
        return True, "cah_quaternary_ghost"
    if "critical access" in ctype and any(w in desc for w in ("transplant", "ecmo", "heart assist", "craniotomy", "valve", "coronary bypass", "aortic")):
        return True, "cah_quaternary_ghost"

    # Reject childbirth/NICU at specialty ortho/heart/cancer/surgical-only hospitals
    if drg in (CHILDBIRTH_DRGS | NICU_DRGS) or any(w in desc for w in ("cesarean", "c-section", "vaginal delivery", "neonate", "prematurity")):
        if any(w in name for w in ("heart hospital", "orthopedic", "spine hospital", "cancer", "eye", "surgical hospital", "surgery hospital", "veterans")):
            return True, "specialty_ob_ghost"

    # Reject adult-only procedures at Children's hospitals
    if "children" in ctype or "children's" in name or "pediatric" in name:
        if any(w in desc for w in ("prostate", "cesarean", "vaginal delivery", "hip replacement", "knee replacement", "coronary bypass", "carotid")):
            return True, "childrens_adult_ghost"

    return False, ""


def nice_round(val: float, step: int = 5000) -> float:
    return float(math.ceil(val / step) * step)


def pick_corroboration(sample: dict, listed: float) -> tuple[str, str]:
    med = sample.get("median_amount")
    p90 = sample.get("percentile_90th")
    cnt = str(sample.get("count") or "").strip()
    if p90 and p90 > listed * 1.15:
        return "corroborated_p90", f"Hospital-reported 90th percentile allowed amount (${p90:,.0f}) exceeds listed rate (${listed:,.0f})"
    if med and med > listed * 1.05:
        return "corroborated_median", f"Hospital-reported median allowed amount (${med:,.0f}) exceeds listed rate (${listed:,.0f})"
    if cnt and cnt not in ("0", "null", "None"):
        return "has_claims_history", f"Hospital reported active claims history (count: {cnt})"
    if med and med > 0:
        return "has_claims_history", f"Hospital reported median allowed amount (${med:,.0f})"
    if cnt == "0":
        return "zero_claims_lookback", "Hospital reported count = 0 in CMS lookback period"
    return "no_lookback_reported", "No CMS v3 claims count or percentiles published on this row"


def simulate_candidate(h: dict, field: str, clause_text: str, compiled: dict, sample: dict) -> dict | None:
    """
    Deterministically evaluate one concrete hospital clause + procedure sample
    and return a structured shock candidate (with slider parameters!) or None.
    """
    if compiled.get("clause_classification") != "executable_pricing_rule":
        return None
    if compiled.get("is_cms_placeholder_example"):
        return None

    params = compiled.get("executable_params") or {}
    mechs = set(compiled.get("mechanism_types") or [])
    txt_l = clause_text.lower()

    listed = sample.get("negotiated_dollar")
    if listed is None or listed <= 0:
        listed = params.get("base_rate_dollars")
    if listed is None or listed < 400 or listed > 1_500_000:
        return None
    listed = float(listed)

    gross = sample.get("gross_charge")
    gross = float(gross) if (gross is not None and gross > 0) else None

    drg = (sample.get("ms_drg") or "").strip().zfill(3) if sample.get("ms_drg") else ""
    desc = (sample.get("description") or "").strip()
    if not desc:
        return None

    # Guard: skip if text explicitly says "Not To Exceed" cap below listed or very ambiguous
    max_cap = params.get("max_cap_dollars")
    if max_cap is not None:
        try:
            max_cap = float(max_cap)
        except (TypeError, ValueError):
            max_cap = None

    # Helper to apply max_cap if explicitly present
    def apply_cap(val: float, trace: list[str]) -> float:
        if max_cap is not None and max_cap > 0 and val > max_cap:
            trace.append(f"Capped at contract ceiling of ${max_cap:,.2f}")
            return max_cap
        return val

    # === MECHANISM 1: STOP-LOSS FIRST-DOLLAR OR EXCESS OR TO-PER-DIEM ===
    sl_thresh = params.get("stop_loss_threshold_dollars")
    sl_pct = params.get("stop_loss_pct_of_charges")
    sl_pd = params.get("stop_loss_per_diem_dollars")
    sl_mode = (params.get("stop_loss_mode") or "").lower()

    if sl_thresh is not None:
        try:
            sl_thresh = float(sl_thresh)
        except (TypeError, ValueError):
            sl_thresh = None

    if sl_thresh is not None and 25_000 <= sl_thresh <= 2_000_000:
        # 1a) Stop-loss switches to per-diem rate
        if sl_pd is not None and sl_pct is None:
            try:
                sl_pd = float(sl_pd)
            except (TypeError, ValueError):
                sl_pd = None
            if sl_pd and 1_000 <= sl_pd <= 25_000:
                los = 5 if sl_thresh < 120_000 else (8 if sl_thresh < 300_000 else 12)
                billed = nice_round(sl_thresh * 1.15, 5000)
                pay = los * sl_pd
                trace = [
                    f"Listed contracted rate: ${listed:,.2f}",
                    f"Simulated {los}-day complication with ${billed:,.0f} billed charges (exceeds ${sl_thresh:,.2f} stop-loss trigger)",
                    f"Stop-loss switches stay to per-diem: {los} days x ${sl_pd:,.2f}/day = ${pay:,.2f}",
                ]
                pay = apply_cap(pay, trace)
                if pay >= listed * 1.25 and (pay - listed) >= 2_500:
                    return _pack_result(
                        category="stop_loss_to_per_diem",
                        scenario_title=f"{los}-day stay with ${billed:,.0f} billed charges",
                        scenario_inputs={"length_of_stay_days": los, "total_billed_charges": billed},
                        listed=listed, compiled_price=pay, trace=trace,
                        slider={
                            "mode": "charges_and_los",
                            "base_rate": round(listed, 2),
                            "threshold": round(sl_thresh, 2),
                            "per_diem_rate": round(sl_pd, 2),
                            "default_charges": billed,
                            "min_charges": max(10000, nice_round(sl_thresh * 0.4, 5000)),
                            "max_charges": nice_round(sl_thresh * 2.0, 10000),
                            "default_los": los,
                            "max_cap": max_cap,
                        },
                        params=params,
                    )

        # 1b) Stop-loss percent of charges (first-dollar OR excess-over-threshold)
        if sl_pct is not None:
            try:
                sl_pct = float(sl_pct)
            except (TypeError, ValueError):
                sl_pct = None
            if sl_pct and 10.0 <= sl_pct <= 95.0:
                # Carefully detect excess-only vs first-dollar from BOTH compiled mode and verbatim text
                is_excess = (
                    sl_mode == "excess_over_threshold"
                    or ("stop_loss_excess_only" in mechs and "stop_loss_first_dollar" not in mechs)
                    or any(
                        phrase in txt_l
                        for phrase in (
                            "charges in excess of", "amount in excess of", "charges exceeding",
                            "excess charges over", "charges above the threshold", "adds an outlier",
                            "in addition to the", "plus ", "over the threshold",
                        )
                    )
                )
                # Explicit first-dollar overrides ("entire claim", "first dollar", "all charges", "total charges", "supersede", "in lieu of")
                if any(p in txt_l for p in ("first dollar", "entire claim", "total % of charge", "all billed charges", "supersede", "in lieu of", "entire stay", "replaces the")):
                    if "in excess of" not in txt_l and "charges exceeding" not in txt_l:
                        is_excess = False

                if is_excess:
                    billed = nice_round(sl_thresh * 1.40, 10000)
                    excess = billed - sl_thresh
                    addon = excess * (sl_pct / 100.0)
                    pay = listed + addon
                    los = 8 if sl_thresh < 200_000 else (12 if sl_thresh < 500_000 else 18)
                    trace = [
                        f"Listed contracted base rate: ${listed:,.2f}",
                        f"Simulated complication with ${billed:,.0f} billed charges (${excess:,.2f} above ${sl_thresh:,.2f} threshold)",
                        f"Excess outlier add-on: ${listed:,.2f} + ({sl_pct:.2f}% x ${excess:,.2f} = ${addon:,.2f}) = ${pay:,.2f}",
                    ]
                    pay = apply_cap(pay, trace)
                    if pay >= listed * 1.25 and (pay - listed) >= 5_000:
                        return _pack_result(
                            category="stop_loss_excess_only",
                            scenario_title=f"High-acuity stay with ${billed:,.0f} billed charges",
                            scenario_inputs={"length_of_stay_days": los, "total_billed_charges": billed},
                            listed=listed, compiled_price=pay, trace=trace,
                            slider={
                                "mode": "charges_excess",
                                "base_rate": round(listed, 2),
                                "threshold": round(sl_thresh, 2),
                                "pct": round(sl_pct, 2),
                                "default_charges": billed,
                                "min_charges": max(20000, nice_round(sl_thresh * 0.5, 10000)),
                                "max_charges": nice_round(sl_thresh * 2.2, 25000),
                                "max_cap": max_cap,
                            },
                            params=params,
                        )
                else:
                    billed = nice_round(sl_thresh * 1.18, 10000)
                    pay = billed * (sl_pct / 100.0)
                    los = 7 if sl_thresh < 200_000 else (12 if sl_thresh < 600_000 else 18)
                    trace = [
                        f"Listed contracted case rate: ${listed:,.2f}",
                        f"Simulated complication with ${billed:,.0f} billed charges (exceeds ${sl_thresh:,.2f} first-dollar stop-loss trigger)",
                        f"First-dollar stop-loss replaces base rate: {sl_pct:.2f}% x ${billed:,.0f} = ${pay:,.2f}",
                    ]
                    pay = apply_cap(pay, trace)
                    if pay >= listed * 1.30 and (pay - listed) >= 8_000:
                        return _pack_result(
                            category="stop_loss_first_dollar",
                            scenario_title=f"Complicated stay with ${billed:,.0f} billed charges",
                            scenario_inputs={"length_of_stay_days": los, "total_billed_charges": billed},
                            listed=listed, compiled_price=pay, trace=trace,
                            slider={
                                "mode": "charges_first_dollar",
                                "base_rate": round(listed, 2),
                                "threshold": round(sl_thresh, 2),
                                "pct": round(sl_pct, 2),
                                "default_charges": billed,
                                "min_charges": max(20000, nice_round(sl_thresh * 0.5, 10000)),
                                "max_charges": nice_round(sl_thresh * 2.0, 25000),
                                "max_cap": max_cap,
                            },
                            params=params,
                        )

    # === MECHANISM 2: TIERED PER-DIEM ===
    tiers = params.get("tiered_per_diem_schedule")
    if isinstance(tiers, list) and len(tiers) >= 2:
        try:
            clean_tiers = []
            for t in tiers:
                sd = int(t["start_day"])
                ed = int(t["end_day"]) if t.get("end_day") is not None else None
                rt = float(t["rate_dollars"])
                if sd >= 1 and 200 <= rt <= 30_000:
                    clean_tiers.append({"start_day": sd, "end_day": ed, "rate_dollars": rt})
            clean_tiers.sort(key=lambda x: x["start_day"])
            if len(clean_tiers) >= 2 and clean_tiers[0]["start_day"] == 1 and clean_tiers[0]["end_day"]:
                d1_end = clean_tiers[0]["end_day"]
                r1 = clean_tiers[0]["rate_dollars"]
                r2 = clean_tiers[1]["rate_dollars"]
                # Only simulate tiered per-diem if it's a clear multi-day stay (e.g., d1_end <= 25)
                if 1 <= d1_end <= 25 and abs(listed - r1) <= max(50.0, r1 * 0.15):
                    los = min(30, d1_end + (5 if d1_end <= 5 else 6))
                    # Compute tiered sum
                    pay = 0.0
                    parts = []
                    for idx_t, t in enumerate(clean_tiers):
                        sd = t["start_day"]
                        ed = t["end_day"] if t["end_day"] is not None else 999
                        if los < sd:
                            break
                        days_in = min(los, ed) - sd + 1
                        if days_in > 0:
                            sub = days_in * t["rate_dollars"]
                            pay += sub
                            parts.append(f"{days_in}d x ${t['rate_dollars']:,.2f}/day")
                    trace = [
                        f"Listed Day-1 per-diem rate: ${listed:,.2f}/day",
                        f"Simulated {los}-day extended stay across tiered per-diem schedule: " + " + ".join(parts) + f" = ${pay:,.2f}",
                    ]
                    pay = apply_cap(pay, trace)
                    if pay >= listed * 2.5 and (pay - listed) >= 3_000:
                        return _pack_result(
                            category="tiered_per_diem",
                            scenario_title=f"{los}-day stay across escalating daily tiers",
                            scenario_inputs={"length_of_stay_days": los},
                            listed=listed, compiled_price=pay, trace=trace,
                            slider={
                                "mode": "tiered_los",
                                "base_rate": round(listed, 2),
                                "tiers": clean_tiers,
                                "default_los": los,
                                "min_los": 1,
                                "max_los": max(20, d1_end + 12),
                                "max_cap": max_cap,
                            },
                            params=params,
                        )
        except Exception:
            pass

    # === MECHANISM 3: CASE RATE + EXTRA-DAY PER DIEM ===
    inc_days = params.get("included_days")
    add_pd = params.get("additional_day_rate_dollars")
    if inc_days is not None and add_pd is not None and ({"case_rate_plus_per_diem", "tiered_per_diem"} & mechs):
        try:
            inc_days = int(inc_days)
            add_pd = float(add_pd)
        except (TypeError, ValueError):
            inc_days, add_pd = None, None
        if inc_days is not None and 1 <= inc_days <= 20 and add_pd is not None and 300 <= add_pd <= 25_000:
            # Guard: make sure listed rate is a multi-day case rate, not a tiny 1-day per diem mistakenly doubled
            if listed >= add_pd * 0.7:
                if inc_days <= 2:
                    los = 5
                elif inc_days <= 4:
                    los = 7
                elif inc_days <= 10:
                    los = inc_days + 5
                else:
                    los = inc_days + 6
                extra = los - inc_days
                addon = extra * add_pd
                pay = listed + addon
                trace = [
                    f"Listed base case rate (covers days 1-{inc_days}): ${listed:,.2f}",
                    f"Simulated {los}-day complicated stay ({extra} extra days beyond {inc_days}-day limit)",
                    f"Extra-day add-on: ${listed:,.2f} + ({extra} days x ${add_pd:,.2f}/day = ${addon:,.2f}) = ${pay:,.2f}",
                ]
                pay = apply_cap(pay, trace)
                if pay >= listed * 1.25 and (pay - listed) >= 2_000:
                    return _pack_result(
                        category="case_rate_plus_per_diem",
                        scenario_title=f"{los}-day stay ({extra} days beyond {inc_days}-day base rate)",
                        scenario_inputs={"length_of_stay_days": los},
                        listed=listed, compiled_price=pay, trace=trace,
                        slider={
                            "mode": "los_per_diem",
                            "base_rate": round(listed, 2),
                            "included_days": inc_days,
                            "per_diem_rate": round(add_pd, 2),
                            "default_los": los,
                            "min_los": 1,
                            "max_los": max(15, inc_days + 12),
                            "max_cap": max_cap,
                        },
                        params=params,
                    )

    # === MECHANISM 4: IMPLANT / HIGH-COST DRUG CARVE-OUT (BILLED CHARGES BASIS ONLY) ===
    c_thresh = params.get("carveout_threshold_dollars")
    c_pct = params.get("carveout_pct")
    c_basis = (params.get("carveout_basis") or "").lower()
    if "implant_or_drug_carveout" in mechs and c_pct is not None and c_basis == "billed_charges":
        try:
            c_pct = float(c_pct)
            c_thresh_f = float(c_thresh) if c_thresh is not None else 0.0
        except (TypeError, ValueError):
            c_pct, c_thresh_f = None, 0.0
        is_implant_proc = drg in IMPLANT_DRGS or any(w in desc.lower() for w in ("implant", "joint", "hip", "knee", "stent", "pacemaker", "defibrillator", "spine", "fusion", "valve", "prosthe", "ortho", "arthro"))
        has_addon_lang = any(w in txt_l for w in ("in addition", "carve", "paid separately", "separate reimbursement", "separately reimbursed", "plus ", "additional reimbursement", "add-on", "addon"))
        if c_pct and 15.0 <= c_pct <= 100.0 and 0 <= c_thresh_f <= 50_000 and is_implant_proc and has_addon_lang:
            implant_chg = max(18_000.0, nice_round(c_thresh_f * 1.8, 2000))
            if implant_chg <= 60_000 and implant_chg > c_thresh_f:
                is_excess_c = "excess" in txt_l or "above" in txt_l or "over " in txt_l
                addon = (implant_chg - c_thresh_f) * (c_pct / 100.0) if is_excess_c else implant_chg * (c_pct / 100.0)
                pay = listed + addon
                trace = [
                    f"Listed base surgical case rate: ${listed:,.2f}",
                    f"Simulated high-cost surgical implant billed at ${implant_chg:,.0f} (exceeds ${c_thresh_f:,.0f} carve-out threshold)",
                    f"Implant carve-out add-on: ${listed:,.2f} + ${addon:,.2f} ({c_pct:.1f}%) = ${pay:,.2f}",
                ]
                pay = apply_cap(pay, trace)
                if pay >= listed * 1.20 and (pay - listed) >= 3_000:
                    return _pack_result(
                        category="implant_or_drug_carveout",
                        scenario_title=f"Surgery with ${implant_chg:,.0f} high-cost implant carve-out",
                        scenario_inputs={"implant_billed_charges": implant_chg},
                        listed=listed, compiled_price=pay, trace=trace,
                        slider={
                            "mode": "implant_carveout",
                            "base_rate": round(listed, 2),
                            "threshold": round(c_thresh_f, 2),
                            "pct": round(c_pct, 2),
                            "excess_only": is_excess_c,
                            "default_implant": implant_chg,
                            "min_implant": 0,
                            "max_implant": max(60000, nice_round(implant_chg * 2.5, 5000)),
                            "max_cap": max_cap,
                        },
                        params=params,
                    )

    return None


def _pack_result(category, scenario_title, scenario_inputs, listed, compiled_price, trace, slider, params) -> dict:
    delta = round(compiled_price - listed, 2)
    pct = round(delta / listed * 100.0, 1)
    return {
        "category": category,
        "scenario_title": scenario_title,
        "scenario_inputs": scenario_inputs,
        "naive_listed_dollar": round(listed, 2),
        "compiled_contract_price": round(compiled_price, 2),
        "delta_dollars": delta,
        "delta_pct": pct,
        "formula_trace": trace,
        "slider_config": slider,
        "compiled_params": params,
    }


def get_token() -> str:
    creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    creds.refresh(google.auth.transport.requests.Request())
    return creds.token


def verify_batch_neon(batch: list[dict], token_ref: dict, retries: int = 3) -> tuple[list[dict], dict]:
    url = (
        f"https://aiplatform.googleapis.com/v1/projects/{PROJECT_ID}"
        f"/locations/{LOCATION}/publishers/google/models/gemini-4-neon:generateContent"
    )
    payload = [
        {
            "id": it["cand_id"],
            "hospital": f"{it['hospital_name']} ({it['city']}, {it['state']})",
            "cms_hospital_type": it["cms_hospital_type"],
            "cms_ownership": it["cms_ownership"],
            "birthing_friendly": it["cms_birthing_friendly"],
            "payer": it["payer_name"],
            "plan": it["plan_name"],
            "code": f"{it['code_type']} {it['billing_code']}".strip(),
            "procedure": it["procedure_description"],
            "mrf_field": it["mrf_field"],
            "verbatim_clause": it["verbatim_clause"][:1500],
            "naive_listed_dollar": it["naive_listed_dollar"],
            "gross_charge": it["gross_charge"],
            "reported_median_allowed": it["reported_median_allowed"],
            "reported_90th_allowed": it["reported_90th_allowed"],
            "reported_count": it["reported_count"],
            "proposed_category": it["category"],
            "scenario_title": it["scenario_title"],
            "scenario_inputs": it["scenario_inputs"],
            "compiled_contract_price": it["compiled_contract_price"],
            "delta_dollars": it["delta_dollars"],
            "delta_pct": it["delta_pct"],
            "formula_trace": it["formula_trace"],
        }
        for it in batch
    ]
    body = {
        "systemInstruction": {"parts": [{"text": NEON_VERIFIER_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": json.dumps(payload, ensure_ascii=False)}]}],
        "generationConfig": {
            "temperature": 0.0,
            "maxOutputTokens": 16384,
            "responseMimeType": "application/json",
            "thinkingConfig": {"thinkingLevel": "MEDIUM"},
        },
    }
    last_err = ""
    for attempt in range(retries):
        try:
            r = requests.post(
                url,
                headers={"Authorization": f"Bearer {token_ref['token']}", "Content-Type": "application/json"},
                json=body,
                timeout=180,
            )
            if r.status_code == 401:
                token_ref["token"] = get_token()
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                last_err = f"HTTP {r.status_code}"
                time.sleep(2 ** attempt + random.random())
                continue
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:240]}")
            data = r.json()
            usage = data.get("usageMetadata", {})
            raw = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"]).strip()
            if raw.startswith("```"):
                raw = re.sub(r"^```(?:json)?\s*", "", raw)
                raw = re.sub(r"\s*```$", "", raw)
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and "items" in parsed:
                parsed = parsed["items"]
            return parsed, {
                "prompt_tokens": int(usage.get("promptTokenCount", 0)),
                "candidate_tokens": int(usage.get("candidatesTokenCount", 0)),
                "thoughts_tokens": int(usage.get("thoughtsTokenCount", 0)),
            }
        except Exception as ex:
            last_err = f"{type(ex).__name__}: {str(ex)[:160]}"
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Neon verify batch failed: {last_err}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--national", default=str(RAW_DIR / "extracted_national.jsonl.gz"))
    ap.add_argument("--flagships", default=str(RAW_DIR / "extracted_flagships.jsonl"))
    ap.add_argument("--target-candidates", type=int, default=550, help="Diverse candidate shocks to verify 100%% with Neon")
    ap.add_argument("--neon-budget", type=float, default=20.0)
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()

    # Load Tier-2 exact verbatim compiled clauses
    t2_path = RAW_DIR / "tier2_exact_compiled.jsonl"
    tier2_map = {}
    with open(t2_path, "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            obj = json.loads(line)
            tier2_map[obj["_key"]] = obj["compiled"]
    print(f"Loaded {len(tier2_map):,} exact verbatim Tier-2 compiled rules")

    # Load hospitals
    nat_path = Path(args.national)
    if not nat_path.exists() and Path(str(nat_path).replace(".gz", "")).exists():
        nat_path = Path(str(nat_path).replace(".gz", ""))
    opener = gzip.open if str(nat_path).endswith(".gz") else open

    by_id = {}
    with opener(nat_path, "rt", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            obj = json.loads(line)
            if not obj.get("error") and (obj.get("stats") or {}).get("total_payer_rate_entries", 0) > 0:
                by_id[obj["oria_id"]] = obj
    if args.flagships and Path(args.flagships).exists():
        with open(args.flagships, "r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                obj = json.loads(line)
                if not obj.get("error") and (obj.get("stats") or {}).get("total_payer_rate_entries", 0) > 0:
                    rep = obj.get("replaces_oria_id")
                    if rep and rep in by_id:
                        del by_id[rep]
                    by_id[obj["oria_id"]] = obj

    hospitals = list(by_id.values())
    print(f"Scanning {len(hospitals):,} hospitals for exact deterministic price shocks...")

    # Generate all valid pre-audit shock candidates (best 2 per hospital max so diversity is broad!)
    all_candidates = []
    ghost_filtered = Counter()

    for h in hospitals:
        if not is_clinical_hospital(h):
            continue
        st = h.get("state") or ""
        if st not in US_STATES:
            continue

        hosp_cands = []
        seen_sig = set()
        for t in h.get("templates") or []:
            field = t["field"]
            for ex in t.get("exemplars") or []:
                txt = (ex.get("text") or "").strip()
                ek = f"{field}||{txt}"
                comp = tier2_map.get(ek)
                if not comp:
                    continue
                # Pick best valid non-ghost sample from ex["samples"]
                samples = [s for s in (ex.get("samples") or []) if s]
                best_cand = None
                for s in samples:
                    is_gh, gh_reason = is_ghost_rate_pair(h, s, txt)
                    if is_gh:
                        ghost_filtered[gh_reason] += 1
                        continue
                    sim = simulate_candidate(h, field, txt, comp, s)
                    if not sim:
                        continue
                    drg = (s.get("ms_drg") or "").strip().zfill(3) if s.get("ms_drg") else ""
                    code_type = "MS-DRG" if drg else ("CPT" if s.get("cpt") else ("HCPCS" if s.get("hcpcs") else ""))
                    code_val = drg or s.get("cpt") or s.get("hcpcs") or ""
                    corrob_code, corrob_note = pick_corroboration(s, sim["naive_listed_dollar"])

                    # Score candidate for journalism value
                    jscore = 0
                    if drg in MARQUEE_DRGS:
                        jscore += 300
                    elif drg:
                        jscore += 150
                    if corrob_code in ("corroborated_p90", "corroborated_median"):
                        jscore += 220
                    elif corrob_code == "has_claims_history":
                        jscore += 120
                    if (h.get("cms_hospital_type") or "") == "Acute Care Hospitals":
                        jscore += 90
                    elif (h.get("cms_hospital_type") or "") == "Childrens":
                        jscore += 80
                    if sim["category"] in ("stop_loss_first_dollar", "stop_loss_excess_only", "stop_loss_to_per_diem"):
                        jscore += 100
                    elif sim["category"] in ("case_rate_plus_per_diem", "tiered_per_diem"):
                        jscore += 95
                    elif sim["category"] == "implant_or_drug_carveout":
                        jscore += 90
                    if (s.get("payer_type") or "").lower() == "commercial" or any(w in (s.get("payer_name") or "").lower() for w in ("united", "aetna", "cigna", "blue", "bcbs", "anthem", "humana", "oxford", "medica")):
                        jscore += 80
                    if (h.get("meta") or {}).get("mrf_url"):
                        jscore += 60
                    jscore += min(120, int(math.log10(max(sim["delta_dollars"], 10)) * 22))
                    # Slight preference for crisp readable verbatim clauses
                    if len(txt) <= 450:
                        jscore += 25

                    cand = {
                        "_jscore": jscore,
                        "oria_id": h["oria_id"],
                        "hospital_name": h["display_name"],
                        "city": h.get("city") or "",
                        "state": st,
                        "health_system": h.get("health_system") or "Independent / Regional",
                        "cms_hospital_type": h.get("cms_hospital_type") or "Acute Care Hospitals",
                        "cms_ownership": h.get("cms_ownership") or "Unknown",
                        "cms_birthing_friendly": h.get("cms_birthing_friendly") or "",
                        "cms_overall_rating": h.get("cms_overall_rating") or "",
                        "shared_facility_count": h.get("shared_facility_count", 1),
                        "mrf_url": (h.get("meta") or {}).get("mrf_url", ""),
                        "source_page_url": (h.get("meta") or {}).get("source_page_url", ""),
                        "mrf_version": (h.get("meta") or {}).get("version", ""),
                        "mrf_last_updated": (h.get("meta") or {}).get("last_updated_on", ""),
                        "mrf_field": field,
                        "clause_occurrences": int(ex.get("occurrences") or 1),
                        "verbatim_clause": txt,
                        "payer_name": s.get("payer_name") or "",
                        "plan_name": s.get("plan_name") or "",
                        "payer_group": s.get("payer_group") or "",
                        "billing_code": code_val,
                        "code_type": code_type,
                        "procedure_description": s.get("description") or "",
                        "methodology": s.get("methodology") or "",
                        "gross_charge": s.get("gross_charge"),
                        "reported_median_allowed": s.get("median_amount"),
                        "reported_90th_allowed": s.get("percentile_90th"),
                        "reported_count": s.get("count") or "",
                        "corroboration_status": corrob_code,
                        "corroboration_note": corrob_note,
                        **sim,
                    }
                    if best_cand is None or cand["_jscore"] > best_cand["_jscore"]:
                        best_cand = cand

                if best_cand:
                    sig = (best_cand["category"], best_cand["billing_code"], round(best_cand["naive_listed_dollar"]))
                    if sig not in seen_sig:
                        seen_sig.add(sig)
                        hosp_cands.append(best_cand)

        hosp_cands.sort(key=lambda x: -x["_jscore"])
        # Keep top 1 per category (max 2 per hospital)
        kept_cats = set()
        for c in hosp_cands:
            if c["category"] not in kept_cats and len(kept_cats) < 2:
                kept_cats.add(c["category"])
                all_candidates.append(c)

    print(
        f"Total pre-audit deterministic shock candidates: {len(all_candidates):,} "
        f"across {len({c['oria_id'] for c in all_candidates}):,} hospitals and "
        f"{len({c['state'] for c in all_candidates}):,} states+DC"
    )
    print("Pre-audit categories:", dict(Counter(c["category"] for c in all_candidates)))
    print("Ghost-rate pre-filter drops:", dict(ghost_filtered))

    # --- Select a diverse, nationwide slate of args.target_candidates for 100% Neon verification ---
    # Pass 1: Guarantee representation from EVERY state (up to 6 best diverse hospitals per state!)
    # Pass 2: Guarantee representation across ALL categories (including implant carve-outs & tiered per diem!)
    # Pass 3: Fill remaining slots by _jscore while capping per-system share (max 35 per health system)
    #         and capping duplicate verbatim clauses (max 5 hospitals sharing identical text)
    selected = []
    seen_ids = set()
    sys_counts = Counter()
    state_counts = Counter()
    clause_counts = Counter()
    cat_counts = Counter()
    hosp_counts = Counter()

    all_candidates.sort(key=lambda x: (-x["_jscore"], -x["delta_dollars"]))

    def try_add(c, max_sys=35, max_clause=5, max_hosp=1):
        cid = (c["oria_id"], c["category"], c["billing_code"])
        if cid in seen_ids:
            return False
        if hosp_counts[c["oria_id"]] >= max_hosp:
            return False
        if c["health_system"] != "Independent / Regional" and sys_counts[c["health_system"]] >= max_sys:
            return False
        ckey = c["verbatim_clause"][:180].lower()
        if clause_counts[ckey] >= max_clause:
            return False
        seen_ids.add(cid)
        hosp_counts[c["oria_id"]] += 1
        sys_counts[c["health_system"]] += 1
        state_counts[c["state"]] += 1
        clause_counts[ckey] += 1
        cat_counts[c["category"]] += 1
        selected.append(c)
        return True

    # Pass 1: Up to 6 per state so ALL states get rich coverage
    by_state_cands = defaultdict(list)
    for c in all_candidates:
        by_state_cands[c["state"]].append(c)
    for round_i in range(6):
        for st in sorted(by_state_cands.keys()):
            if len(selected) >= args.target_candidates:
                break
            for c in by_state_cands[st]:
                if state_counts[st] > round_i:
                    break
                if try_add(c, max_sys=35, max_clause=4, max_hosp=1):
                    break

    # Pass 2: Boost rarer high-value categories (tiered_per_diem, implant_or_drug_carveout, stop_loss_to_per_diem, stop_loss_excess_only)
    for rare_cat in ("implant_or_drug_carveout", "tiered_per_diem", "stop_loss_to_per_diem", "stop_loss_excess_only"):
        for c in all_candidates:
            if len(selected) >= args.target_candidates or cat_counts[rare_cat] >= 65:
                break
            if c["category"] == rare_cat:
                try_add(c, max_sys=40, max_clause=6, max_hosp=1)

    # Pass 3: Fill remaining slots up to target_candidates by journalism score
    for c in all_candidates:
        if len(selected) >= args.target_candidates:
            break
        try_add(c, max_sys=90, max_clause=10, max_hosp=1)

    # Pass 4: If still under target, allow 2nd category per hospital
    for c in all_candidates:
        if len(selected) >= args.target_candidates:
            break
        try_add(c, max_sys=120, max_clause=14, max_hosp=2)

    for i, c in enumerate(selected, 1):
        c["cand_id"] = i

    print(
        f"\nSelected {len(selected)} diverse candidates across {len(state_counts)} states+DC "
        f"for 100% Gemini 4 Neon fact-check verification:"
    )
    print("  Selected categories:", dict(cat_counts))

    # --- 100% Gemini 4 Neon Independent Fact-Check Audit (checkpointed!) ---
    neon_ckpt = RAW_DIR / "neon_shock_verification.jsonl"
    neon_results = {}
    if neon_ckpt.exists():
        with open(neon_ckpt, "r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                obj = json.loads(line)
                neon_results[obj["_sig"]] = obj["verdict"]

    def sig_of(c):
        return f"{c['oria_id']}||{c['mrf_field']}||{c['billing_code']}||{c['verbatim_clause'][:200]}"

    todo = [c for c in selected if sig_of(c) not in neon_results]
    print(f"  Neon audit cache={len(neon_results)} todo={len(todo)}", flush=True)

    token_ref = {"token": get_token()}
    usage_tot = Counter()
    neon_errs = []
    if todo:
        batches = [todo[i:i + 8] for i in range(0, len(todo), 8)]
        id_map = {c["cand_id"]: c for c in todo}
        lock = threading.Lock()
        t0 = time.time()
        with open(neon_ckpt, "a", encoding="utf-8") as fout:
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                futs = {pool.submit(verify_batch_neon, b, token_ref): bidx for bidx, b in enumerate(batches)}
                for done_i, fut in enumerate(as_completed(futs), 1):
                    bidx = futs[fut]
                    try:
                        parsed, usage = fut.result()
                        with lock:
                            for k, v in usage.items():
                                usage_tot[k] += v
                            for vobj in parsed:
                                if not isinstance(vobj, dict) or "id" not in vobj:
                                    continue
                                c = id_map.get(int(vobj["id"]))
                                if not c:
                                    continue
                                sg = sig_of(c)
                                neon_results[sg] = vobj
                                fout.write(json.dumps({"_sig": sg, "verdict": vobj}, ensure_ascii=False) + "\n")
                            fout.flush()
                        cost_now = (usage_tot["prompt_tokens"] / 1e6) * NEON_PRICE["input"] + ((usage_tot["candidate_tokens"] + usage_tot["thoughts_tokens"]) / 1e6) * NEON_PRICE["output"]
                        if done_i % 8 == 0 or done_i == len(batches):
                            print(f"  [Neon-Verify {done_i:3d}/{len(batches)}] verified_cache={len(neon_results)} cost=${cost_now:.3f} elapsed={time.time()-t0:.1f}s", flush=True)
                    except Exception as ex:
                        neon_errs.append({"batch": bidx, "error": str(ex)[:160]})
                        print(f"  [Neon-Verify batch {bidx} ERR] {ex}", flush=True)

    neon_usd = (usage_tot["prompt_tokens"] / 1e6) * NEON_PRICE["input"] + ((usage_tot["candidate_tokens"] + usage_tot["thoughts_tokens"]) / 1e6) * NEON_PRICE["output"]
    if usage_tot:
        with open(RAW_DIR / "vertex_spend_ledger.jsonl", "a", encoding="utf-8") as lf:
            lf.write(json.dumps({
                "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "label": "Stage4-NeonShockVerify",
                "model": "gemini-4-neon",
                "compiled_now": len(todo),
                "tokens": dict(usage_tot),
                "usd": round(neon_usd, 4),
            }) + "\n")

    # Partition into Neon-verified vs rejected
    verified_shocks = []
    rejected_reasons = Counter()
    rejected_samples = []
    for c in selected:
        v = neon_results.get(sig_of(c))
        if not v:
            rejected_reasons["neon_missing_response"] += 1
            continue
        if v.get("verified") is True:
            clean_c = {k: val for k, val in c.items() if not k.startswith("_") and k != "cand_id"}
            clean_c["category"] = v.get("verified_category") or clean_c["category"]
            clean_c["plain_english_summary"] = (v.get("plain_english_summary") or "").strip().replace("—", ", ").replace("–", "-")
            clean_c["neon_verified"] = True
            verified_shocks.append(clean_c)
        else:
            reason = v.get("failure_reason") or "unspecified"
            rejected_reasons[reason] += 1
            if len(rejected_samples) < 25:
                rejected_samples.append({
                    "hospital": c["hospital_name"],
                    "state": c["state"],
                    "category": c["category"],
                    "reason": reason,
                    "detail": v.get("failure_detail", ""),
                    "clause": c["verbatim_clause"][:220],
                })

    verified_shocks.sort(key=lambda x: (-x["delta_dollars"], x["state"], x["hospital_name"]))

    raw_neon_passed = len(verified_shocks)
    # Deduplicate near-identical twin hospital listings in the same state (e.g., "CommonSpirit St Elizabeth" vs "St. Elizabeth")
    deduped_shocks = []
    seen_twin = set()
    for s in verified_shocks:
        twin_key = (
            s["state"],
            s["category"],
            s["billing_code"],
            round(s["naive_listed_dollar"]),
            round(s["compiled_contract_price"]),
        )
        if twin_key in seen_twin:
            continue
        seen_twin.add(twin_key)
        deduped_shocks.append(s)
    duplicate_twins_removed = raw_neon_passed - len(deduped_shocks)
    verified_shocks = deduped_shocks
    for i, s in enumerate(verified_shocks, 1):
        s["id"] = i

    # Save verified public dataset (JSON + CSV!)
    neon_rejected_count = sum(rejected_reasons.values())
    audit_meta = {
        "candidates_audited_by_neon": len(selected),
        "neon_raw_passed": raw_neon_passed,
        "neon_raw_pass_rate_pct": round(raw_neon_passed / max(len(selected), 1) * 100, 1),
        "duplicate_twins_removed": duplicate_twins_removed,
        "verified_passed": len(verified_shocks),
        "rejected_count": neon_rejected_count,
        "pass_rate_pct": round(raw_neon_passed / max(len(selected), 1) * 100, 1),
        "states_with_verified_shocks": len({x["state"] for x in verified_shocks}),
        "hospitals_with_verified_shocks": len({x["oria_id"] for x in verified_shocks}),
        "categories_verified": dict(Counter(x["category"] for x in verified_shocks)),
        "rejection_reasons": dict(rejected_reasons),
        "rejected_samples": rejected_samples,
        "neon_verification_spend": {
            "tokens": dict(usage_tot),
            "usd": round(neon_usd, 4),
            "errors": neon_errs,
        },
        "pre_audit_universe": {
            "total_deterministic_shock_candidates": len(all_candidates),
            "unique_hospitals_with_deterministic_shock": len({c["oria_id"] for c in all_candidates}),
            "states_with_deterministic_shock": len({c["state"] for c in all_candidates}),
            "ghost_rate_prefilter_drops": dict(ghost_filtered),
        },
    }

    with open(DATA_DIR / "verified_price_shocks.json", "w", encoding="utf-8") as f:
        json.dump({"audit": audit_meta, "shocks": verified_shocks}, f, indent=2)

    # Also write flat open CSV for researchers/journalists
    csv_cols = [
        "id", "hospital_name", "city", "state", "health_system", "cms_hospital_type",
        "cms_ownership", "payer_name", "plan_name", "code_type", "billing_code",
        "procedure_description", "category", "naive_listed_dollar", "compiled_contract_price",
        "delta_dollars", "delta_pct", "scenario_title", "corroboration_status",
        "reported_median_allowed", "reported_90th_allowed", "reported_count",
        "mrf_field", "mrf_version", "mrf_last_updated", "mrf_url",
        "plain_english_summary", "verbatim_clause",
    ]
    with open(DATA_DIR / "verified_price_shocks.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=csv_cols)
        w.writeheader()
        for s in verified_shocks:
            w.writerow({k: s.get(k, "") for k in csv_cols})

    # Also save compact committed national summary JSON (merging Stage 3 + Stage 4 + full ledger!)
    s3_sum = json.load(open(RAW_DIR / "national_compile_summary.json"))
    ledger_entries = []
    ledger_path = RAW_DIR / "vertex_spend_ledger.jsonl"
    if ledger_path.exists():
        with open(ledger_path, "r", encoding="utf-8") as lf:
            for line in lf:
                if line.strip():
                    ledger_entries.append(json.loads(line))
    total_vertex_usd = round(sum(e.get("usd", 0.0) for e in ledger_entries), 4)
    by_model_usd = Counter()
    by_label_usd = Counter()
    for e in ledger_entries:
        by_model_usd[e.get("model", "unknown")] += float(e.get("usd", 0.0))
        by_label_usd[e.get("label", "unknown")] += float(e.get("usd", 0.0))

    public_summary = {
        "national_corpus": s3_sum["national_corpus"],
        "signal_vs_slop": s3_sum["signal_vs_slop"],
        "by_state": s3_sum["by_state"],
        "by_ownership_acute": s3_sum["by_ownership_acute"],
        "flash_vs_neon_qa_audit": {
            k: v for k, v in s3_sum["flash_vs_neon_qa_audit"].items() if k != "disagreements_sample"
        },
        "shock_verification_audit": audit_meta,
        "gcp_vertex_spend": {
            "by_model_usd": {k: round(v, 4) for k, v in by_model_usd.items()},
            "by_stage_usd": {k: round(v, 4) for k, v in by_label_usd.items()},
            "ledger_runs": len(ledger_entries),
            "total_vertex_ai_usd": total_vertex_usd,
        },
    }
    with open(DATA_DIR / "national_summary.json", "w", encoding="utf-8") as f:
        json.dump(public_summary, f, indent=2)

    print("\n=== STAGE 4 VERIFICATION COMPLETE ===")
    print(f"Verified price shocks: {len(verified_shocks)}/{len(selected)} ({audit_meta['pass_rate_pct']}%)")
    print(f"States covered by verified shocks: {audit_meta['states_with_verified_shocks']}")
    print(f"Categories verified: {audit_meta['categories_verified']}")
    print(f"Rejection breakdown: {audit_meta['rejection_reasons']}")
    print(f"Stage 4 Neon spend: ${neon_usd:.4f}")
    print(f"Saved data/verified_price_shocks.json, data/verified_price_shocks.csv, data/national_summary.json")


if __name__ == "__main__":
    main()
