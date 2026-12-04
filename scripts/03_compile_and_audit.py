#!/usr/bin/env python3
"""
Stage 3: Two-tier Vertex AI pricing-rule compiler (gemini-3.8-flash) +
150-clause stratified QA audit (gemini-4-neon) across the national US hospital corpus.

Tier 1: Compiles unique masked (field, template_key) templates nationwide to produce
        census-scale Signal vs. Slop and prevalence statistics across all ~5,300+ hospitals.
Tier 2: Compiles exact verbatim hospital clauses for every self-contained executable
        pricing-rule shock candidate at non-psychiatric/non-rehab hospitals so each
        hospital gets its exact verbatim thresholds, per-diem rates, and percentages.
Tier 3: Audits a stratified 150-clause sample with gemini-4-neon to measure compiler
        precision, classification agreement, and numeric parameter accuracy.

All tiers checkpoint to JSONL and log exact prompt/candidate/thinking tokens & USD spend.
"""

import argparse
import gzip
import json
import os
import random
import re
import sys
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

PROJECT_ID = os.environ.get("GCP_PROJECT_ID", "")
LOCATION = "global"

# Verified Nov 2026 Vertex AI Global Standard pricing ($ per 1M tokens)
# Thinking tokens bill at output rate.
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

NON_ACUTE_KEYWORDS = (
    "psychiatric", "behavioral", "rehabilitation", "rehab", "mental health",
    "specialty/behavioral", "long-term", "rural emergency", "encompass",
    "acadia", "addiction", "recovery", "freestanding", "urgent care",
)

SHOCK_MECHANISMS = {
    "stop_loss_first_dollar",
    "stop_loss_excess_only",
    "stop_loss_to_per_diem",
    "cost_based_outlier",
    "case_rate_plus_per_diem",
    "tiered_per_diem",
    "implant_or_drug_carveout",
    "percent_of_billed_charges",
}

SYSTEM_PROMPT = """You are a healthcare contracting actuary and compiler. You convert raw free-text hospital price transparency clauses (from CMS Hospital Price Transparency v3.0 MRF fields: negotiated_algorithm, additional_payer_notes, additional_generic_notes, general_contract_provisions, modifier_description) into a strict, deterministic JSON array.

For EACH input clause (identified by its integer `id`), output an object with these exact keys:
- `id`: integer matching input id
- `clause_classification`: MUST be one of:
  1. "executable_pricing_rule" — Contains CONCRETE numeric math parameters (dollar thresholds, per-diem rates, day counts, explicit % of billed charges, explicit % of Medicare/fee schedule, explicit multiple-procedure % steps, explicit CCR/fixed-loss outlier math, or explicit carve-out %/$ formulas) that directly determine or modify the allowed dollar payment.
  2. "partial_rule_missing_params" — Names a real payment adjustment or formula (stop-loss, outlier, per-diem after LOS, DRG weight * base rate, implant carve-out, lesser-of provision, modifier adjustment) BUT omits the concrete dollar thresholds, rates, or percentages required to compute the bill.
  3. "scope_or_bundling_rule" — Describes packaging/bundling, non-payable status, grouper system (e.g., "3M EAPG", "OPPS APC", "MS-DRG", "Bundled into Service Package"), or service scope without an explicit math formula.
  4. "zero_claims_or_missing_data" — Explains missing remittance/allowed amount history (e.g., "0 remits", "No services performed during 15-month lookback", "Zero instances in 12 months", "Insufficient claims history", "Count < 11").
  5. "vague_boilerplate" — Placeholder, administrative, financial aid, or non-computable prose ("Varies by contract", "See payer agreement", chargemaster/supply identifiers, generic disclaimers).
- `is_listed_dollar_final_rate`: one of "final", "base_rate_modifiable", "not_applicable", "unclear". Use "base_rate_modifiable" whenever the clause indicates a listed negotiated_dollar can be increased, overridden, discounted, or supplemented based on length of stay, billed charges, implants/drugs, modifiers, or outliers.
- `requires_external_table`: boolean. True ONLY if computing the dollar amount requires an external lookup table not in the MRF row or text (e.g., CMS Medicare fee schedule, DRG relative weights, unlisted invoice cost, APC table). False if self-contained given the MRF row (listed dollar, gross/billed charges, length of stay, procedure count).
- `is_cms_placeholder_example`: boolean. True ONLY if the clause clearly contains CMS's dummy sample payer names ("Platform Health Insurance", "Region Health Insurance", "Sample Payer") copy-pasted from CMS documentation.
- `mechanism_types`: array of strings from: ["stop_loss_first_dollar", "stop_loss_excess_only", "stop_loss_to_per_diem", "cost_based_outlier", "case_rate_plus_per_diem", "tiered_per_diem", "percent_of_billed_charges", "percent_of_medicare_or_fee_schedule", "multiple_procedure_discount", "implant_or_drug_carveout", "lesser_of_billed_charges", "bundled_or_zero_payable", "other_or_none"].
- `executable_params`: object containing ONLY non-null numbers/values explicitly present in the clause text (NEVER invent or guess numbers; OMIT all null keys, use {} if none apply):
  - `base_rate_dollars`: number (flat case rate dollar amount if explicitly stated in text)
  - `included_days`: integer (e.g. 2 if "days 1-2" or "first 2 days" or "trim point 2 days")
  - `additional_day_rate_dollars`: number (per-diem dollar rate for extra days after included_days, or flat per-diem rate)
  - `tiered_per_diem_schedule`: array of `{"start_day": int, "end_day": int_or_null, "rate_dollars": number}` ONLY when multiple distinct day tiers have explicit per-diem dollar rates
  - `stop_loss_threshold_dollars`: number (total BILLED CHARGES threshold triggering stop-loss/outlier; do NOT put cost-based fixed-loss thresholds here)
  - `stop_loss_mode`: "first_dollar" | "excess_over_threshold" | "per_diem_override" | "cost_outlier"
  - `stop_loss_pct_of_charges`: number (e.g., 50.0 for 50% of billed charges or excess charges)
  - `stop_loss_per_diem_dollars`: number (per-diem dollar rate when breaching stop-loss switches payment to per-diem)
  - `outlier_ccr`: number (cost-to-charge ratio as decimal, e.g., 0.222 for 22.2%)
  - `outlier_fixed_loss_dollars`: number (cost-based outlier fixed-loss threshold in dollars)
  - `outlier_marginal_cost_pct`: number (e.g., 80.0 for 80% marginal cost factor)
  - `percent_of_charges`: number (standalone % of billed charges, e.g., 90.0)
  - `percent_of_benchmark`: number (e.g., 226.1 for 226.1% of Medicare)
  - `benchmark_name`: string (e.g., "Medicare", "Medicaid", "OPPS", "MS-DRG", "Fee Schedule")
  - `carveout_threshold_dollars`: number (implant/drug carve-out dollar threshold)
  - `carveout_pct`: number (implant/drug carve-out % paid)
  - `carveout_basis`: "invoice_cost" | "billed_charges" | "fixed_addon"
  - `multi_proc_percentages`: array of numbers (e.g., [100.0, 50.0, 25.0])
  - `lesser_of_pct_charges`: number (e.g., 100.0 for lesser of contracted rate or 100% of billed charges)
  - `max_cap_dollars`: number (explicit "not to exceed $X" or ceiling cap in dollars)
- `missing_parameters`: array of short strings naming concrete parameters absent from text when a mechanism is mentioned ([] if self-contained or boilerplate).
- `plain_english_summary`: one concise, plain-English sentence explaining what this rule does to a patient's or insurer's bill.

Return ONLY a valid JSON array matching the input items 1-to-1. No markdown fences."""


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


