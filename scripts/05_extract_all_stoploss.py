#!/usr/bin/env python3
"""
Stage 5 (Comprehensive): Extract every inpatient stop-loss / outlier pricing contract
across all US clinical hospital MRFs in Trilliant Health Oria's catalog.

Unlike Stage 2 (which kept only 2 exemplar rows per template), this extractor keeps
every distinct (hospital, payer, stop-loss rule) along with up to 12 representative
inpatient MS-DRG procedures spanning distinct clinical groups, so the resulting open
dataset and lookup cover thousands of real stop-loss contracts across all US states.
"""

import argparse
import gzip
import json
import os
import re
import sys
import tempfile
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import duckdb
import httpx

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data" / "raw"

NON_ACUTE_TYPES = {
    "Psychiatric",
    "Inferred Specialty/Behavioral/Rehab",
    "Rural Emergency Hospital",
    "Long-term",
}
NON_ACUTE_NAME_KW = (
    "psychiatric", "behavioral", "rehabilitation", "rehab ", "mental health",
    "encompass", "acadia", "addiction", "recovery", "kindred hospital",
    "select specialty", "pam health", "cornerstone specialty",
)

# Priority everyday inpatient MS-DRGs grouped by clinical area
PROC_GROUP_MAP = {
    # Childbirth & C-section
    **{c: "childbirth" for c in ("768", "783", "784", "785", "786", "787", "788", "805", "806", "807")},
    # Heart surgery & heart attack
    **{c: "heart" for c in ("002", "216", "219", "231", "232", "234", "235", "236", "245", "247", "250", "251", "260", "262", "280", "281", "282")},
    # Pneumonia
    **{c: "pneumonia" for c in ("193", "194", "195")},
    # Sepsis & ICU ventilation
    **{c: "sepsis_icu" for c in ("003", "004", "207", "208", "870", "871", "872")},
    # Bowel & abdominal surgery
    **{c: "abdominal" for c in ("329", "330", "331", "338", "339", "340", "341", "342", "343", "417", "418", "419")},
    # Joint & spine surgery
    **{c: "ortho_spine" for c in ("453", "454", "455", "459", "460", "469", "470", "472")},
    # Stroke & brain hemorrhage
    **{c: "stroke" for c in ("061", "062", "063", "064", "065", "066")},
    # Newborn intensive care
    **{c: "newborn" for c in ("789", "790", "791", "792", "793", "794", "795")},
    # Transplants
    **{c: "transplant" for c in ("001", "005", "006", "007", "008", "014", "650", "651", "652")},
}

# Strip leading per-DRG base-rate prefix so identical stop-loss rules across DRGs group together
LEADING_RATE_RE = re.compile(
    r"^(?:(?:fee\s+schedule|case|drg|base)\s+rate\s*\(\s*\$[\d,]+(?:\.\d+)?\s*\)\s*[.;:\-|]*\s*)",
    re.IGNORECASE,
)
# Skip Medicare/Medicaid cost-to-charge-ratio (CCR) outlier formulas that cannot be computed from billed charges alone
CCR_RE = re.compile(r"cost[\s\-]+to[\s\-]+charge\s+ratio|\bccr\b|fixed[\s\-]+loss\s+threshold", re.IGNORECASE)
GOVT_PLAN_RE = re.compile(r"\b(medicaid|medicare|better\s+health|healthy\s+horizons|molina\s+medicaid|soonercare|medi-cal|chip)\b", re.IGNORECASE)

# Keep only clauses that actually contain a dollar figure or high-charge threshold signal
HAS_MONEY_OR_NUM_RE = re.compile(r"\$[\d,]+|\b\d{2,3},\d{3}\b|\b\d{5,}\b")
CMS_PLACEHOLDER_RE = re.compile(r"platform\s+health\s+insurance|region\s+health\s+insurance", re.IGNORECASE)


