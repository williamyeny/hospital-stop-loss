#!/usr/bin/env python3
"""
Stage 2: High-speed national DuckDB free-text & clinical-sample extractor across
Trilliant Health Oria's US Hospital MRF Data Directory (~5,417 unique hospital MRFs
covering 7,916 facilities across all 50 states + DC).

Features:
- Downloads each hospital's pre-parsed DuckDB to temp/shm, runs single-pass DuckDB SQL
  aggregations + clinical-priority arg_max sampling across 100% of rows, and deletes
  the temp file immediately (zero disk bloat).
- Cleans Oria JSON double-quote artifacts and deduplicates copied additional_payer_notes
  vs additional_generic_notes so occurrences are never double-counted.
- Folds interpolated numeric strings into template_keys while preserving top verbatim
  exemplars and high-stakes clinical procedure rows (childbirth, NICU, cardiac, joints,
  sepsis, gallbladder/appendix, stroke, spine, ECMO).
- Checkpoints one compact JSONL line per hospital (resumable after Spot VM preemption).
"""

import argparse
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

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA",
    "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD",
    "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
    "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC",
    "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC",
}

MARQUEE_DRGS = (
    "'768','783','784','785','786','787','788','805','806','807',"
    "'789','790','791','792','793','794','795',"
    "'216','219','231','232','233','234','235','236','246','247','248','249','250','251','280','281','282',"
    "'469','470','870','871','872',"
    "'329','330','331','338','339','340','341','342','343','417','418','419',"
    "'061','062','063','064','065','066','193','194','195','207','208',"
    "'453','454','455','459','460','003','004'"
)

PRICING_KW_RE = re.compile(
    r"(stop[\s\-]?loss|outlier|per[\s\-]?diem|additional\s+day|remaining\s+day|exceed|"
    r"threshold|carve[\s\-]?out|implant|high[\s\-]?cost|percent\s+of|%\s*of|\$[\d,]+|"
    r"lesser\s+of|case\s+rate|tier|day\(?s?\)?\s*\d|trim|cost[\s\-]?to[\s\-]?charge|ccr|"
    r"medicare|formula|billed\s+charge|gross\s+charge|multiple\s+proc)",
    re.IGNORECASE,
)

MAX_TEMPLATES_PER_HOSPITAL = 350
MAX_EXEMPLARS_PER_TEMPLATE = 2


def clean_str(v) -> str:
    if v is None:
        return ""
    s = str(v).strip()
    # Unwrap literal JSON string quotes produced by Oria's JSON parser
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


def make_template_key(text: str) -> str:
    t = re.sub(r"\$[\d,]+(?:\.\d+)?", "<USD>", text)
    t = re.sub(r"\b\d+(?:,\d{3})*(?:\.\d+)?%", "<PCT>", t)
    t = re.sub(r"\b\d+(?:,\d{3})*\.\d+\b", "<DEC>", t)
    t = re.sub(r"\b\d{1,3}(?:,\d{3})+\b", "<INT>", t)
    t = re.sub(r"\b\d{2,}\b", "<INT>", t)
    return t[:600]


def clean_sample_dict(d: dict | None) -> dict | None:
    if not d:
        return None
    out = {}
    for k, v in d.items():
        if isinstance(v, str):
            out[k] = clean_str(v)
        elif isinstance(v, float):
            out[k] = round(v, 2) if (v == v) else None  # guard NaN
        else:
            out[k] = v
    # Drop completely empty sample
    if not any(out.get(k) for k in ("description", "ms_drg", "cpt", "hcpcs", "payer_name", "negotiated_dollar")):
        return None
    return out


def parse_gcp_provisions(raw_gcp: str) -> list[tuple[str, dict | None]]:
    """Parse general_contract_provisions (string, || delimited, or JSON array/object)."""
    txt = clean_str(raw_gcp)
    if not txt:
        return []
    out = []
    if txt.startswith(("[", "{")):
        try:
            parsed = json.loads(txt)
            items = parsed if isinstance(parsed, list) else [parsed]
            for it in items:
                if isinstance(it, str):
                    c = clean_str(it)
                    if c:
                        out.append((c, {"source": "general_contract_provisions"}))
                elif isinstance(it, dict):
                    p = clean_str(it.get("provisions") or it.get("general_contract_provisions") or it.get("description") or "")
                    if p:
                        out.append((p, {
                            "payer_name": clean_str(it.get("payer_name")),
                            "plan_name": clean_str(it.get("plan_name")),
                            "source": "general_contract_provisions",
                        }))
            if out:
                return out
        except Exception:
            pass
    parts = [clean_str(g) for g in txt.split("||") if clean_str(g)]
    return [(p, {"source": "general_contract_provisions"}) for p in parts]


