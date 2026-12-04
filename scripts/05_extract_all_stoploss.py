#!/usr/bin/env python3
"""
Stage 5 (v2 Comprehensive): Extract every concrete inpatient stop-loss / outlier
pricing contract across all US clinical hospital MRFs in Trilliant Health Oria's catalog.

v2 improvements over v1:
- Captures inpatient DRG rows across BOTH `ms_drg` AND `other_code1`/`other_code2`
  (APR-DRG, DRG, MS-DRG), plus inpatient rows with concrete stop-loss text.
- Does NOT drop hospitals that leave `standard_charge_dollar` NULL when using an
  algorithm: extracts base rate from `standard_charge_dollar`, embedded text
  ("Fee schedule rate ($X)" / "Case rate ($X)"), or leaves base as None while still
  capturing the exact stop-loss threshold and percentage/daily rate.
- Joins hospital-level `general_contract_provisions` (non-placeholder stop-loss
  provisions) to that hospital's inpatient flat-rate rows.
- Keeps distinct (payer, plan, rule) stop-loss contracts rather than collapsing
  different plans with different thresholds/percentages.
"""

import argparse
import json
import os
import re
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

PROC_GROUP_MAP = {
    **{c: "childbirth" for c in ("768", "783", "784", "785", "786", "787", "788", "805", "806", "807")},
    **{c: "heart" for c in ("002", "216", "219", "231", "232", "234", "235", "236", "245", "247", "250", "251", "260", "262", "280", "281", "282")},
    **{c: "pneumonia" for c in ("193", "194", "195")},
    **{c: "sepsis_icu" for c in ("003", "004", "207", "208", "870", "871", "872")},
    **{c: "abdominal" for c in ("329", "330", "331", "338", "339", "340", "341", "342", "343", "417", "418", "419")},
    **{c: "ortho_spine" for c in ("453", "454", "455", "459", "460", "469", "470", "472")},
    **{c: "stroke" for c in ("061", "062", "063", "064", "065", "066")},
    **{c: "newborn" for c in ("789", "790", "791", "792", "793", "794", "795")},
    **{c: "transplant" for c in ("001", "005", "006", "007", "008", "014", "650", "651", "652")},
}

LEADING_RATE_RE = re.compile(
    r"^(?:(?:fee\s+schedule|case|drg|base)\s+rate\s*\(\s*\$([\d,]+(?:\.\d+)?)\s*\)\s*[.;:\-|]*\s*)",
    re.IGNORECASE,
)
CCR_RE = re.compile(r"cost[\s\-]+to[\s\-]+charge\s+ratio|\bccr\b|fixed[\s\-]+loss\s+threshold", re.IGNORECASE)
GOVT_PLAN_RE = re.compile(
    r"\b(medicaid|medicare|better\s+health|healthy\s+horizons|molina\s+medicaid|soonercare|medi-cal|chip|peach\s+state|amerigroup|caresource)\b",
    re.IGNORECASE,
)
HAS_MONEY_OR_NUM_RE = re.compile(r"\$[\d,]+|\b\d{2,3},\d{3}\b|\b\d{5,}\b")
CMS_PLACEHOLDER_RE = re.compile(r"platform\s+health\s+insurance|region\s+health\s+insurance", re.IGNORECASE)
SL_SIGNAL_RE = re.compile(r"stop|outlier|threshold|exceed|greater\s+than|in\s+excess|catastrophic", re.IGNORECASE)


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


def extract_embedded_base_and_sig(txt: str) -> tuple[float | None, str]:
    m = LEADING_RATE_RE.match(txt)
    if m:
        try:
            val = float(m.group(1).replace(",", ""))
        except ValueError:
            val = None
        rest = txt[m.end():].strip()
        return (val if val and val >= 500 else None), (rest[:900] if rest else txt[:900])
    return None, txt[:900]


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