def clean_str(v) -> str:
    if v is None:
        return ""
    s = str(v).strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            u = json.loads(s)
            if isinstance(u, str):
                s = u.strip()
        except Exception:
            s = s[1:-1].strip()
    s = re.sub(r"\s+", " ", s).strip()
    if s.lower() in ("", "null", "none", "n/a", "na", "-", "--", "nan"):
        return ""
    return s


def make_rule_signature(txt: str) -> str:
    """Normalize per-DRG base rate prefix while keeping stop-loss dollar thresholds & percentages intact."""
    s = LEADING_RATE_RE.sub("", txt).strip()
    return s[:900] if s else txt[:900]


def make_template_key(sig: str) -> str:
    t = re.sub(r"\$[\d,]+(?:\.\d+)?", "<USD>", sig)
    t = re.sub(r"\b\d+(?:,\d{3})*(?:\.\d+)?%", "<PCT>", t)
    t = re.sub(r"\b\d+(?:,\d{3})*\.\d+\b", "<DEC>", t)
    t = re.sub(r"\b\d{1,3}(?:,\d{3})+\b", "<INT>", t)
    t = re.sub(r"\b\d{2,}\b", "<INT>", t)
    return t[:600]


def is_clinical_hospital(h: dict) -> bool:
    if h.get("cms_hospital_type") in NON_ACUTE_TYPES:
        return False
    blob = f"{h.get('display_name', '')} {h.get('hospital_name', '')}".lower()
    if any(k in blob for k in NON_ACUTE_NAME_KW):
        return False
    return True


def parse_gcp_provisions(raw_gcp: str) -> list[dict]:
    txt = clean_str(raw_gcp)
    if not txt or CMS_PLACEHOLDER_RE.search(txt):
        return []
    out = []
    if txt.startswith(("[", "{")):
        try:
            parsed = json.loads(txt)
            items = parsed if isinstance(parsed, list) else [parsed]
            for it in items:
                if isinstance(it, dict):
                    p = clean_str(it.get("provisions") or it.get("general_contract_provisions") or it.get("description") or "")
                    if p and not CMS_PLACEHOLDER_RE.search(p):
                        out.append({
                            "payer_name": clean_str(it.get("payer_name")),
                            "plan_name": clean_str(it.get("plan_name")),
                            "text": p,
                        })
                elif isinstance(it, str):
                    p = clean_str(it)
                    if p and not CMS_PLACEHOLDER_RE.search(p):
                        out.append({"payer_name": "", "plan_name": "", "text": p})
            if out:
                return out
        except Exception:
            pass
    for part in txt.split("||"):
        p = clean_str(part)
        if p and not CMS_PLACEHOLDER_RE.search(p):
            segs = [clean_str(x) for x in p.split("|")]
            out.append({
                "text": segs[0],
                "payer_name": segs[1] if len(segs) > 1 else "",
                "plan_name": segs[2] if len(segs) > 2 else "",
            })
    return out