def sql_clean_expr(col: str) -> str:
    """Fast vectorized zero-regex SQL expression that strips outer JSON quotes and NULLs empty/null/none."""
    return f"""
        CASE
            WHEN {col} IS NULL OR length({col}) = 0 THEN NULL
            WHEN lower(trim(trim({col}), '"')) IN ('', 'null', 'none', 'n/a', 'na', '-', '--') THEN NULL
            ELSE trim(trim({col}), '"')
        END
    """


def query_duckdb_hospital(db_path: str, duckdb_threads: int = 2) -> dict:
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
            "mrf_address": "",
            "version": "",
            "last_updated_on": "",
            "attester_name": "",
            "type_2_npi": [],
            "mrf_url": "",
            "source_page_url": "",
            "md5": "",
            "file_format": "",
            "schema_version": "",
            "has_general_contract_provisions": False,
        }
        gcp_items = []

        if "hospitals" in tables:
            hcols = {r[0] for r in con.execute("DESCRIBE hospitals").fetchall()}
            sel_cols = [
                "hospital_name" if "hospital_name" in hcols else "''",
                "enriched_hospital_city" if "enriched_hospital_city" in hcols else ("hospital_city" if "hospital_city" in hcols else "''"),
                "hospital_state" if "hospital_state" in hcols else "''",
                "enriched_hospital_address" if "enriched_hospital_address" in hcols else "''",
                "version" if "version" in hcols else "''",
                "CAST(last_updated_on AS VARCHAR)" if "last_updated_on" in hcols else "''",
                "attester_name" if "attester_name" in hcols else "''",
                "type_2_npi" if "type_2_npi" in hcols else "NULL",
                "general_contract_provisions" if "general_contract_provisions" in hcols else "NULL",
            ]
            hrow = con.execute(f"SELECT {', '.join(sel_cols)} FROM hospitals LIMIT 1").fetchone()
            if hrow:
                meta["mrf_hospital_name"] = clean_str(hrow[0])
                meta["mrf_city"] = clean_str(hrow[1])
                meta["mrf_state"] = clean_str(hrow[2]).upper()
                meta["mrf_address"] = clean_str(hrow[3])
                meta["version"] = clean_str(hrow[4])
                meta["last_updated_on"] = clean_str(hrow[5])
                meta["attester_name"] = clean_str(hrow[6])
                if isinstance(hrow[7], list):
                    meta["type_2_npi"] = [clean_str(x) for x in hrow[7] if clean_str(x)][:5]
                gcp_items = parse_gcp_provisions(hrow[8])
                if gcp_items:
                    meta["has_general_contract_provisions"] = True

        if "source_metadata" in tables:
            scols = {r[0] for r in con.execute("DESCRIBE source_metadata").fetchall()}
            sel = [
                "mrf_url" if "mrf_url" in scols else ("source_url" if "source_url" in scols else "''"),
                "source_page_url" if "source_page_url" in scols else ("hpt_source_page_url" if "hpt_source_page_url" in scols else "''"),
                "mrf_content_md5" if "mrf_content_md5" in scols else ("md5_hash" if "md5_hash" in scols else "''"),
                "file_format" if "file_format" in scols else "''",
                "schema_version" if "schema_version" in scols else "''",
                "CAST(mrf_last_updated_on AS VARCHAR)" if "mrf_last_updated_on" in scols else ("CAST(last_updated_on AS VARCHAR)" if "last_updated_on" in scols else "''"),
            ]
            srow = con.execute(f"SELECT {', '.join(sel)} FROM source_metadata LIMIT 1").fetchone()
            if srow:
                meta["mrf_url"] = clean_str(srow[0])
                meta["source_page_url"] = clean_str(srow[1])
                meta["md5"] = clean_str(srow[2])
                meta["file_format"] = clean_str(srow[3])
                meta["schema_version"] = clean_str(srow[4])
                if not meta["last_updated_on"] and srow[5]:
                    meta["last_updated_on"] = clean_str(srow[5])
                if not meta["version"] and meta["schema_version"]:
                    meta["version"] = meta["schema_version"]

        if "standard_charge_details" not in tables:
            return {"meta": meta, "stats": {}, "field_summary": {}, "clauses": [], "error": "no_standard_charge_details"}

        scd_cols = {r[0] for r in con.execute("DESCRIBE standard_charge_details").fetchall()}

        def col_or_null(name: str, typ: str = "VARCHAR") -> str:
            return name if name in scd_cols else f"CAST(NULL AS {typ})"

        algo_e = sql_clean_expr(col_or_null("standard_charge_algorithm"))
        gnotes_e = sql_clean_expr(col_or_null("additional_generic_notes"))
        pnotes_e = sql_clean_expr(col_or_null("additional_payer_notes"))
        raw_drg_col = col_or_null("ms_drg")
        clean_drg_int = f"try_cast(trim(trim({raw_drg_col}), '\"') AS INTEGER)"
        has_ms_drg = f"({raw_drg_col} IS NOT NULL AND {clean_drg_int} BETWEEN 1 AND 999)"
        ms_drg_e = f"lpad(CAST({clean_drg_int} AS VARCHAR), 3, '0')"
        cnt_col = col_or_null("count")
        med_col = col_or_null("median_amount", "DOUBLE")
        p10_col = col_or_null("percentile_10th", "DOUBLE")
        p90_col = col_or_null("percentile_90th", "DOUBLE")
        dol_col = col_or_null("standard_charge_dollar", "DOUBLE")
        pct_col = col_or_null("standard_charge_percentage", "DOUBLE")
        gross_col = col_or_null("gross_charge", "DOUBLE")
        cash_col = col_or_null("discounted_cash", "DOUBLE")
        payer_col = col_or_null("payer_name")
        plan_col = col_or_null("plan_name")
        pg_col = col_or_null("enriched_payer_group")
        pt_col = col_or_null("enriched_payer_type")
        set_col = f"coalesce({col_or_null('enriched_setting')}, {col_or_null('setting')}, '')"
        meth_col = f"coalesce({col_or_null('enriched_methodology')}, {col_or_null('methodology')}, '')"
        desc_col = col_or_null("description")
        cpt_col = col_or_null("cpt")
        hcpcs_col = col_or_null("hcpcs")
        chg_id_col = col_or_null("charge_id", "BIGINT")

        # 1) Single-pass hospital summary statistics
        stats_row = con.execute(f"""
            WITH base AS (
                SELECT
                    {chg_id_col} AS charge_id,
                    {dol_col} AS dol,
                    {pct_col} AS pct,
                    {med_col} AS med,
                    {p90_col} AS p90,
                    trim(coalesce(CAST({cnt_col} AS VARCHAR), '')) AS cnt_s,
                    {algo_e} AS algo,
                    {gnotes_e} AS gnotes,
                    {pnotes_e} AS pnotes
                FROM standard_charge_details
            )
            SELECT
                COUNT(*) AS total_rows,
                COUNT(DISTINCT charge_id) AS distinct_services,
                COUNT(*) FILTER (WHERE dol > 0) AS with_dollar,
                COUNT(*) FILTER (WHERE pct > 0) AS with_pct,
                COUNT(*) FILTER (WHERE cnt_s = '0') AS count_zero,
                COUNT(*) FILTER (WHERE cnt_s NOT IN ('', '0', 'null', 'NULL', 'N/A', 'None')) AS count_nonzero,
                COUNT(*) FILTER (WHERE med > 0) AS with_median,
                COUNT(*) FILTER (WHERE p90 > 0) AS with_p90,
                COUNT(*) FILTER (WHERE algo IS NOT NULL) AS with_algo,
                COUNT(*) FILTER (WHERE gnotes IS NOT NULL) AS with_gnotes,
                COUNT(*) FILTER (WHERE pnotes IS NOT NULL AND (gnotes IS NULL OR pnotes != gnotes)) AS with_pnotes_distinct,
                COUNT(*) FILTER (WHERE algo IS NOT NULL OR gnotes IS NOT NULL OR pnotes IS NOT NULL) AS with_any_freetext,
                COUNT(*) FILTER (WHERE dol > 0 AND (algo IS NOT NULL OR gnotes IS NOT NULL OR pnotes IS NOT NULL)) AS with_dollar_and_freetext
            FROM base
        """).fetchone()

        stats = {
            "total_payer_rate_entries": int(stats_row[0] or 0),
            "total_distinct_services": int(stats_row[1] or 0),
            "total_with_dollar": int(stats_row[2] or 0),
            "total_with_percentage": int(stats_row[3] or 0),
            "total_with_count_zero": int(stats_row[4] or 0),
            "total_with_count_nonzero": int(stats_row[5] or 0),
            "total_with_median": int(stats_row[6] or 0),
            "total_with_p90": int(stats_row[7] or 0),
            "total_with_algorithm": int(stats_row[8] or 0),
            "total_with_generic_notes": int(stats_row[9] or 0),
            "total_with_payer_notes_distinct": int(stats_row[10] or 0),
            "total_with_any_freetext": int(stats_row[11] or 0),
            "total_with_dollar_and_freetext": int(stats_row[12] or 0),
        }

        # 2) Extract distinct clauses + best clinical sample for each of the 3 text fields (zero-regex vectorized scoring!)
        clinical_score_sql = f"""
            (
                CASE WHEN {has_ms_drg} AND {ms_drg_e} IN ({MARQUEE_DRGS}) THEN 500
                     WHEN {has_ms_drg} THEN 260
                     WHEN {cpt_col} IS NOT NULL AND length({cpt_col}) > 0 THEN 100
                     WHEN {hcpcs_col} IS NOT NULL AND length({hcpcs_col}) > 0 THEN 80
                     ELSE 0 END
                + CASE WHEN {dol_col} BETWEEN 500 AND 2000000 THEN 180
                       WHEN {dol_col} > 0 THEN 60
                       ELSE 0 END
                + CASE WHEN {pt_col} = 'Commercial'
                            OR contains(lower(coalesce({payer_col}, '')), 'united')
                            OR contains(lower(coalesce({payer_col}, '')), 'aetna')
                            OR contains(lower(coalesce({payer_col}, '')), 'cigna')
                            OR contains(lower(coalesce({payer_col}, '')), 'blue')
                            OR contains(lower(coalesce({payer_col}, '')), 'bcbs')
                            OR contains(lower(coalesce({payer_col}, '')), 'anthem')
                            OR contains(lower(coalesce({payer_col}, '')), 'humana')
                       THEN 120 ELSE 0 END
                + CASE WHEN {med_col} > 0 THEN 80 ELSE 0 END
                + CASE WHEN {p90_col} > 0 THEN 40 ELSE 0 END
                + CASE WHEN {cnt_col} IS NOT NULL AND trim(CAST({cnt_col} AS VARCHAR)) NOT IN ('', '0', 'null', 'NULL') THEN 65 ELSE 0 END
                + CASE WHEN {gross_col} > 0 THEN 35 ELSE 0 END
                - CASE WHEN contains(lower(coalesce({desc_col}, '')), 'psych')
                            OR contains(lower(coalesce({desc_col}, '')), 'rehab')
                            OR contains(lower(coalesce({desc_col}, '')), 'behavioral')
                       THEN 220 ELSE 0 END
            )
        """

        corroborated_score_sql = f"""
            (
                {clinical_score_sql}
                + CASE WHEN {med_col} > 0 AND {p90_col} > 0 THEN 400
                       WHEN {med_col} > 0 THEN 280
                       WHEN trim(coalesce(CAST({cnt_col} AS VARCHAR), '')) NOT IN ('', '0', 'null', 'NULL') THEN 200
                       ELSE 0 END
            )
        """

        sample_struct_sql = f"""
            struct_pack(
                description := left(coalesce({desc_col}, ''), 180),
                ms_drg := CASE WHEN {has_ms_drg} THEN {ms_drg_e} ELSE '' END,
                cpt := coalesce({cpt_col}, ''),
                hcpcs := coalesce({hcpcs_col}, ''),
                setting := {set_col},
                payer_name := coalesce({payer_col}, ''),
                plan_name := coalesce({plan_col}, ''),
                payer_group := coalesce({pg_col}, ''),
                payer_type := coalesce({pt_col}, ''),
                methodology := {meth_col},
                negotiated_dollar := {dol_col},
                negotiated_percentage := {pct_col},
                gross_charge := {gross_col},
                discounted_cash := {cash_col},
                median_amount := {med_col},
                percentile_10th := {p10_col},
                percentile_90th := {p90_col},
                count := trim(coalesce(CAST({cnt_col} AS VARCHAR), ''))
            )
        """

        field_specs = [
            ("negotiated_algorithm", algo_e, f"({algo_e}) IS NOT NULL"),
            ("additional_generic_notes", gnotes_e, f"({gnotes_e}) IS NOT NULL"),
            (
                "additional_payer_notes",
                pnotes_e,
                f"({pnotes_e}) IS NOT NULL AND (({gnotes_e}) IS NULL OR ({pnotes_e}) != ({gnotes_e}))",
            ),
        ]

        field_summary = {}
        all_folded_templates = []

        for field_name, expr_sql, where_sql in field_specs:
            # Skip query if count from summary stats is 0!
            if field_name == "negotiated_algorithm" and stats["total_with_algorithm"] == 0:
                continue
            if field_name == "additional_generic_notes" and stats["total_with_generic_notes"] == 0:
                continue
            if field_name == "additional_payer_notes" and stats["total_with_payer_notes_distinct"] == 0:
                continue

            rows = con.execute(f"""
                SELECT
                    {expr_sql} AS txt,
                    COUNT(*) AS occ,
                    COUNT(*) FILTER (WHERE {dol_col} > 0) AS occ_dol,
                    COUNT(*) FILTER (WHERE trim(coalesce(CAST({cnt_col} AS VARCHAR), '')) NOT IN ('', '0', 'null', 'NULL')) AS occ_nz,
                    COUNT(*) FILTER (WHERE {med_col} > 0) AS occ_med,
                    COUNT(DISTINCT {payer_col}) AS distinct_payers,
                    arg_max({sample_struct_sql}, {clinical_score_sql}) AS best_sample,
                    arg_max({sample_struct_sql}, {corroborated_score_sql}) AS best_corrob,
                    MAX({clinical_score_sql}) AS max_clin_score
                FROM standard_charge_details
                WHERE {where_sql}
                GROUP BY 1
            """).fetchall()

            # Fold by template_key inside this hospital + field
            by_tmpl: dict[str, dict] = {}
            total_occ_f = 0
            exact_count = len(rows)

            for r in rows:
                txt = clean_str(r[0])
                if not txt:
                    continue
                occ = int(r[1])
                occ_dol = int(r[2])
                occ_nz = int(r[3])
                occ_med = int(r[4])
                dpayers = int(r[5])
                s1 = clean_sample_dict(r[6])
                s2 = clean_sample_dict(r[7])
                max_cs = int(r[8] or 0)

                total_occ_f += occ
                tkey = make_template_key(txt)
                has_kw = bool(PRICING_KW_RE.search(txt))

                grp = by_tmpl.get(tkey)
                if grp is None:
                    grp = {
                        "field": field_name,
                        "template_key": tkey,
                        "has_pricing_kw": has_kw,
                        "variant_count": 0,
                        "occurrences": 0,
                        "occ_with_dollar": 0,
                        "occ_nonzero_count": 0,
                        "occ_with_median": 0,
                        "max_distinct_payers": 0,
                        "exemplars": [],  # list of (rank_tuple, exemplar_dict)
                    }
                    by_tmpl[tkey] = grp

                grp["variant_count"] += 1
                grp["occurrences"] += occ
                grp["occ_with_dollar"] += occ_dol
                grp["occ_nonzero_count"] += occ_nz
                grp["occ_with_median"] += occ_med
                if dpayers > grp["max_distinct_payers"]:
                    grp["max_distinct_payers"] = dpayers

                # Rank exemplar: prioritize having dollar + marquee DRG + occurrences + concise readable clause
                samples = [s1] if s1 else []
                if s2 and s2 != s1:
                    samples.append(s2)
                ex_rank = (
                    1 if (s1 and s1.get("ms_drg") and s1.get("negotiated_dollar")) else 0,
                    max_cs,
                    1 if occ_dol > 0 else 0,
                    occ,
                )
                ex_obj = {
                    "text": txt[:2000],
                    "occurrences": occ,
                    "occ_with_dollar": occ_dol,
                    "occ_nonzero_count": occ_nz,
                    "samples": samples,
                }
                exs = grp["exemplars"]
                if len(exs) < MAX_EXEMPLARS_PER_TEMPLATE:
                    exs.append((ex_rank, ex_obj))
                    exs.sort(key=lambda x: x[0], reverse=True)
                elif ex_rank > exs[-1][0]:
                    exs[-1] = (ex_rank, ex_obj)
                    exs.sort(key=lambda x: x[0], reverse=True)

            field_summary[field_name] = {
                "non_empty_occurrences": total_occ_f,
                "unique_strings": exact_count,
                "unique_templates": len(by_tmpl),
            }
            for grp in by_tmpl.values():
                grp["exemplars"] = [e for _, e in grp["exemplars"]]
                all_folded_templates.append(grp)

        # 3) Add general_contract_provisions + attach marquee inpatient DRG anchors if GCP present
        top_inpatient_anchors = []
        if gcp_items:
            try:
                anchor_rows = con.execute(f"""
                    SELECT {sample_struct_sql} AS s
                    FROM standard_charge_details
                    WHERE {has_ms_drg} AND {ms_drg_e} IN ({MARQUEE_DRGS}) AND {dol_col} BETWEEN 1000 AND 1000000
                    ORDER BY {clinical_score_sql} DESC
                    LIMIT 6
                """).fetchall()
                top_inpatient_anchors = [clean_sample_dict(r[0]) for r in anchor_rows if clean_sample_dict(r[0])]
            except Exception:
                pass
            by_tmpl_g = {}
            for txt, samp in gcp_items:
                tkey = make_template_key(txt)
                grp = by_tmpl_g.get(tkey)
                if grp is None:
                    grp = {
                        "field": "general_contract_provisions",
                        "template_key": tkey,
                        "has_pricing_kw": True,
                        "variant_count": 0,
                        "occurrences": 0,
                        "occ_with_dollar": 0,
                        "occ_nonzero_count": 0,
                        "occ_with_median": 0,
                        "max_distinct_payers": 1,
                        "exemplars": [],
                    }
                    by_tmpl_g[tkey] = grp
                grp["variant_count"] += 1
                grp["occurrences"] += 1
                if len(grp["exemplars"]) < MAX_EXEMPLARS_PER_TEMPLATE:
                    s_list = [samp] if samp else []
                    if top_inpatient_anchors:
                        # Match payer if possible, else attach top marquee commercial DRG anchor
                        p_target = (samp or {}).get("payer_name", "").lower()
                        matched_a = [a for a in top_inpatient_anchors if p_target and p_target[:6] in (a.get("payer_name") or "").lower()]
                        s_list.append(matched_a[0] if matched_a else top_inpatient_anchors[0])
                    grp["exemplars"].append({
                        "text": txt[:2000],
                        "occurrences": 1,
                        "occ_with_dollar": 0,
                        "occ_nonzero_count": 0,
                        "samples": s_list,
                    })
            field_summary["general_contract_provisions"] = {
                "non_empty_occurrences": len(gcp_items),
                "unique_strings": len({t for t, _ in gcp_items}),
                "unique_templates": len(by_tmpl_g),
            }
            all_folded_templates.extend(by_tmpl_g.values())

        # 4) Modifier descriptions (compact summary)
        if "modifier_charge_details" in tables:
            try:
                mcols = {r[0] for r in con.execute("DESCRIBE modifier_charge_details").fetchall()}
                if "description" in mcols:
                    mdesc_e = sql_clean_expr("description")
                    mrows = con.execute(f"""
                        SELECT {mdesc_e} AS txt, COUNT(*) AS occ,
                               any_value(coalesce(modifier_code, '')) AS mcode,
                               any_value(coalesce(payer_name, '')) AS mpayer
                        FROM modifier_charge_details
                        WHERE ({mdesc_e}) IS NOT NULL
                        GROUP BY 1
                        ORDER BY 2 DESC
                        LIMIT 40
                    """).fetchall()
                    if mrows:
                        field_summary["modifier_description"] = {
                            "non_empty_occurrences": sum(int(r[1]) for r in mrows),
                            "unique_strings": len(mrows),
                            "unique_templates": len({make_template_key(clean_str(r[0])) for r in mrows}),
                        }
                        seen_mt = set()
                        for r in mrows:
                            txt = clean_str(r[0])
                            if not txt:
                                continue
                            tk = make_template_key(txt)
                            if tk in seen_mt:
                                continue
                            seen_mt.add(tk)
                            all_folded_templates.append({
                                "field": "modifier_description",
                                "template_key": tk,
                                "has_pricing_kw": bool(PRICING_KW_RE.search(txt)),
                                "variant_count": 1,
                                "occurrences": int(r[1]),
                                "occ_with_dollar": 0,
                                "occ_nonzero_count": 0,
                                "occ_with_median": 0,
                                "max_distinct_payers": 1,
                                "exemplars": [{
                                    "text": f"[Mod {clean_str(r[2])}] {txt}"[:2000] if clean_str(r[2]) else txt[:2000],
                                    "occurrences": int(r[1]),
                                    "occ_with_dollar": 0,
                                    "occ_nonzero_count": 0,
                                    "samples": [{"payer_name": clean_str(r[3]), "code": clean_str(r[2]), "code_type": "MODIFIER"}],
                                }],
                            })
            except Exception:
                pass

        # Prioritize keeping ALL general_contract_provisions + pricing-keyword templates + top occurrence templates
        all_folded_templates.sort(
            key=lambda g: (
                0 if g["field"] == "general_contract_provisions" else 1,
                0 if g["has_pricing_kw"] else 1,
                0 if g["field"] == "negotiated_algorithm" else 1,
                -g["occurrences"],
            )
        )
        stored_templates = all_folded_templates[:MAX_TEMPLATES_PER_HOSPITAL]

        return {
            "meta": meta,
            "stats": stats,
            "field_summary": field_summary,
            "templates": stored_templates,
            "error": "",
        }
    finally:
        con.close()