def infer_proc_group_from_desc(code: str, code_type: str, desc: str) -> str | None:
    if code_type == "MS-DRG" and code in PROC_GROUP_MAP:
        return PROC_GROUP_MAP[code]
    d = (desc or "").lower()
    if any(k in d for k in ("cesarean", "c-section", "vaginal delivery", "delivery")):
        return "childbirth"
    if any(k in d for k in ("coronary", "bypass", "cardiac valve", "myocardial infarction", "heart attack", "stent", "pacemaker", "defibrillator")):
        return "heart"
    if "pneumonia" in d:
        return "pneumonia"
    if any(k in d for k in ("sepsis", "septicemia", "ecmo", "tracheostomy", "ventilator", "respiratory failure")):
        return "sepsis_icu"
    if any(k in d for k in ("bowel", "cholecystectomy", "gallbladder", "appendectomy", "bariatric")):
        return "abdominal"
    if any(k in d for k in ("joint replacement", "hip", "knee", "spinal fusion")):
        return "ortho_spine"
    if any(k in d for k in ("stroke", "intracranial hemorrhage", "cerebral infarction")):
        return "stroke"
    if any(k in d for k in ("newborn", "neonate")):
        return "newborn"
    if "transplant" in d:
        return "transplant"
    return None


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
        ms_drg_c = col("ms_drg")
        oc1_c = col("other_code1")
        oc1t_c = col("other_code1_type")
        oc2_c = col("other_code2")
        oc2t_c = col("other_code2_type")
        set_c = f"lower(coalesce({col('enriched_setting')}, {col('setting')}, ''))"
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

        ms_drg_int = f"try_cast(trim(trim({ms_drg_c}), '\"') AS INTEGER)"
        oc1_is_drg = f"(contains(upper(coalesce({oc1t_c}, '')), 'DRG') AND length(trim(trim(coalesce({oc1_c}, '')), '\"')) BETWEEN 1 AND 8)"
        oc2_is_drg = f"(contains(upper(coalesce({oc2t_c}, '')), 'DRG') AND length(trim(trim(coalesce({oc2_c}, '')), '\"')) BETWEEN 1 AND 8)"

        code_expr = f"""
            CASE
                WHEN {ms_drg_int} BETWEEN 1 AND 999 THEN lpad(CAST({ms_drg_int} AS VARCHAR), 3, '0')
                WHEN {oc1_is_drg} THEN trim(trim({oc1_c}), '"')
                WHEN {oc2_is_drg} THEN trim(trim({oc2_c}), '"')
                ELSE ''
            END
        """
        code_type_expr = f"""
            CASE
                WHEN {ms_drg_int} BETWEEN 1 AND 999 THEN 'MS-DRG'
                WHEN {oc1_is_drg} THEN upper(trim(trim({oc1t_c}), '"'))
                WHEN {oc2_is_drg} THEN upper(trim(trim({oc2t_c}), '"'))
                ELSE ''
            END
        """
        is_inpatient_drg = f"(({ms_drg_int} BETWEEN 1 AND 999) OR {oc1_is_drg} OR {oc2_is_drg})"

        # Pull inpatient DRG stop-loss candidate rows (INCLUDING rows where standard_charge_dollar is NULL!)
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
                    {code_expr} AS drg_code,
                    {code_type_expr} AS drg_type,
                    {dol_c} AS dol,
                    {gross_c} AS gross,
                    {med_c} AS med,
                    {p90_c} AS p90,
                    trim(coalesce(CAST({cnt_c} AS VARCHAR), '')) AS cnt_s
                FROM standard_charge_details
                WHERE {is_inpatient_drg}
                  AND ({dol_c} IS NULL OR ({dol_c} BETWEEN 500 AND 2000000))
            ),
            unioned AS (
                SELECT 'negotiated_algorithm' AS fld, algo AS txt, payer, plan, payer_group, payer_type, meth, descr, drg_code, drg_type, dol, gross, med, p90, cnt_s
                FROM base WHERE length(algo) > 12
                UNION ALL
                SELECT 'additional_generic_notes' AS fld, gnotes AS txt, payer, plan, payer_group, payer_type, meth, descr, drg_code, drg_type, dol, gross, med, p90, cnt_s
                FROM base WHERE length(gnotes) > 12
                UNION ALL
                SELECT 'additional_payer_notes' AS fld, pnotes AS txt, payer, plan, payer_group, payer_type, meth, descr, drg_code, drg_type, dol, gross, med, p90, cnt_s
                FROM base WHERE length(pnotes) > 12 AND pnotes != gnotes
            ),
            filtered AS (
                SELECT
                    *,
                    (
                        CASE WHEN dol BETWEEN 500 AND 2000000 THEN 220 ELSE 0 END
                        + CASE WHEN med > 0 THEN 160 ELSE 0 END
                        + CASE WHEN p90 > 0 THEN 60 ELSE 0 END
                        + CASE WHEN cnt_s NOT IN ('', '0', 'null', 'NULL', 'N/A', 'None') THEN 80 ELSE 0 END
                        + CASE WHEN payer_type = 'Commercial' THEN 60 ELSE 0 END
                        + CASE WHEN drg_type = 'MS-DRG' THEN 40 ELSE 0 END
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
                drg_code,
                arg_max(drg_type, row_score) AS drg_type,
                arg_max(plan, row_score) AS plan,
                arg_max(payer_group, row_score) AS payer_group,
                arg_max(payer_type, row_score) AS payer_type,
                arg_max(meth, row_score) AS meth,
                arg_max(descr, row_score) AS descr,
                arg_max(dol, row_score) AS dol,
                arg_max(gross, row_score) AS gross,
                arg_max(med, row_score) AS med,
                arg_max(p90, row_score) AS p90,
                arg_max(cnt_s, row_score) AS cnt_s
            FROM filtered
            GROUP BY 1, 2, 3, 4
        """
        rows = con.execute(sql).fetchall()

        grouped: dict[tuple[str, str, str], dict] = {}
        for r in rows:
            fld = r[0]
            txt = clean_str(r[1])
            payer = clean_str(r[2])
            drg_code = clean_str(r[3])
            drg_type = clean_str(r[4]) or "MS-DRG"
            if not txt or not payer or not drg_code or CMS_PLACEHOLDER_RE.search(txt) or CMS_PLACEHOLDER_RE.search(payer):
                continue
            if CCR_RE.search(txt):
                continue
            if not HAS_MONEY_OR_NUM_RE.search(txt):
                continue
            emb_base, sig = extract_embedded_base_and_sig(txt)
            if not HAS_MONEY_OR_NUM_RE.search(sig):
                continue

            key = (fld, payer.lower(), sig)
            grp = grouped.get(key)
            if grp is None:
                grp = {
                    "field": fld,
                    "payer_name": payer,
                    "plan_name": clean_str(r[5]),
                    "payer_group": clean_str(r[6]),
                    "payer_type": clean_str(r[7]),
                    "rule_signature": sig,
                    "template_key": make_template_key(sig),
                    "verbatim_clause": txt,
                    "drg_count": 0,
                    "has_base_dollar": False,
                    "drgs_by_group": {},
                    "fallback_drg": None,
                }
                grouped[key] = grp

            raw_dol = round(float(r[10]), 2) if (r[10] is not None and r[10] == r[10] and 500 <= float(r[10]) <= 2_000_000) else None
            dol = raw_dol if raw_dol is not None else emb_base
            gross = round(float(r[11]), 2) if (r[11] is not None and r[11] == r[11]) else None
            med = round(float(r[12]), 2) if (r[12] is not None and r[12] == r[12] and r[12] > 0) else None
            p90 = round(float(r[13]), 2) if (r[13] is not None and r[13] == r[13] and r[13] > 0) else None
            cnt_s = clean_str(r[14])
            meth = clean_str(r[8])
            descr = clean_str(r[9])

            if dol is not None:
                grp["has_base_dollar"] = True
            grp["drg_count"] += 1
            pg = infer_proc_group_from_desc(drg_code, drg_type, descr)
            score = (
                (300 if dol is not None else 0)
                + (400 if med and dol and med > dol * 1.15 else (150 if med else 0))
                + (80 if p90 else 0)
                + (60 if cnt_s and cnt_s != "0" else 0)
                + (120 if pg else 0)
                + (40 if drg_type == "MS-DRG" else 0)
                + (40 if dol and 5000 <= dol <= 250000 else 0)
            )
            drg_obj = {
                "code": drg_code,
                "code_type": drg_type,
                "desc": descr,
                "base": dol,
                "gross": gross,
                "med": med,
                "p90": p90,
                "cnt": cnt_s,
                "meth": meth,
            }
            if pg:
                prev = grp["drgs_by_group"].get(pg)
                if prev is None or score > prev[0]:
                    grp["drgs_by_group"][pg] = (score, drg_obj)
            if grp["fallback_drg"] is None or score > grp["fallback_drg"][0]:
                grp["fallback_drg"] = (score, drg_obj)
                grp["verbatim_clause"] = txt
                if clean_str(r[5]):
                    grp["plan_name"] = clean_str(r[5])

        # Also join any non-placeholder stop-loss general_contract_provisions to inpatient flat rates!
        gcp_sl = [g for g in gcp_items if SL_SIGNAL_RE.search(g["text"]) and HAS_MONEY_OR_NUM_RE.search(g["text"]) and not CCR_RE.search(g["text"])]
        if gcp_sl:
            base_rows = con.execute(f"""
                SELECT
                    coalesce({payer_c}, '') AS payer,
                    coalesce({plan_c}, '') AS plan,
                    coalesce({pg_c}, '') AS payer_group,
                    coalesce({pt_c}, '') AS payer_type,
                    {meth_c} AS meth,
                    left(coalesce({desc_c}, ''), 160) AS descr,
                    {code_expr} AS drg_code,
                    {code_type_expr} AS drg_type,
                    {dol_c} AS dol,
                    {med_c} AS med
                FROM standard_charge_details
                WHERE {is_inpatient_drg}
                  AND {dol_c} BETWEEN 1000 AND 2000000
                  AND lower({meth_c}) NOT LIKE '%per diem%'
                LIMIT 20000
            """).fetchall()
            for g in gcp_sl:
                gp_low = g["payer_name"].lower()
                matched_by_payer: dict[str, list] = defaultdict(list)
                for br in base_rows:
                    bp = clean_str(br[0])
                    if not bp:
                        continue
                    if gp_low and gp_low not in bp.lower() and bp.lower() not in gp_low:
                        continue
                    matched_by_payer[bp].append(br)
                for bp, mrows in list(matched_by_payer.items())[:15]:
                    sig = g["text"][:900]
                    key = ("general_contract_provisions", bp.lower(), sig)
                    if key in grouped:
                        continue
                    drgs_by_g = {}
                    fb = None
                    for br in mrows:
                        dc = clean_str(br[6])
                        dt = clean_str(br[7]) or "MS-DRG"
                        desc = clean_str(br[5])
                        dol = round(float(br[8]), 2)
                        med = round(float(br[9]), 2) if (br[9] is not None and br[9] == br[9] and br[9] > 0) else None
                        pg = infer_proc_group_from_desc(dc, dt, desc)
                        dobj = {"code": dc, "code_type": dt, "desc": desc, "base": dol, "gross": None, "med": med, "p90": None, "cnt": "", "meth": clean_str(br[4])}
                        sc = (200 if pg else 0) + (100 if med else 0) + (40 if dt == "MS-DRG" else 0)
                        if pg and (pg not in drgs_by_g or sc > drgs_by_g[pg][0]):
                            drgs_by_g[pg] = (sc, dobj)
                        if fb is None or sc > fb[0]:
                            fb = (sc, dobj)
                    grouped[key] = {
                        "field": "general_contract_provisions",
                        "payer_name": bp,
                        "plan_name": g["plan_name"] or clean_str(mrows[0][1]),
                        "payer_group": clean_str(mrows[0][2]),
                        "payer_type": clean_str(mrows[0][3]),
                        "rule_signature": sig,
                        "template_key": make_template_key(sig),
                        "verbatim_clause": g["text"],
                        "drg_count": len(mrows),
                        "has_base_dollar": True,
                        "drgs_by_group": drgs_by_g,
                        "fallback_drg": fb,
                    }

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
                "has_base_dollar": grp["has_base_dollar"],
                "drgs": drg_list[:10],
            })

        def group_rank(c: dict):
            is_comm = (c.get("payer_type") or "").lower() == "commercial" or not GOVT_PLAN_RE.search(f"{c.get('payer_name','')} {c.get('plan_name','')}")
            has_sl_word = any(k in c["rule_signature"].lower() for k in ("stop loss", "stop-loss", "stoploss", "outlier", "threshold", "exceed"))
            return (0 if is_comm else 1, 0 if c["has_base_dollar"] else 1, 0 if has_sl_word else 1, -c["drg_count"], c["payer_name"])

        contracts.sort(key=group_rank)
        return {
            "meta": meta,
            "contracts": contracts[:160],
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
    ap.add_argument("--out", default=str(RAW_DIR / "stoploss_national_v2.jsonl"))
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