def extract_hospital_stoploss(db_path: str, duckdb_threads: int = 2) -> dict:
    con = duckdb.connect(db_path, read_only=True)
    try:
        con.execute(f"SET threads = {duckdb_threads};")
        con.execute("SET memory_limit = '2GB';")
        con.execute("SET preserve_insertion_order = false;")

        tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        meta = {
            "mrf_hospital_name": "",
            "mrf_city": "",
            "mrf_state": "",
            "version": "",
            "last_updated_on": "",
            "mrf_url": "",
            "source_page_url": "",
        }
        gcp_items = []

        if "hospitals" in tables:
            hcols = {r[0] for r in con.execute("DESCRIBE hospitals").fetchall()}
            sel = [
                "hospital_name" if "hospital_name" in hcols else "''",
                "enriched_hospital_city" if "enriched_hospital_city" in hcols else ("hospital_city" if "hospital_city" in hcols else "''"),
                "hospital_state" if "hospital_state" in hcols else "''",
                "version" if "version" in hcols else "''",
                "CAST(last_updated_on AS VARCHAR)" if "last_updated_on" in hcols else "''",
                "general_contract_provisions" if "general_contract_provisions" in hcols else "NULL",
            ]
            hrow = con.execute(f"SELECT {', '.join(sel)} FROM hospitals LIMIT 1").fetchone()
            if hrow:
                meta["mrf_hospital_name"] = clean_str(hrow[0])
                meta["mrf_city"] = clean_str(hrow[1])
                meta["mrf_state"] = clean_str(hrow[2]).upper()
                meta["version"] = clean_str(hrow[3])
                meta["last_updated_on"] = clean_str(hrow[4])
                gcp_items = parse_gcp_provisions(hrow[5])

        if "source_metadata" in tables:
            scols = {r[0] for r in con.execute("DESCRIBE source_metadata").fetchall()}
            sel = [
                "mrf_url" if "mrf_url" in scols else ("source_url" if "source_url" in scols else "''"),
                "source_page_url" if "source_page_url" in scols else ("hpt_source_page_url" if "hpt_source_page_url" in scols else "''"),
                "CAST(mrf_last_updated_on AS VARCHAR)" if "mrf_last_updated_on" in scols else ("CAST(last_updated_on AS VARCHAR)" if "last_updated_on" in scols else "''"),
            ]
            srow = con.execute(f"SELECT {', '.join(sel)} FROM source_metadata LIMIT 1").fetchone()
            if srow:
                meta["mrf_url"] = clean_str(srow[0])
                meta["source_page_url"] = clean_str(srow[1])
                if not meta["last_updated_on"] and srow[2]:
                    meta["last_updated_on"] = clean_str(srow[2])

        if "standard_charge_details" not in tables:
            return {"meta": meta, "contracts": [], "gcp": gcp_items, "error": "no_scd"}

        cols = {r[0] for r in con.execute("DESCRIBE standard_charge_details").fetchall()}

        def col(name: str, typ: str = "VARCHAR") -> str:
            return name if name in cols else f"CAST(NULL AS {typ})"

        algo_c = col("standard_charge_algorithm")
        gnotes_c = col("additional_generic_notes")
        pnotes_c = col("additional_payer_notes")
        drg_raw = col("ms_drg")
        drg_int = f"try_cast(trim(trim({drg_raw}), '\"') AS INTEGER)"
        dol_c = col("standard_charge_dollar", "DOUBLE")
        gross_c = col("gross_charge", "DOUBLE")
        med_c = col("median_amount", "DOUBLE")
        p90_c = col("percentile_90th", "DOUBLE")
        cnt_c = col("count")
        payer_c = col("payer_name")
        plan_c = col("plan_name")
        pg_c = col("enriched_payer_group")
        pt_c = col("enriched_payer_type")
        meth_c = f"coalesce({col('enriched_methodology')}, {col('methodology')}, '')"
        desc_c = col("description")

        # Pull deduplicated (field, txt, payer, drg) stop-loss candidate rows directly in DuckDB
        sql = f"""
            WITH base AS (
                SELECT
                    trim(trim(coalesce({algo_c}, '')), '"') AS algo,
                    trim(trim(coalesce({gnotes_c}, '')), '"') AS gnotes,
                    trim(trim(coalesce({pnotes_c}, '')), '"') AS pnotes,
                    coalesce({payer_c}, '') AS payer,
                    coalesce({plan_c}, '') AS plan,
                    coalesce({pg_c}, '') AS payer_group,
                    coalesce({pt_c}, '') AS payer_type,
                    {meth_c} AS meth,
                    left(coalesce({desc_c}, ''), 160) AS descr,
                    {drg_int} AS drg_i,
                    {dol_c} AS dol,
                    {gross_c} AS gross,
                    {med_c} AS med,
                    {p90_c} AS p90,
                    trim(coalesce(CAST({cnt_c} AS VARCHAR), '')) AS cnt_s
                FROM standard_charge_details
                WHERE {dol_c} BETWEEN 500 AND 2000000
                  AND {drg_int} BETWEEN 1 AND 999
            ),
            unioned AS (
                SELECT 'negotiated_algorithm' AS fld, algo AS txt, payer, plan, payer_group, payer_type, meth, descr, drg_i, dol, gross, med, p90, cnt_s
                FROM base WHERE length(algo) > 12
                UNION ALL
                SELECT 'additional_generic_notes' AS fld, gnotes AS txt, payer, plan, payer_group, payer_type, meth, descr, drg_i, dol, gross, med, p90, cnt_s
                FROM base WHERE length(gnotes) > 12
                UNION ALL
                SELECT 'additional_payer_notes' AS fld, pnotes AS txt, payer, plan, payer_group, payer_type, meth, descr, drg_i, dol, gross, med, p90, cnt_s
                FROM base WHERE length(pnotes) > 12 AND pnotes != gnotes
            ),
            filtered AS (
                SELECT
                    *,
                    (
                        CASE WHEN med > 0 THEN 200 ELSE 0 END
                        + CASE WHEN p90 > 0 THEN 80 ELSE 0 END
                        + CASE WHEN cnt_s NOT IN ('', '0', 'null', 'NULL', 'N/A', 'None') THEN 100 ELSE 0 END
                        + CASE WHEN payer_type = 'Commercial' THEN 60 ELSE 0 END
                    ) AS row_score
                FROM unioned
                WHERE (
                    contains(lower(txt), 'stop')
                    OR contains(lower(txt), 'outlier')
                    OR contains(lower(txt), 'threshold')
                    OR contains(lower(txt), 'exceed')
                    OR contains(lower(txt), 'greater than')
                    OR contains(lower(txt), 'in excess')
                    OR contains(lower(txt), 'catastrophic')
                    OR (contains(txt, '$') AND (contains(lower(txt), 'charge') OR contains(lower(txt), 'billed')))
                )
            )
            SELECT
                fld,
                txt,
                payer,
                lpad(CAST(drg_i AS VARCHAR), 3, '0') AS drg,
                arg_max(plan, row_score) AS plan,
                arg_max(payer_group, row_score) AS payer_group,
                arg_max(payer_type, row_score) AS payer_type,
                arg_max(meth, row_score) AS meth,
                arg_max(descr, row_score) AS descr,
                arg_max(dol, row_score) AS dol,
                arg_max(gross, row_score) AS gross,
                arg_max(med, row_score) AS med,
                arg_max(p90, row_score) AS p90,
                arg_max(cnt_s, row_score) AS cnt_s,
                COUNT(*) AS plan_variants
            FROM filtered
            GROUP BY 1, 2, 3, 4
        """
        rows = con.execute(sql).fetchall()

        # Group by (fld, payer, rule_signature) so identical stop-loss terms across DRGs combine cleanly
        grouped: dict[tuple[str, str, str], dict] = {}
        for r in rows:
            fld = r[0]
            txt = clean_str(r[1])
            payer = clean_str(r[2])
            drg = r[3]
            if not txt or not payer or CMS_PLACEHOLDER_RE.search(txt) or CMS_PLACEHOLDER_RE.search(payer):
                continue
            if CCR_RE.search(txt):
                continue
            if not HAS_MONEY_OR_NUM_RE.search(txt):
                continue
            sig = make_rule_signature(txt)
            # Also require the stop-loss portion (after stripping leading base rate) to still have a number/dollar
            if not HAS_MONEY_OR_NUM_RE.search(sig):
                continue

            key = (fld, payer.lower(), sig)
            grp = grouped.get(key)
            if grp is None:
                grp = {
                    "field": fld,
                    "payer_name": payer,
                    "plan_name": clean_str(r[4]),
                    "payer_group": clean_str(r[5]),
                    "payer_type": clean_str(r[6]),
                    "rule_signature": sig,
                    "template_key": make_template_key(sig),
                    "verbatim_clause": txt,
                    "drg_count": 0,
                    "drgs_by_group": {},  # group -> (score, drg_dict)
                    "fallback_drg": None, # (score, drg_dict)
                }
                grouped[key] = grp

            dol = round(float(r[9]), 2) if r[9] is not None else None
            gross = round(float(r[10]), 2) if (r[10] is not None and r[10] == r[10]) else None
            med = round(float(r[11]), 2) if (r[11] is not None and r[11] == r[11] and r[11] > 0) else None
            p90 = round(float(r[12]), 2) if (r[12] is not None and r[12] == r[12] and r[12] > 0) else None
            cnt_s = clean_str(r[13])
            meth = clean_str(r[7])
            descr = clean_str(r[8])

            grp["drg_count"] += 1
            pg = PROC_GROUP_MAP.get(drg)
            score = (
                (400 if med and dol and med > dol * 1.15 else (150 if med else 0))
                + (80 if p90 else 0)
                + (60 if cnt_s and cnt_s != "0" else 0)
                + (120 if pg else 0)
                + (40 if 5000 <= (dol or 0) <= 250000 else 0)
            )
            drg_obj = {
                "code": drg,
                "desc": descr,
                "base": dol,
                "gross": gross,
                "med": med,
                "p90": p90,
                "cnt": cnt_s,
                "meth": meth,
                "verbatim": txt if txt != grp["verbatim_clause"] else "",
            }
            if pg:
                prev = grp["drgs_by_group"].get(pg)
                if prev is None or score > prev[0]:
                    grp["drgs_by_group"][pg] = (score, drg_obj)
            if grp["fallback_drg"] is None or score > grp["fallback_drg"][0]:
                grp["fallback_drg"] = (score, drg_obj)
                # Prefer the highest-scoring row's verbatim clause & plan name as representative
                grp["verbatim_clause"] = txt
                if clean_str(r[4]):
                    grp["plan_name"] = clean_str(r[4])

        # Finalize compact contract entries (max 10 diverse clinical procedures per (hospital, payer, rule))
        contracts = []
        for grp in grouped.values():
            drg_list = [v[1] for v in sorted(grp["drgs_by_group"].values(), key=lambda x: -x[0])]
            if not drg_list and grp["fallback_drg"]:
                drg_list = [grp["fallback_drg"][1]]
            contracts.append({
                "field": grp["field"],
                "payer_name": grp["payer_name"],
                "plan_name": grp["plan_name"],
                "payer_group": grp["payer_group"],
                "payer_type": grp["payer_type"],
                "rule_signature": grp["rule_signature"],
                "template_key": grp["template_key"],
                "verbatim_clause": grp["verbatim_clause"],
                "drg_count": grp["drg_count"],
                "drgs": drg_list[:10],
            })

        # Rank commercial billed-charge stop-loss contracts first; keep up to 120 distinct (payer, rule) groups per hospital
        def group_rank(c: dict):
            is_comm = (c.get("payer_type") or "").lower() == "commercial" or not GOVT_PLAN_RE.search(f"{c.get('payer_name','')} {c.get('plan_name','')}")
            has_sl_word = any(k in c["rule_signature"].lower() for k in ("stop loss", "stop-loss", "stoploss", "outlier", "threshold", "exceed"))
            return (0 if is_comm else 1, 0 if has_sl_word else 1, -c["drg_count"], c["payer_name"])

        contracts.sort(key=group_rank)
        return {
            "meta": meta,
            "contracts": contracts[:120],
            "total_contract_groups": len(contracts),
            "gcp": gcp_items[:20],
            "error": None,
        }
    finally:
        con.close()