def download_and_extract_one(entry: dict, tmp_dir: str, duckdb_threads: int = 2) -> dict:
    t0 = time.time()
    oria_id = entry["oria_id"]
    url = entry["duckdb_url"]
    tmp_path = None
    error = ""
    extracted = None

    try:
        with httpx.Client(timeout=httpx.Timeout(120.0, connect=20.0), follow_redirects=True) as client:
            resp = None
            for attempt in range(3):
                try:
                    with client.stream("GET", url) as r:
                        if r.status_code == 404:
                            # Fallback: scrape actual dated duckdb link from Oria hospital page
                            phtml = client.get(entry["oria_page_url"], timeout=20).text
                            m = re.search(r'href="(/data/store/completed/[^"]+_parsed\.duckdb)"', phtml)
                            if not m:
                                raise RuntimeError("HTTP 404 and no duckdb link on Oria page")
                            url = "https://oria-data.trillianthealth.com" + m.group(1)
                            continue
                        if r.status_code in (429, 500, 502, 503, 504):
                            time.sleep(2 ** attempt)
                            continue
                        if r.status_code != 200:
                            raise RuntimeError(f"HTTP {r.status_code}")
                        with tempfile.NamedTemporaryFile(dir=tmp_dir, suffix=".duckdb", delete=False) as tf:
                            tmp_path = tf.name
                            for chunk in r.iter_bytes(chunk_size=262144):
                                tf.write(chunk)
                        resp = True
                        break
                except Exception as ex:
                    if tmp_path and os.path.exists(tmp_path):
                        try:
                            os.unlink(tmp_path)
                        except OSError:
                            pass
                        tmp_path = None
                    if attempt == 2:
                        raise ex
                    time.sleep(1.5 * (attempt + 1))

            if not resp or not tmp_path:
                raise RuntimeError("Download failed")

        extracted = query_duckdb_hospital(tmp_path, duckdb_threads=duckdb_threads)
    except Exception as ex:
        error = f"{type(ex).__name__}: {str(ex)[:200]}"
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    # Merge catalog metadata + MRF metadata cleanly (fix bogus Oria state codes if MRF has valid state)
    meta = extracted["meta"] if extracted else {}
    state = entry["state"]
    if state not in US_STATES and meta.get("mrf_state") in US_STATES:
        state = meta["mrf_state"]
    city = entry["city"]
    if (not city or city.lower() == "not provided") and meta.get("mrf_city"):
        city = meta["mrf_city"]

    out = {
        "oria_id": oria_id,
        "display_name": entry["display_name"],
        "hospital_name": meta.get("mrf_hospital_name") or entry["hospital_name"] or entry["display_name"],
        "state": state,
        "city": city,
        "health_system": entry["health_system"],
        "shared_facility_count": entry["shared_facility_count"],
        "cms_matched": entry["cms_matched"],
        "cms_facility_id": entry["cms_facility_id"],
        "cms_hospital_type": entry["cms_hospital_type"],
        "cms_ownership": entry["cms_ownership"],
        "cms_ownership_raw": entry["cms_ownership_raw"],
        "cms_birthing_friendly": entry["cms_birthing_friendly"],
        "cms_emergency_services": entry["cms_emergency_services"],
        "cms_overall_rating": entry["cms_overall_rating"],
        "file_size_bytes": entry["file_size_bytes"],
        "duckdb_size_bytes": entry["duckdb_size_bytes"],
        "suspicious_oria_truncation": entry["suspicious_oria_truncation"],
        "source": "trilliant_oria_duckdb",
        "elapsed_sec": round(time.time() - t0, 2),
        "error": error or (extracted.get("error", "") if extracted else "unknown_error"),
        "meta": meta,
        "stats": extracted["stats"] if extracted else {},
        "field_summary": extracted["field_summary"] if extracted else {},
        "templates": extracted["templates"] if extracted else [],
    }
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--catalog", default=str(RAW_DIR / "hospital_catalog.json"))
    ap.add_argument("--out", default=str(RAW_DIR / "extracted_national.jsonl"))
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--duckdb-threads", type=int, default=2)
    ap.add_argument("--tmp-dir", default="/dev/shm" if os.path.isdir("/dev/shm") else tempfile.gettempdir())
    ap.add_argument("--limit", type=int, default=0, help="0 = process ALL hospitals in catalog")
    ap.add_argument("--diverse-sample", action="store_true", help="Spread --limit evenly across catalog sizes/states")
    args = ap.parse_args()

    catalog = json.load(open(args.catalog))
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # Load already-completed IDs for instant resume
    done_ids = set()
    if out_path.exists():
        with open(out_path) as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                    if not obj.get("error"):
                        done_ids.add(obj["oria_id"])
                except Exception:
                    pass

    if args.limit and args.limit > 0:
        if args.diverse_sample:
            step = max(1, len(catalog) // args.limit)
            catalog = catalog[::step][:args.limit]
        else:
            catalog = catalog[:args.limit]

    todo = [x for x in catalog if x["oria_id"] not in done_ids]
    print(
        f"National DuckDB extraction: total={len(catalog):,} already_done={len(done_ids):,} "
        f"todo={len(todo):,} workers={args.workers} tmp_dir={args.tmp_dir}",
        flush=True,
    )
    if not todo:
        print("Nothing to do — all target hospitals already extracted.")
        return

    t0 = time.time()
    lock = threading.Lock()
    ok_cnt = 0
    err_cnt = 0
    bytes_dl = 0
    rows_total = 0

    with open(out_path, "a", encoding="utf-8") as fout:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {
                pool.submit(download_and_extract_one, entry, args.tmp_dir, args.duckdb_threads): entry
                for entry in todo
            }
            for i, fut in enumerate(as_completed(futs), 1):
                res = fut.result()
                with lock:
                    fout.write(json.dumps(res, ensure_ascii=False) + "\n")
                    fout.flush()
                    if res["error"]:
                        err_cnt += 1
                    else:
                        ok_cnt += 1
                        bytes_dl += res["duckdb_size_bytes"]
                        rows_total += res["stats"].get("total_payer_rate_entries", 0)
                if i % 25 == 0 or i == len(todo) or i <= 5:
                    dt = max(time.time() - t0, 0.1)
                    mb_s = (bytes_dl / (1024 * 1024)) / dt
                    rate = i / dt
                    eta_m = (len(todo) - i) / max(rate, 0.01) / 60.0
                    print(
                        f"[{i:4d}/{len(todo)}] ok={ok_cnt} err={err_cnt} "
                        f"dl={bytes_dl/1024**3:5.2f}GB ({mb_s:5.1f} MB/s) "
                        f"rows={rows_total:,} eta={eta_m:4.1f}m | last={res['oria_id'][:32]} "
                        f"st={res['state']} tmpl={len(res['templates'])} err={res['error'][:40]}",
                        flush=True,
                    )

    print(
        f"\nDONE in {(time.time()-t0)/60:.1f}m: ok={ok_cnt} err={err_cnt} "
        f"total_dl={bytes_dl/1024**3:.2f}GB total_rows={rows_total:,} -> {out_path}",
        flush=True,
    )


if __name__ == "__main__":
    main()