def compute_cost_usd(model: str, prompt_tok: int, cand_tok: int, thought_tok: int) -> float:
    p = PRICING_PER_M[model]
    return (prompt_tok / 1_000_000.0) * p["input"] + ((cand_tok + thought_tok) / 1_000_000.0) * p["output"]


def call_vertex_batch(model: str, items: list[dict], tm: TokenManager, retries: int = 4) -> tuple[list[dict], dict]:
    url = (
        f"https://aiplatform.googleapis.com/v1/projects/{PROJECT_ID}"
        f"/locations/{LOCATION}/publishers/google/models/{model}:generateContent"
    )
    payload_items = [
        {
            "id": it["cid"],
            "field": it["field"],
            "has_listed_dollar": it.get("has_listed_dollar", False),
            "methodology_sample": it.get("methodology_sample", ""),
            "text": it["text"][:1600],
        }
        for it in items
    ]
    user_text = (
        f"Compile these {len(payload_items)} real US hospital MRF free-text clauses into the exact JSON array schema:\n\n"
        + json.dumps(payload_items, ensure_ascii=False)
    )
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": user_text}]}],
        "generationConfig": {
            "temperature": 0.0,
            "maxOutputTokens": 16384,
            "responseMimeType": "application/json",
            "thinkingConfig": {"thinkingLevel": "LOW" if "flash" in model else "MEDIUM"},
        },
    }

    last_err = ""
    for attempt in range(retries):
        token = tm.get(force=(attempt > 0 and "401" in last_err))
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        try:
            r = requests.post(url, headers=headers, json=body, timeout=180)
            if r.status_code == 401:
                last_err = "HTTP 401"
                tm.get(force=True)
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                last_err = f"HTTP {r.status_code}: {r.text[:160]}"
                time.sleep(min(20.0, (2 ** attempt) + random.random()))
                continue
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:260]}")
            data = r.json()
            usage = data.get("usageMetadata", {})
            cands = data.get("candidates", [])
            if not cands:
                raise RuntimeError(f"Empty candidates: {str(data)[:200]}")
            raw_txt = "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", [])).strip()
            if raw_txt.startswith("```"):
                raw_txt = re.sub(r"^```(?:json)?\s*", "", raw_txt)
                raw_txt = re.sub(r"\s*```$", "", raw_txt)
            parsed = json.loads(raw_txt)
            if isinstance(parsed, dict) and "items" in parsed:
                parsed = parsed["items"]
            if not isinstance(parsed, list):
                raise RuntimeError(f"Expected list, got {type(parsed)}")
            return parsed, {
                "prompt_tokens": int(usage.get("promptTokenCount", 0)),
                "candidate_tokens": int(usage.get("candidatesTokenCount", 0)),
                "thoughts_tokens": int(usage.get("thoughtsTokenCount", 0)),
            }
        except Exception as ex:
            last_err = f"{type(ex).__name__}: {str(ex)[:180]}"
            time.sleep(1.5 * (attempt + 1))

    raise RuntimeError(f"Batch failed after {retries} attempts: {last_err}")