def process_one(h: dict, tmp_root: str, duckdb_threads: int) -> dict:
    oid = h["oria_id"]
    url = h["duckdb_url"]
    t0 = time.time()
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix=f"{oid[:24]}_", suffix=".duckdb", dir=tmp_root)
        os.close(fd)
        with httpx.Client(timeout=httpx.Timeout(connect=20.0, read=180.0, write=30.0, pool=30.0), follow_redirects=True) as client:
            with client.stream("GET", url) as resp:
                resp.raise_for_status()
                with open(tmp_path, "wb") as f:
                    for chunk in resp.iter_bytes(chunk_size=1 << 18):
                        f.write(chunk)
        extracted = extract_hospital_stoploss(tmp_path, duckdb_threads=duckdb_threads)
        return {
            "oria_id": oid,
            "display_name": h.get("display_name") or h.get("hospital_name") or "",
            "state": h.get("state") or "",
            "city": h.get("city") or "",
            "health_system": h.get("health_system") or "",
            "cms_hospital_type": h.get("cms_hospital_type") or "",
            "cms_ownership": h.get("cms_ownership") or "",
            "shared_facility_count": h.get("shared_facility_count", 1),
            "elapsed_sec": round(time.time() - t0, 2),
            **extracted,
        }
    except Exception as ex:
        return {
            "oria_id": oid,
            "display_name": h.get("display_name") or "",
            "state": h.get("state") or "",
            "elapsed_sec": round(time.time() - t0, 2),
            "meta": {},
            "contracts": [],
            "gcp": [],
            "error": f"{type(ex).__name__}: {str(ex)[:200]}",
        }
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--catalog", default=str(RAW_DIR / "hospital_catalog.json"))
    ap.add_argument("--out", default=str(RAW_DIR / "stoploss_national.jsonl"))
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--duckdb-threads", type=int, default=2)
    ap.add_argument("--tmp-dir", default="/dev/shm" if os.path.isdir("/dev/shm") else tempfile.gettempdir())
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--ids", default="", help="Comma-separated substring filters for testing")
    args = ap.parse_args()

    catalog = json.loads(Path(args.catalog).read_text())
    clinical = [h for h in catalog if is_clinical_hospital(h)]
    if args.ids:
        subs = [s.strip().lower() for s in args.ids.split(",") if s.strip()]
        clinical = [h for h in clinical if any(sub in h["oria_id"].lower() for sub in subs)]
    if args.limit > 0:
        clinical = clinical[: args.limit]

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    done_ids = set()
    if out_path.exists():
        with open(out_path, "r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    done_ids.add(json.loads(line)["oria_id"])
                except Exception:
                    pass

    todo = [h for h in clinical if h["oria_id"] not in done_ids]
    # Process smaller files first for smooth progress, or largest first to avoid long-tail stragglers
    todo.sort(key=lambda h: -(h.get("file_size_bytes") or 0))
    print(f"Clinical hospitals: {len(clinical):,} | Already done: {len(done_ids):,} | Remaining: {len(todo):,} | Workers: {args.workers}")
    if not todo:
        print("Nothing to do.")
        return

    lock = threading.Lock()
    t_start = time.time()
    n_done = 0
    n_with_contracts = 0
    total_contracts = 0
    n_err = 0

    with open(out_path, "a", encoding="utf-8") as fout:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {pool.submit(process_one, h, args.tmp_dir, args.duckdb_threads): h for h in todo}
            for fut in as_completed(futs):
                rec = fut.result()
                with lock:
                    fout.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    fout.flush()
                    n_done += 1
                    if rec.get("error"):
                        n_err += 1
                    c_len = len(rec.get("contracts") or [])
                    if c_len > 0:
                        n_with_contracts += 1
                        total_contracts += c_len
                    if n_done % 50 == 0 or n_done == len(todo):
                        elapsed = time.time() - t_start
                        rate = n_done / max(elapsed, 0.1)
                        eta_m = (len(todo) - n_done) / max(rate, 0.001) / 60.0
                        print(
                            f"[{n_done:,}/{len(todo):,}] {rate:.2f} hosp/s | ETA {eta_m:.1f}m | "
                            f"with_candidates={n_with_contracts:,} | contract_groups={total_contracts:,} | errs={n_err}",
                            flush=True,
                        )

    print(f"Finished in {(time.time() - t_start)/60:.1f} min. Hospitals with stop-loss candidates: {n_with_contracts:,} ({total_contracts:,} groups, {n_err} errors).")


if __name__ == "__main__":
    main()