def load_all_hospitals(national_path: Path, flagships_path: Path | None) -> list[dict]:
    opener = gzip.open if str(national_path).endswith(".gz") else open
    by_id = {}
    with opener(national_path, "rt", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            obj = json.loads(line)
            if obj.get("error"):
                continue
            if (obj.get("stats") or {}).get("total_payer_rate_entries", 0) <= 0:
                continue
            by_id[obj["oria_id"]] = obj

    if flagships_path and flagships_path.exists():
        with open(flagships_path, "r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                obj = json.loads(line)
                if obj.get("error") or (obj.get("stats") or {}).get("total_payer_rate_entries", 0) <= 0:
                    continue
                rep = obj.get("replaces_oria_id")
                if rep and rep in by_id:
                    del by_id[rep]
                by_id[obj["oria_id"]] = obj

    return list(by_id.values())


def is_acute_or_clinical_hospital(h: dict) -> bool:
    ctype = (h.get("cms_hospital_type") or "").lower()
    name = f"{h.get('display_name', '')} {h.get('hospital_name', '')}".lower()
    if any(k in ctype for k in NON_ACUTE_KEYWORDS):
        return False
    if any(k in name for k in ("behavioral", "psychiatric", "mental health", "rehabilitation", "rehab hospital", "encompass health", "addiction", "wellness center", "kindred hospital", "select specialty")):
        return False
    return True


def build_global_templates(hospitals: list[dict]) -> list[dict]:
    """Aggregate all stored templates globally by (field, template_key)."""
    agg = {}
    for h in hospitals:
        hid = h["oria_id"]
        st = h.get("state") or ""
        for t in h.get("templates") or []:
            field = t["field"]
            tkey = t["template_key"]
            k = (field, tkey)
            rec = agg.get(k)
            if rec is None:
                rec = {
                    "field": field,
                    "template_key": tkey,
                    "has_pricing_kw": bool(t.get("has_pricing_kw")),
                    "total_occurrences": 0,
                    "total_occ_with_dollar": 0,
                    "total_occ_nonzero_count": 0,
                    "total_variant_count": 0,
                    "hospital_ids": set(),
                    "states": set(),
                    "best_exemplar": None,
                    "_best_rank": (-1, -1),
                }
                agg[k] = rec
            rec["total_occurrences"] += int(t.get("occurrences") or 0)
            rec["total_occ_with_dollar"] += int(t.get("occ_with_dollar") or 0)
            rec["total_occ_nonzero_count"] += int(t.get("occ_nonzero_count") or 0)
            rec["total_variant_count"] += int(t.get("variant_count") or 1)
            rec["hospital_ids"].add(hid)
            if st in US_STATES:
                rec["states"].add(st)
            if t.get("has_pricing_kw"):
                rec["has_pricing_kw"] = True
            for ex in t.get("exemplars") or []:
                rk = (1 if ex.get("occ_with_dollar", 0) > 0 else 0, int(ex.get("occurrences") or 0))
                if rk > rec["_best_rank"]:
                    rec["_best_rank"] = rk
                    rec["best_exemplar"] = ex

    out = []
    for rec in agg.values():
        ex = rec["best_exemplar"]
        if not ex or not ex.get("text"):
            continue
        samples = ex.get("samples") or []
        meth = next((s.get("methodology", "") for s in samples if s and s.get("methodology")), "")
        out.append({
            "field": rec["field"],
            "template_key": rec["template_key"],
            "text": ex["text"],
            "has_pricing_kw": rec["has_pricing_kw"],
            "has_listed_dollar": rec["total_occ_with_dollar"] > 0,
            "methodology_sample": meth,
            "total_occurrences": rec["total_occurrences"],
            "total_occ_with_dollar": rec["total_occ_with_dollar"],
            "total_occ_nonzero_count": rec["total_occ_nonzero_count"],
            "total_variant_count": rec["total_variant_count"],
            "hospital_count": len(rec["hospital_ids"]),
            "state_count": len(rec["states"]),
        })

    # Priority sort: 1) general_contract_provisions, 2) pricing keyword templates,
    # 3) multi-hospital & high-occurrence templates
    out.sort(
        key=lambda r: (
            0 if r["field"] == "general_contract_provisions" else 1,
            0 if r["has_pricing_kw"] else 1,
            -r["hospital_count"],
            -r["total_occurrences"],
        )
    )
    for i, r in enumerate(out, 1):
        r["cid"] = i
    return out


def run_batched_compilation(
    items: list[dict],
    model: str,
    checkpoint_path: Path,
    key_fn,
    batch_size: int,
    workers: int,
    budget_cap_usd: float,
    label: str,
) -> tuple[dict, dict]:
    """Compile items with continuous JSONL checkpointing and strict USD budget ceiling."""
    compiled_by_key = {}
    if checkpoint_path.exists():
        with open(checkpoint_path, "r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                    compiled_by_key[obj["_key"]] = obj["compiled"]
                except Exception:
                    pass

    todo = [it for it in items if key_fn(it) not in compiled_by_key]
    print(f"\n[{label}] total={len(items):,} cached={len(compiled_by_key):,} todo={len(todo):,} model={model} budget_cap=${budget_cap_usd:.2f}", flush=True)

    usage_tot = Counter()
    errors = []
    if not todo:
        return compiled_by_key, {"tokens": dict(usage_tot), "usd": 0.0, "errors": errors, "compiled_now": 0}

    tm = TokenManager()
    batches = [todo[i:i + batch_size] for i in range(0, len(todo), batch_size)]
    id_to_item = {it["cid"]: it for it in todo}
    lock = threading.Lock()
    stop_flag = False
    t0 = time.time()
    compiled_now = 0

    with open(checkpoint_path, "a", encoding="utf-8") as fout:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {}
            for bidx, b in enumerate(batches):
                futs[pool.submit(call_vertex_batch, model, b, tm)] = (bidx, b)

            for done_i, fut in enumerate(as_completed(futs), 1):
                bidx, b = futs[fut]
                try:
                    parsed, usage = fut.result()
                    with lock:
                        for k, v in usage.items():
                            usage_tot[k] += v
                        for obj in parsed:
                            if not isinstance(obj, dict) or "id" not in obj:
                                continue
                            it = id_to_item.get(int(obj["id"]))
                            if not it:
                                continue
                            k = key_fn(it)
                            compiled_by_key[k] = obj
                            compiled_now += 1
                            fout.write(json.dumps({"_key": k, "compiled": obj}, ensure_ascii=False) + "\n")
                        fout.flush()
                        cost_now = compute_cost_usd(model, usage_tot["prompt_tokens"], usage_tot["candidate_tokens"], usage_tot["thoughts_tokens"])
                        if cost_now >= budget_cap_usd and not stop_flag:
                            stop_flag = True
                            print(f"  [{label}] HIT BUDGET CAP ${cost_now:.2f} >= ${budget_cap_usd:.2f}, cancelling remaining batches!", flush=True)
                            for pf in futs:
                                pf.cancel()
                    if done_i % 25 == 0 or done_i == len(batches) or done_i <= 3:
                        cost_now = compute_cost_usd(model, usage_tot["prompt_tokens"], usage_tot["candidate_tokens"], usage_tot["thoughts_tokens"])
                        print(
                            f"  [{label} {done_i:4d}/{len(batches)}] compiled_now={compiled_now:,}/{len(todo):,} "
                            f"cost=${cost_now:.3f} elapsed={time.time()-t0:.1f}s",
                            flush=True,
                        )
                except Exception as ex:
                    with lock:
                        errors.append({"batch": bidx, "error": str(ex)[:180]})
                    if len(errors) <= 10:
                        print(f"  [{label} batch {bidx} ERR] {ex}", flush=True)

    usd = compute_cost_usd(model, usage_tot["prompt_tokens"], usage_tot["candidate_tokens"], usage_tot["thoughts_tokens"])
    with open(RAW_DIR / "vertex_spend_ledger.jsonl", "a", encoding="utf-8") as lf:
        lf.write(json.dumps({
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "label": label,
            "model": model,
            "compiled_now": compiled_now,
            "tokens": dict(usage_tot),
            "usd": round(usd, 4),
        }) + "\n")
    print(f"[{label}] COMPLETE: compiled_now={compiled_now:,} total_cached={len(compiled_by_key):,} usd=${usd:.4f} errs={len(errors)}", flush=True)
    return compiled_by_key, {"tokens": dict(usage_tot), "usd": round(usd, 4), "errors": errors, "compiled_now": compiled_now}


def compare_flash_vs_neon(f: dict, n: dict) -> dict:
    cls_match = f.get("clause_classification") == n.get("clause_classification")
    final_match = f.get("is_listed_dollar_final_rate") == n.get("is_listed_dollar_final_rate")
    fp = f.get("executable_params") or {}
    np = n.get("executable_params") or {}
    num_keys = [
        "base_rate_dollars", "included_days", "additional_day_rate_dollars",
        "stop_loss_threshold_dollars", "stop_loss_pct_of_charges", "stop_loss_per_diem_dollars",
        "outlier_ccr", "outlier_fixed_loss_dollars", "percent_of_charges",
        "percent_of_benchmark", "carveout_threshold_dollars", "carveout_pct",
        "lesser_of_pct_charges", "max_cap_dollars",
    ]
    diffs = {}
    for k in num_keys:
        fv, nv = fp.get(k), np.get(k)
        if fv is None and nv is None:
            continue
        try:
            if fv is not None and nv is not None and abs(float(fv) - float(nv)) <= 1e-3:
                continue
        except (TypeError, ValueError):
            pass
        diffs[k] = {"flash": fv, "neon": nv}
    return {
        "classification_match": cls_match,
        "final_rate_flag_match": final_match,
        "numeric_params_exact_match": len(diffs) == 0,
        "param_diffs": diffs,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--national", default=str(RAW_DIR / "extracted_national.jsonl.gz"))
    ap.add_argument("--flagships", default=str(RAW_DIR / "extracted_flagships.jsonl"))
    ap.add_argument("--inspect-only", action="store_true", help="Count templates & estimate USD cost without calling Vertex AI")
    ap.add_argument("--tier1-only", action="store_true", help="Run only Tier 1 template compilation to warm checkpoint")
    ap.add_argument("--max-tier1", type=int, default=65000, help="Max unique templates to compile in Tier 1")
    ap.add_argument("--max-tier2", type=int, default=15000, help="Max exact verbatim hospital shock clauses in Tier 2")
    ap.add_argument("--audit-n", type=int, default=150)
    ap.add_argument("--tier1-budget", type=float, default=65.0)
    ap.add_argument("--tier2-budget", type=float, default=25.0)
    ap.add_argument("--workers", type=int, default=16)
    args = ap.parse_args()

    nat_path = Path(args.national)
    if not nat_path.exists() and Path(str(nat_path).replace(".gz", "")).exists():
        nat_path = Path(str(nat_path).replace(".gz", ""))

    hospitals = load_all_hospitals(nat_path, Path(args.flagships) if args.flagships else None)
    print(f"Loaded {len(hospitals):,} cleanly parsed US hospitals across {len({h['state'] for h in hospitals if h.get('state') in US_STATES})} states+DC", flush=True)

    templates = build_global_templates(hospitals)
    total_occ = sum(t["total_occurrences"] for t in templates)
    kw_templates = [t for t in templates if t["has_pricing_kw"] or t["field"] == "general_contract_provisions"]
    top_slice = templates[:args.max_tier1]
    cov_pct = sum(t["total_occurrences"] for t in top_slice) / max(total_occ, 1) * 100

    print(f"Global unique stored templates: {len(templates):,} (total stored occ: {total_occ:,})")
    print(f"  Pricing-keyword / GCP templates: {len(kw_templates):,}")
    print(f"  Tier 1 target slice ({len(top_slice):,}): covers {cov_pct:.2f}% of all free-text occurrences")
    print(f"  Est. Tier 1 Flash cost: ~${len(top_slice) * 0.00075:.2f}")

    if args.inspect_only:
        return

    # --- TIER 1: Compile global unique templates on gemini-3.8-flash ---
    tier1_ckpt = RAW_DIR / "tier1_compiled.jsonl"
    tier1_map, tier1_spend = run_batched_compilation(
        items=top_slice,
        model="gemini-3.8-flash",
        checkpoint_path=tier1_ckpt,
        key_fn=lambda it: f"{it['field']}||{it['template_key']}",
        batch_size=16,
        workers=args.workers,
        budget_cap_usd=args.tier1_budget,
        label="Tier1-Flash",
    )

    if args.tier1_only:
        print(f"Tier 1 warmup complete: {len(tier1_map):,} templates cached, spend=${tier1_spend['usd']:.4f}")
        return

    # --- TIER 2: Collect exact verbatim shock-candidate clauses across clinical hospitals ---
    # Any hospital-specific verbatim clause whose Tier-1 template is executable_pricing_rule
    # with a shock mechanism AND requires_external_table == False (self-contained!)
    exact_candidates = {}
    for h in hospitals:
        if not is_acute_or_clinical_hospital(h):
            continue
        for t in h.get("templates") or []:
            tk = f"{t['field']}||{t['template_key']}"
            c1 = tier1_map.get(tk)
            if not c1:
                continue
            if c1.get("clause_classification") != "executable_pricing_rule":
                continue
            if c1.get("is_cms_placeholder_example"):
                continue
            mechs = set(c1.get("mechanism_types") or [])
            if not (mechs & SHOCK_MECHANISMS):
                continue
            # Allow requires_external_table == False, OR stop_loss / per-diem / carveout mechanisms
            # even if template representative also mentioned a benchmark!
            if c1.get("requires_external_table") and not (mechs & {"stop_loss_first_dollar", "stop_loss_excess_only", "stop_loss_to_per_diem", "case_rate_plus_per_diem", "tiered_per_diem", "implant_or_drug_carveout", "cost_based_outlier"}):
                continue
            for ex in t.get("exemplars") or []:
                txt = (ex.get("text") or "").strip()
                if not txt:
                    continue
                # Must have either dollar sample or be general_contract_provisions
                samples = ex.get("samples") or []
                has_dol = any((s or {}).get("negotiated_dollar") and (s or {}).get("negotiated_dollar") > 0 for s in samples)
                if not has_dol and t["field"] != "general_contract_provisions":
                    continue
                ek = f"{t['field']}||{txt}"
                if ek not in exact_candidates:
                    meth = next((s.get("methodology", "") for s in samples if s and s.get("methodology")), "")
                    exact_candidates[ek] = {
                        "field": t["field"],
                        "text": txt,
                        "has_listed_dollar": has_dol,
                        "methodology_sample": meth,
                        "hospitals": 0,
                        "occurrences": 0,
                        "is_high_signal_mech": bool(mechs & {"stop_loss_first_dollar", "stop_loss_excess_only", "stop_loss_to_per_diem", "case_rate_plus_per_diem", "tiered_per_diem", "implant_or_drug_carveout"}),
                    }
                exact_candidates[ek]["hospitals"] += 1
                exact_candidates[ek]["occurrences"] += int(ex.get("occurrences") or 1)

    t2_list = sorted(
        exact_candidates.values(),
        key=lambda x: (0 if x["is_high_signal_mech"] else 1, -x["hospitals"], -x["occurrences"]),
    )[:args.max_tier2]
    for i, r in enumerate(t2_list, 1):
        r["cid"] = i

    print(f"\nTier 2 exact verbatim shock candidates found: {len(exact_candidates):,} -> compiling top {len(t2_list):,}", flush=True)
    tier2_ckpt = RAW_DIR / "tier2_exact_compiled.jsonl"
    tier2_map, tier2_spend = run_batched_compilation(
        items=t2_list,
        model="gemini-3.8-flash",
        checkpoint_path=tier2_ckpt,
        key_fn=lambda it: f"{it['field']}||{it['text']}",
        batch_size=14,
        workers=args.workers,
        budget_cap_usd=args.tier2_budget,
        label="Tier2-ExactFlash",
    )

    # --- TIER 3: Stratified 150-clause QA audit on gemini-4-neon ---
    random.seed(42)
    by_cls = defaultdict(list)
    for it in top_slice:
        k = f"{it['field']}||{it['template_key']}"
        cf = tier1_map.get(k)
        if cf:
            by_cls[cf.get("clause_classification", "unknown")].append({**it, "_key": k, "compiled_flash": cf})

    def pick_strat(lst, n):
        lst_sorted = sorted(lst, key=lambda x: -x["total_occurrences"])
        if len(lst_sorted) <= n:
            return lst_sorted
        top = lst_sorted[: n // 2]
        rest = lst_sorted[n // 2 :]
        return top + random.sample(rest, n - len(top))

    take_exec = min(len(by_cls["executable_pricing_rule"]), args.audit_n // 2)
    take_part = min(len(by_cls["partial_rule_missing_params"]), args.audit_n // 4)
    others = [r for c, v in by_cls.items() if c not in ("executable_pricing_rule", "partial_rule_missing_params") for r in v]
    random.shuffle(others)
    audit_items = pick_strat(by_cls["executable_pricing_rule"], take_exec) + pick_strat(by_cls["partial_rule_missing_params"], take_part) + others[: max(0, args.audit_n - take_exec - take_part)]
    for i, it in enumerate(audit_items, 1):
        it["cid"] = i

    neon_ckpt = RAW_DIR / "tier3_neon_qa_audit.jsonl"
    neon_map, neon_spend = run_batched_compilation(
        items=audit_items,
        model="gemini-4-neon",
        checkpoint_path=neon_ckpt,
        key_fn=lambda it: it["_key"],
        batch_size=10,
        workers=6,
        budget_cap_usd=15.0,
        label="Tier3-NeonQA",
    )

    # Compute QA audit metrics
    comparisons = []
    for it in audit_items:
        k = it["_key"]
        if k in neon_map:
            cmp = compare_flash_vs_neon(it["compiled_flash"], neon_map[k])
            comparisons.append({
                "field": it["field"],
                "text": it["text"][:220],
                "flash_cls": it["compiled_flash"].get("clause_classification"),
                "neon_cls": neon_map[k].get("clause_classification"),
                **cmp,
            })

    n_aud = len(comparisons)
    flash_exec_aud = [c for c in comparisons if c["flash_cls"] == "executable_pricing_rule"]
    qa_summary = {
        "audited_count": n_aud,
        "classification_agreement_pct": round(sum(1 for c in comparisons if c["classification_match"]) / max(n_aud, 1) * 100, 1),
        "final_rate_flag_agreement_pct": round(sum(1 for c in comparisons if c["final_rate_flag_match"]) / max(n_aud, 1) * 100, 1),
        "numeric_params_exact_match_pct": round(sum(1 for c in comparisons if c["numeric_params_exact_match"]) / max(n_aud, 1) * 100, 1),
        "executable_precision_vs_neon_pct": round(sum(1 for c in flash_exec_aud if c["neon_cls"] == "executable_pricing_rule") / max(len(flash_exec_aud), 1) * 100, 1),
        "executable_numeric_exact_match_pct": round(sum(1 for c in flash_exec_aud if c["numeric_params_exact_match"]) / max(len(flash_exec_aud), 1) * 100, 1),
        "disagreements_sample": [c for c in comparisons if not c["classification_match"] or not c["numeric_params_exact_match"]][:20],
    }

    # --- Compute National Census Statistics across ALL ~5,300+ hospitals ---
    cls_unw = Counter()
    cls_occ = Counter()
    cls_by_field_occ = defaultdict(Counter)
    mech_unw = Counter()
    mech_occ = Counter()
    final_flag_occ = Counter()
    exec_self_t = exec_ext_t = exec_self_occ = exec_ext_occ = 0

    for it in top_slice:
        cf = tier1_map.get(f"{it['field']}||{it['template_key']}")
        if not cf:
            continue
        cls = cf.get("clause_classification", "unknown")
        occ = it["total_occurrences"]
        cls_unw[cls] += 1
        cls_occ[cls] += occ
        cls_by_field_occ[it["field"]][cls] += occ
        final_flag_occ[cf.get("is_listed_dollar_final_rate", "unclear")] += it["total_occ_with_dollar"]
        for m in cf.get("mechanism_types") or []:
            mech_unw[m] += 1
            mech_occ[m] += occ
        if cls == "executable_pricing_rule":
            if cf.get("requires_external_table"):
                exec_ext_t += 1
                exec_ext_occ += occ
            else:
                exec_self_t += 1
                exec_self_occ += occ

    # Hospital-level national rollups (by state, ownership, hospital type, system!)
    hosp_flags = []
    cms_placeholder_hospitals = []
    for h in hospitals:
        st = h.get("state") or ""
        h_has_exec = False
        h_has_self_exec = False
        h_has_stoploss_concrete = False
        h_has_stoploss_vague = False
        h_has_perdiem_concrete = False
        h_has_carveout_concrete = False
        h_has_cost_outlier_concrete = False
        h_has_pct_charges = False
        h_has_modifiable_base = False
        h_has_cms_placeholder = False
        h_has_real_gcp = False
        mechs_seen = set()

        for t in h.get("templates") or []:
            cf = tier1_map.get(f"{t['field']}||{t['template_key']}")
            if not cf:
                continue
            cls = cf.get("clause_classification")
            mechs = set(cf.get("mechanism_types") or [])
            params = cf.get("executable_params") or {}
            if cf.get("is_cms_placeholder_example"):
                h_has_cms_placeholder = True
                continue
            if t["field"] == "general_contract_provisions" and cls in ("executable_pricing_rule", "partial_rule_missing_params"):
                h_has_real_gcp = True
            if cf.get("is_listed_dollar_final_rate") == "base_rate_modifiable":
                h_has_modifiable_base = True
            mechs_seen |= mechs
            if cls == "executable_pricing_rule":
                h_has_exec = True
                if not cf.get("requires_external_table"):
                    h_has_self_exec = True
                if params.get("stop_loss_threshold_dollars") is not None:
                    h_has_stoploss_concrete = True
                if params.get("additional_day_rate_dollars") is not None or params.get("tiered_per_diem_schedule") or params.get("stop_loss_per_diem_dollars") is not None:
                    h_has_perdiem_concrete = True
                if params.get("carveout_pct") is not None or params.get("carveout_threshold_dollars") is not None:
                    h_has_carveout_concrete = True
                if params.get("outlier_ccr") is not None or params.get("outlier_fixed_loss_dollars") is not None:
                    h_has_cost_outlier_concrete = True
                if params.get("percent_of_charges") is not None:
                    h_has_pct_charges = True
            elif cls == "partial_rule_missing_params":
                if mechs & {"stop_loss_first_dollar", "stop_loss_excess_only", "stop_loss_to_per_diem", "cost_based_outlier"} or "stop" in (t["template_key"].lower()) or "outlier" in (t["template_key"].lower()):
                    h_has_stoploss_vague = True

        if h_has_cms_placeholder:
            cms_placeholder_hospitals.append({"oria_id": h["oria_id"], "name": h["display_name"], "state": st, "system": h["health_system"]})

        s = h.get("stats") or {}
        hosp_flags.append({
            "oria_id": h["oria_id"],
            "display_name": h["display_name"],
            "state": st,
            "city": h.get("city") or "",
            "health_system": h.get("health_system") or "",
            "cms_hospital_type": h.get("cms_hospital_type") or "Unmatched/Other",
            "cms_ownership": h.get("cms_ownership") or "Unknown",
            "is_acute_clinical": is_acute_or_clinical_hospital(h),
            "shared_facility_count": h.get("shared_facility_count", 1),
            "version": (h.get("meta") or {}).get("version", ""),
            "last_updated_on": (h.get("meta") or {}).get("last_updated_on", ""),
            "mrf_url": (h.get("meta") or {}).get("mrf_url", ""),
            "total_rates": s.get("total_payer_rate_entries", 0),
            "total_with_dollar": s.get("total_with_dollar", 0),
            "total_with_freetext": s.get("total_with_any_freetext", 0),
            "total_with_dollar_and_freetext": s.get("total_with_dollar_and_freetext", 0),
            "total_count_zero": s.get("total_with_count_zero", 0),
            "total_count_nonzero": s.get("total_with_count_nonzero", 0),
            "has_real_gcp": h_has_real_gcp,
            "has_cms_placeholder": h_has_cms_placeholder,
            "has_exec": h_has_exec,
            "has_self_exec": h_has_self_exec,
            "has_stoploss_concrete": h_has_stoploss_concrete,
            "has_stoploss_vague_only": h_has_stoploss_vague and not h_has_stoploss_concrete,
            "has_perdiem_concrete": h_has_perdiem_concrete,
            "has_carveout_concrete": h_has_carveout_concrete,
            "has_cost_outlier_concrete": h_has_cost_outlier_concrete,
            "has_pct_charges": h_has_pct_charges,
            "has_modifiable_base": h_has_modifiable_base,
        })

    # Aggregate national KPIs
    n_h = len(hosp_flags)
    tot_rates = sum(x["total_rates"] for x in hosp_flags)
    tot_ft = sum(x["total_with_freetext"] for x in hosp_flags)
    tot_c0 = sum(x["total_count_zero"] for x in hosp_flags)
    tot_cnz = sum(x["total_count_nonzero"] for x in hosp_flags)
    states_covered = sorted({x["state"] for x in hosp_flags if x["state"] in US_STATES})

    # State-level rollup
    by_state = defaultdict(lambda: Counter())
    for x in hosp_flags:
        st = x["state"]
        if st not in US_STATES:
            continue
        by_state[st]["hospitals"] += 1
        by_state[st]["facilities"] += x["shared_facility_count"]
        by_state[st]["has_exec"] += int(x["has_exec"])
        by_state[st]["has_stoploss_concrete"] += int(x["has_stoploss_concrete"])
        by_state[st]["has_stoploss_vague_only"] += int(x["has_stoploss_vague_only"])
        by_state[st]["has_perdiem_concrete"] += int(x["has_perdiem_concrete"])
        by_state[st]["has_carveout_concrete"] += int(x["has_carveout_concrete"])
        by_state[st]["has_real_gcp"] += int(x["has_real_gcp"])

    # Ownership-level rollup (acute clinical hospitals only for clean comparison!)
    by_ownership = defaultdict(lambda: Counter())
    for x in hosp_flags:
        if not x["is_acute_clinical"]:
            continue
        ow = x["cms_ownership"]
        by_ownership[ow]["hospitals"] += 1
        by_ownership[ow]["has_exec"] += int(x["has_exec"])
        by_ownership[ow]["has_stoploss_concrete"] += int(x["has_stoploss_concrete"])
        by_ownership[ow]["has_stoploss_vague_only"] += int(x["has_stoploss_vague_only"])
        by_ownership[ow]["has_perdiem_concrete"] += int(x["has_perdiem_concrete"])
        by_ownership[ow]["has_carveout_concrete"] += int(x["has_carveout_concrete"])

    compile_summary = {
        "national_corpus": {
            "unique_hospital_mrfs_parsed": n_h,
            "facilities_represented": sum(x["shared_facility_count"] for x in hosp_flags),
            "acute_clinical_hospitals": sum(1 for x in hosp_flags if x["is_acute_clinical"]),
            "states_and_dc_covered": len(states_covered),
            "states_list": states_covered,
            "total_payer_rate_entries": tot_rates,
            "total_rows_with_freetext": tot_ft,
            "pct_rows_with_freetext": round(tot_ft / max(tot_rates, 1) * 100, 1),
            "count_zero_rows": tot_c0,
            "count_nonzero_rows": tot_cnz,
            "pct_count_zero_lookback": round(tot_c0 / max(tot_c0 + tot_cnz, 1) * 100, 1),
            "hospitals_with_executable_rule": sum(1 for x in hosp_flags if x["has_exec"]),
            "pct_hospitals_with_executable_rule": round(sum(1 for x in hosp_flags if x["has_exec"]) / max(n_h, 1) * 100, 1),
            "hospitals_with_stoploss_concrete": sum(1 for x in hosp_flags if x["has_stoploss_concrete"]),
            "pct_hospitals_with_stoploss_concrete": round(sum(1 for x in hosp_flags if x["has_stoploss_concrete"]) / max(n_h, 1) * 100, 1),
            "hospitals_omitting_stoploss_threshold": sum(1 for x in hosp_flags if not x["has_stoploss_concrete"]),
            "pct_hospitals_omitting_stoploss_threshold": round(sum(1 for x in hosp_flags if not x["has_stoploss_concrete"]) / max(n_h, 1) * 100, 1),
            "hospitals_vague_stoploss_only": sum(1 for x in hosp_flags if x["has_stoploss_vague_only"]),
            "hospitals_with_perdiem_concrete": sum(1 for x in hosp_flags if x["has_perdiem_concrete"]),
            "pct_hospitals_with_perdiem_concrete": round(sum(1 for x in hosp_flags if x["has_perdiem_concrete"]) / max(n_h, 1) * 100, 1),
            "hospitals_with_carveout_concrete": sum(1 for x in hosp_flags if x["has_carveout_concrete"]),
            "pct_hospitals_with_carveout_concrete": round(sum(1 for x in hosp_flags if x["has_carveout_concrete"]) / max(n_h, 1) * 100, 1),
            "hospitals_with_real_gcp": sum(1 for x in hosp_flags if x["has_real_gcp"]),
            "pct_hospitals_with_real_gcp": round(sum(1 for x in hosp_flags if x["has_real_gcp"]) / max(n_h, 1) * 100, 1),
            "hospitals_with_cms_placeholder_copy_paste": len(cms_placeholder_hospitals),
            "cms_placeholder_sample": cms_placeholder_hospitals[:25],
        },
        "signal_vs_slop": {
            "global_unique_templates_total": len(templates),
            "tier1_templates_compiled": len(tier1_map),
            "tier2_exact_clauses_compiled": len(tier2_map),
            "tier1_occurrence_coverage_pct": round(cov_pct, 2),
            "unweighted_counts": dict(cls_unw),
            "unweighted_pct": {k: round(v / max(sum(cls_unw.values()), 1) * 100, 1) for k, v in cls_unw.items()},
            "occurrence_weighted_counts": dict(cls_occ),
            "occurrence_weighted_pct": {k: round(v / max(sum(cls_occ.values()), 1) * 100, 1) for k, v in cls_occ.items()},
            "executable_breakdown": {
                "self_contained_templates": exec_self_t,
                "requires_external_table_templates": exec_ext_t,
                "self_contained_occurrences": exec_self_occ,
                "requires_external_table_occurrences": exec_ext_occ,
            },
            "by_field_occurrence_weighted": {f: dict(c) for f, c in cls_by_field_occ.items()},
            "mechanisms_unweighted": dict(mech_unw.most_common()),
            "mechanisms_occurrence_weighted": dict(mech_occ.most_common()),
            "listed_dollar_final_flag_weighted": dict(final_flag_occ),
        },
        "by_state": {st: dict(c) for st, c in sorted(by_state.items())},
        "by_ownership_acute": {ow: dict(c) for ow, c in sorted(by_ownership.items())},
        "flash_vs_neon_qa_audit": qa_summary,
        "gcp_vertex_spend": {
            "tier1_flash": tier1_spend,
            "tier2_exact_flash": tier2_spend,
            "tier3_neon_qa": neon_spend,
            "total_stage3_usd": round(tier1_spend["usd"] + tier2_spend["usd"] + neon_spend["usd"], 4),
        },
    }

    with open(RAW_DIR / "national_compile_summary.json", "w") as f:
        json.dump(compile_summary, f, indent=2)
    with open(RAW_DIR / "hospital_flags.json", "w") as f:
        json.dump(hosp_flags, f)

    print("\n=== STAGE 3 NATIONAL COMPILATION SUMMARY ===")
    print(json.dumps(compile_summary["national_corpus"], indent=2))
    print("Signal vs Slop (occ %):", compile_summary["signal_vs_slop"]["occurrence_weighted_pct"])
    print("Flash vs Neon QA:", {k: v for k, v in qa_summary.items() if k != "disagreements_sample"})
    print("Stage 3 Vertex AI Spend:", compile_summary["gcp_vertex_spend"]["total_stage3_usd"])


if __name__ == "__main__":
    main()
