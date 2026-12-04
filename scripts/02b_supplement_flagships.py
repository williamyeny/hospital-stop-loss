#!/usr/bin/env python3
"""
Stage 2b: Live direct cms-hpt.txt + streaming MRF supplement for iconic US academic
flagship hospitals that are either absent or truncated in Trilliant Oria's directory
(Vanderbilt University Medical Center, Mayo Clinic, Northwestern Memorial, Houston
Methodist, OSU Wexner, UW Medical Center, Penn Medicine HUP).

Emits the exact same JSONL record schema as scripts/02_extract_national.py so
downstream compilation and verification treat them seamlessly (tagged source="direct_live_mrf").
"""

import csv
import gzip
import io
import json
import re
import sys
import tempfile
import time
import zipfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urljoin

import ijson
from curl_cffi import requests as cffi_requests

csv.field_size_limit(min(sys.maxsize, 10_000_000))

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data" / "raw"

STREAM_CAP_BYTES = 160 * 1024 * 1024  # 160 MB cap for multi-GB JSON/CSV streams

TARGETS = [
    {
        "oria_id": "live_vanderbilt_university_medical_center_tn",
        "replaces_oria_id": "vanderbilt_university_medical_center-6360a",
        "display_name": "Vanderbilt University Medical Center",
        "domain": "vumc.org",
        "state": "TN",
        "city": "Nashville",
        "health_system": "Vanderbilt Health",
        "cms_hospital_type": "Acute Care Hospitals",
        "cms_ownership": "Nonprofit",
        "cms_birthing_friendly": "Y",
        "cms_emergency_services": "Yes",
        "prefer_loc": "vanderbilt university",
    },
    {
        "oria_id": "live_mayo_clinic_rochester_mn",
        "display_name": "Mayo Clinic Hospital Rochester",
        "domain": "mayoclinic.org",
        "state": "MN",
        "city": "Rochester",
        "health_system": "Mayo Clinic",
        "cms_hospital_type": "Acute Care Hospitals",
        "cms_ownership": "Nonprofit",
        "cms_birthing_friendly": "Y",
        "cms_emergency_services": "Yes",
        "prefer_loc": "rochester",
    },
    {
        "oria_id": "live_northwestern_memorial_hospital_il",
        "display_name": "Northwestern Memorial Hospital",
        "domain": "nm.org",
        "state": "IL",
        "city": "Chicago",
        "health_system": "Northwestern Medicine",
        "cms_hospital_type": "Acute Care Hospitals",
        "cms_ownership": "Nonprofit",
        "cms_birthing_friendly": "Y",
        "cms_emergency_services": "Yes",
        "prefer_loc": "northwestern memorial",
    },
    {
        "oria_id": "live_houston_methodist_hospital_tx",
        "display_name": "Houston Methodist Hospital",
        "domain": "houstonmethodist.org",
        "state": "TX",
        "city": "Houston",
        "health_system": "Houston Methodist",
        "cms_hospital_type": "Acute Care Hospitals",
        "cms_ownership": "Nonprofit",
        "cms_birthing_friendly": "Y",
        "cms_emergency_services": "Yes",
        "prefer_loc": "houston methodist hospital",
    },
    {
        "oria_id": "live_osu_wexner_medical_center_oh",
        "display_name": "Ohio State University Wexner Medical Center",
        "domain": "wexnermedical.osu.edu",
        "state": "OH",
        "city": "Columbus",
        "health_system": "Ohio State University Health System",
        "cms_hospital_type": "Acute Care Hospitals",
        "cms_ownership": "Government",
        "cms_birthing_friendly": "Y",
        "cms_emergency_services": "Yes",
        "prefer_loc": "university hospital",
    },
    {
        "oria_id": "live_uw_medical_center_wa",
        "display_name": "UW Medical Center",
        "domain": "uwmedicine.org",
        "state": "WA",
        "city": "Seattle",
        "health_system": "UW Medicine",
        "cms_hospital_type": "Acute Care Hospitals",
        "cms_ownership": "Government",
        "cms_birthing_friendly": "Y",
        "cms_emergency_services": "Yes",
        "prefer_loc": "uw medical center",
    },
    {
        "oria_id": "live_penn_medicine_hup_pa",
        "display_name": "Hospital of the University of Pennsylvania",
        "domain": "pennmedicine.org",
        "state": "PA",
        "city": "Philadelphia",
        "health_system": "Penn Medicine",
        "cms_hospital_type": "Acute Care Hospitals",
        "cms_ownership": "Nonprofit",
        "cms_birthing_friendly": "Y",
        "cms_emergency_services": "Yes",
        "prefer_loc": "university of pennsylvania",
    },
]

MARQUEE_DRGS = {
    "768", "783", "784", "785", "786", "787", "788", "805", "806", "807",
    "789", "790", "791", "792", "793", "794", "795",
    "216", "219", "231", "232", "233", "234", "235", "236", "246", "247", "248", "249", "250", "251", "280", "281", "282",
    "469", "470", "870", "871", "872",
    "329", "330", "331", "338", "339", "340", "341", "342", "343", "417", "418", "419",
    "061", "062", "063", "064", "065", "066", "193", "194", "195", "207", "208",
    "453", "454", "455", "459", "460", "003", "004",
}

PRICING_KW_RE = re.compile(
    r"(stop[\s\-]?loss|outlier|per[\s\-]?diem|additional\s+day|remaining\s+day|exceed|"
    r"threshold|carve[\s\-]?out|implant|high[\s\-]?cost|percent\s+of|%\s*of|\$[\d,]+|"
    r"lesser\s+of|case\s+rate|tier|day\(?s?\)?\s*\d|trim|cost[\s\-]?to[\s\-]?charge|ccr|"
    r"medicare|formula|billed\s+charge|gross\s+charge|multiple\s+proc)",
    re.IGNORECASE,
)


def clean_str(v) -> str:
    if v is None:
        return ""
    s = re.sub(r"\s+", " ", str(v)).strip()
    if s.lower() in ("", "null", "none", "n/a", "na", "-", "--"):
        return ""
    return s


def make_template_key(text: str) -> str:
    t = re.sub(r"\$[\d,]+(?:\.\d+)?", "<USD>", text)
    t = re.sub(r"\b\d+(?:,\d{3})*(?:\.\d+)?%", "<PCT>", t)
    t = re.sub(r"\b\d+(?:,\d{3})*\.\d+\b", "<DEC>", t)
    t = re.sub(r"\b\d{1,3}(?:,\d{3})+\b", "<INT>", t)
    t = re.sub(r"\b\d{2,}\b", "<INT>", t)
    return t[:600]


def to_float(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace("$", "").replace(",", "").replace("%", "")
    try:
        return float(s) if s else None
    except ValueError:
        return None


def parse_cms_hpt(text: str, base_url: str) -> list[dict]:
    text = text.lstrip("\ufeff")
    entries, current = [], {}
    pat = re.compile(r"(location-name|source-page-url|mrf-url|contact-name|contact-email)\s*:\s*", re.I)
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", "*")):
            continue
        matches = list(pat.finditer(line))
        if not matches:
            continue
        for i, m in enumerate(matches):
            k = m.group(1).lower()
            v = line[m.end():(matches[i + 1].start() if i + 1 < len(matches) else len(line))].strip()
            if k == "location-name" and "location-name" in current:
                if current.get("mrf-url"):
                    entries.append(current)
                current = {}
            current[k] = v
    if current.get("mrf-url"):
        entries.append(current)
    for e in entries:
        u = e["mrf-url"].strip()
        if u.startswith("//"):
            u = "https:" + u
        elif u.startswith("/"):
            u = urljoin(base_url, u)
        elif not re.match(r"^https?://", u, re.I):
            u = "https://" + u if "." in u.split("/")[0] else urljoin(base_url, u)
        e["mrf-url"] = u.replace(" ", "%20")
    return entries


class CappedStream(io.RawIOBase):
    def __init__(self, initial: bytes, iterator, max_bytes: int):
        self._buf = bytearray(initial)
        self._iter = iterator
        self._max = max_bytes
        self.bytes_read = 0
        self.hit_cap = False
        self._eof = False

    def readable(self):
        return True

    def read(self, size=-1):
        if size is None or size < 0:
            size = 65536
        if self.bytes_read >= self._max:
            self.hit_cap = True
            return b""
        while len(self._buf) < size and not self._eof:
            try:
                c = next(self._iter)
                if c:
                    self._buf.extend(c)
            except StopIteration:
                self._eof = True
                break
        take = min(size, len(self._buf), self._max - self.bytes_read)
        if take <= 0:
            if len(self._buf) > 0:
                self.hit_cap = True
            return b""
        out = bytes(self._buf[:take])
        del self._buf[:take]
        self.bytes_read += len(out)
        return out

    def readinto(self, b):
        data = self.read(len(b))
        b[:len(data)] = data
        return len(data)


def sample_score(s: dict) -> int:
    sc = 0
    drg = (s.get("ms_drg") or "").zfill(3) if s.get("ms_drg") else ""
    if drg in MARQUEE_DRGS:
        sc += 500
    elif drg:
        sc += 260
    elif s.get("cpt") or s.get("hcpcs"):
        sc += 100
    dol = s.get("negotiated_dollar")
    if dol and 500 <= dol <= 2_000_000:
        sc += 180
    elif dol and dol > 0:
        sc += 60
    pn = (s.get("payer_name") or "").lower()
    if any(w in pn for w in ("united", "uhc", "aetna", "cigna", "blue", "bcbs", "anthem", "humana", "oxford", "medica")):
        sc += 120
    if s.get("median_amount") and s["median_amount"] > 0:
        sc += 80
    if s.get("percentile_90th") and s["percentile_90th"] > 0:
        sc += 40
    if s.get("count") and s["count"] not in ("", "0", "null"):
        sc += 65
    if s.get("gross_charge") and s["gross_charge"] > 0:
        sc += 35
    return sc


class LiveCollector:
    def __init__(self):
        self.meta = {"version": "", "last_updated_on": "", "has_general_contract_provisions": False}
        self.stats = defaultdict(int)
        self.field_exact = defaultdict(set)
        self.field_occ = defaultdict(int)
        # (field, template_key) -> group
        self.templates = {}

    def add(self, field: str, raw: str, sample: dict | None, has_dol: bool, nz_cnt: bool, has_med: bool):
        txt = clean_str(raw)
        if not txt:
            return
        self.field_occ[field] += 1
        self.field_exact[field].add(hash(txt[:2000]))
        tkey = make_template_key(txt)
        k = (field, tkey)
        grp = self.templates.get(k)
        if grp is None:
            grp = {
                "field": field,
                "template_key": tkey,
                "has_pricing_kw": bool(PRICING_KW_RE.search(txt)),
                "variant_count": 0,
                "occurrences": 0,
                "occ_with_dollar": 0,
                "occ_nonzero_count": 0,
                "occ_with_median": 0,
                "max_distinct_payers": 1,
                "_ex": {},
            }
            self.templates[k] = grp
        grp["occurrences"] += 1
        if has_dol:
            grp["occ_with_dollar"] += 1
        if nz_cnt:
            grp["occ_nonzero_count"] += 1
        if has_med:
            grp["occ_with_median"] += 1
        ex_key = txt[:2000]
        ex = grp["_ex"].get(ex_key)
        if ex is None:
            if len(grp["_ex"]) >= 5:
                return
            grp["variant_count"] += 1
            ex = {"text": ex_key, "occurrences": 0, "occ_with_dollar": 0, "occ_nonzero_count": 0, "samples": [], "_best_sc": -999}
            grp["_ex"][ex_key] = ex
        ex["occurrences"] += 1
        if has_dol:
            ex["occ_with_dollar"] += 1
        if nz_cnt:
            ex["occ_nonzero_count"] += 1
        if sample:
            sc = sample_score(sample)
            if sc > ex["_best_sc"]:
                ex["_best_sc"] = sc
                ex["samples"] = [sample]

    def finalize(self):
        field_summary = {}
        out_templates = []
        by_f_tmpls = defaultdict(int)
        for (field, _), grp in self.templates.items():
            by_f_tmpls[field] += 1
            exs = sorted(grp["_ex"].values(), key=lambda e: (-e["_best_sc"], -e["occurrences"]))[:2]
            for e in exs:
                e.pop("_best_sc", None)
            grp_clean = {k: v for k, v in grp.items() if k != "_ex"}
            grp_clean["exemplars"] = exs
            out_templates.append(grp_clean)
        for f in set(self.field_occ.keys()) | set(by_f_tmpls.keys()):
            field_summary[f] = {
                "non_empty_occurrences": self.field_occ[f],
                "unique_strings": len(self.field_exact[f]),
                "unique_templates": by_f_tmpls[f],
            }
        out_templates.sort(key=lambda g: (0 if g["field"] == "general_contract_provisions" else 1, 0 if g["has_pricing_kw"] else 1, -g["occurrences"]))
        return field_summary, out_templates[:350]


def parse_json_live(stream, col: LiveCollector):
    in_sci = False
    cur_item = cur_code = cur_sc = cur_pi = None

    def flush(it):
        desc = clean_str(it.get("description"))[:180]
        drg = cpt = hcpcs = ""
        for c, t in it.get("codes", []):
            tu = (t or "").upper()
            if "DRG" in tu and not drg:
                digits = re.sub(r"[^0-9]", "", str(c))
                if 1 <= len(digits) <= 3:
                    drg = digits.zfill(3)
            elif tu == "CPT" and not cpt:
                cpt = str(c)
            elif tu == "HCPCS" and not hcpcs:
                hcpcs = str(c)
        for sc in it.get("standard_charges", []):
            gnotes = clean_str(sc.get("additional_generic_notes"))
            gross = to_float(sc.get("gross_charge"))
            cash = to_float(sc.get("discounted_cash"))
            setting = clean_str(sc.get("setting"))
            base = {"description": desc, "ms_drg": drg, "cpt": cpt, "hcpcs": hcpcs, "setting": setting, "gross_charge": gross, "discounted_cash": cash}
            for pi in sc.get("payers_information", []):
                col.stats["total_payer_rate_entries"] += 1
                dol = to_float(pi.get("standard_charge_dollar"))
                pct = to_float(pi.get("standard_charge_percentage"))
                algo = clean_str(pi.get("standard_charge_algorithm") or pi.get("negotiated_algorithm"))
                pnotes = clean_str(pi.get("additional_payer_notes"))
                med = to_float(pi.get("median_amount") or pi.get("estimated_amount"))
                p10 = to_float(pi.get("10th_percentile"))
                p90 = to_float(pi.get("90th_percentile"))
                cnt = clean_str(pi.get("count"))
                has_dol = dol is not None and dol > 0
                nz_cnt = bool(cnt and cnt != "0")
                has_med = med is not None and med > 0
                if has_dol: col.stats["total_with_dollar"] += 1
                if pct: col.stats["total_with_percentage"] += 1
                if cnt == "0": col.stats["total_with_count_zero"] += 1
                elif nz_cnt: col.stats["total_with_count_nonzero"] += 1
                if has_med: col.stats["total_with_median"] += 1
                if p90 and p90 > 0: col.stats["total_with_p90"] += 1
                if algo: col.stats["total_with_algorithm"] += 1
                if gnotes: col.stats["total_with_generic_notes"] += 1
                if pnotes and pnotes != gnotes: col.stats["total_with_payer_notes_distinct"] += 1
                if algo or gnotes or pnotes:
                    col.stats["total_with_any_freetext"] += 1
                    if has_dol: col.stats["total_with_dollar_and_freetext"] += 1
                    s = {
                        **base,
                        "payer_name": clean_str(pi.get("payer_name")),
                        "plan_name": clean_str(pi.get("plan_name")),
                        "payer_group": "",
                        "payer_type": "Commercial",
                        "methodology": clean_str(pi.get("methodology")),
                        "negotiated_dollar": dol,
                        "negotiated_percentage": pct,
                        "median_amount": med,
                        "percentile_10th": p10,
                        "percentile_90th": p90,
                        "count": cnt,
                    }
                    if algo: col.add("negotiated_algorithm", algo, s, has_dol, nz_cnt, has_med)
                    if gnotes: col.add("additional_generic_notes", gnotes, s, has_dol, nz_cnt, has_med)
                    if pnotes and pnotes != gnotes: col.add("additional_payer_notes", pnotes, s, has_dol, nz_cnt, has_med)

    try:
        for prefix, event, value in ijson.parse(stream, use_float=True):
            if prefix == "hospital_name" and event == "string":
                col.meta["mrf_hospital_name"] = value
            elif prefix == "last_updated_on" and event == "string":
                col.meta["last_updated_on"] = value
            elif prefix == "version" and event == "string":
                col.meta["version"] = value
            elif prefix == "standard_charge_information.item":
                if event == "start_map":
                    cur_item = {"description": "", "codes": [], "standard_charges": []}
                    in_sci = True
                elif event == "end_map" and cur_item is not None:
                    flush(cur_item)
                    cur_item = None
                    in_sci = False
            elif in_sci and cur_item is not None:
                if prefix == "standard_charge_information.item.description" and event == "string":
                    cur_item["description"] = value
                elif prefix in ("standard_charge_information.item.code_information.item", "standard_charge_information.item.billing_code_information.item"):
                    if event == "start_map":
                        cur_code = {"code": "", "type": ""}
                    elif event == "end_map" and cur_code is not None:
                        cur_item["codes"].append((cur_code["code"], cur_code["type"]))
                        cur_code = None
                elif cur_code is not None and event in ("string", "number"):
                    k = prefix.split(".")[-1]
                    if k in ("code", "type"):
                        cur_code[k] = str(value)
                elif prefix == "standard_charge_information.item.standard_charges.item":
                    if event == "start_map":
                        cur_sc = {"payers_information": []}
                    elif event == "end_map" and cur_sc is not None:
                        cur_item["standard_charges"].append(cur_sc)
                        cur_sc = None
                elif cur_sc is not None:
                    if prefix == "standard_charge_information.item.standard_charges.item.payers_information.item":
                        if event == "start_map":
                            cur_pi = {}
                        elif event == "end_map" and cur_pi is not None:
                            cur_sc["payers_information"].append(cur_pi)
                            cur_pi = None
                    elif cur_pi is not None and prefix.startswith("standard_charge_information.item.standard_charges.item.payers_information.item.") and event in ("string", "number", "boolean"):
                        cur_pi[prefix.split(".")[-1]] = value
                    elif prefix.startswith("standard_charge_information.item.standard_charges.item.") and event in ("string", "number", "boolean"):
                        k = prefix.split(".")[-1]
                        if k in ("gross_charge", "discounted_cash", "setting", "additional_generic_notes"):
                            cur_sc[k] = value
    except ijson.common.IncompleteJSONError:
        pass


def parse_csv_live(stream, col: LiveCollector):
    text_stream = io.TextIOWrapper(stream, encoding="utf-8-sig", errors="replace", newline="")
    reader = csv.reader(text_stream)
    try:
        r1 = next(reader)
    except StopIteration:
        return
    r1n = [c.strip().lower() for c in r1]
    if any(k in r1n for k in ("hospital_name", "last_updated_on", "version")):
        r2 = next(reader, [])
        headers = [c.strip().lower() for c in next(reader, [])]
        for i, k in enumerate(r1n):
            v = r2[i].strip() if i < len(r2) else ""
            if k == "hospital_name" and v: col.meta["mrf_hospital_name"] = v
            elif k == "last_updated_on" and v: col.meta["last_updated_on"] = v
            elif k == "version" and v: col.meta["version"] = v
    else:
        headers = r1n

    if "payer_name" not in headers:
        return  # Keep script concise; live flagships below are tall CSV or JSON

    def idx(names):
        for n in names:
            if n in headers:
                return headers.index(n)
        return None

    desc_i = idx(["description"])
    set_i = idx(["setting"])
    gross_i = idx(["standard_charge|gross", "gross_charge"])
    cash_i = idx(["standard_charge|discounted_cash", "discounted_cash"])
    payer_i = idx(["payer_name"])
    plan_i = idx(["plan_name"])
    dol_i = idx(["standard_charge|negotiated_dollar", "negotiated_dollar"])
    pct_i = idx(["standard_charge|negotiated_percentage", "negotiated_percentage"])
    algo_i = idx(["standard_charge|negotiated_algorithm", "standard_charge|algorithm", "negotiated_algorithm"])
    meth_i = idx(["standard_charge|methodology", "methodology"])
    pnotes_i = idx(["additional_payer_notes"])
    gnotes_i = idx(["additional_generic_notes"])
    med_i = idx(["median_amount", "estimated_amount"])
    p10_i = idx(["10th_percentile"])
    p90_i = idx(["90th_percentile"])
    cnt_i = idx(["count"])
    code_pairs = [(i, headers.index(f"code|{m.group(1)}|type") if f"code|{m.group(1)}|type" in headers else None)
                  for i, h in enumerate(headers) if (m := re.match(r"^code\|(\d+)$", h))]

    def g(row, i):
        return row[i].strip() if (i is not None and i < len(row)) else ""

    for row in reader:
        if not row:
            continue
        col.stats["total_payer_rate_entries"] += 1
        dol = to_float(g(row, dol_i))
        pct = to_float(g(row, pct_i))
        algo = clean_str(g(row, algo_i))
        pnotes = clean_str(g(row, pnotes_i))
        gnotes = clean_str(g(row, gnotes_i))
        med = to_float(g(row, med_i))
        p90 = to_float(g(row, p90_i))
        cnt = clean_str(g(row, cnt_i))
        has_dol = dol is not None and dol > 0
        nz_cnt = bool(cnt and cnt != "0")
        has_med = med is not None and med > 0
        if has_dol: col.stats["total_with_dollar"] += 1
        if pct: col.stats["total_with_percentage"] += 1
        if cnt == "0": col.stats["total_with_count_zero"] += 1
        elif nz_cnt: col.stats["total_with_count_nonzero"] += 1
        if has_med: col.stats["total_with_median"] += 1
        if p90 and p90 > 0: col.stats["total_with_p90"] += 1
        if algo: col.stats["total_with_algorithm"] += 1
        if gnotes: col.stats["total_with_generic_notes"] += 1
        if pnotes and pnotes != gnotes: col.stats["total_with_payer_notes_distinct"] += 1
        if algo or gnotes or pnotes:
            col.stats["total_with_any_freetext"] += 1
            if has_dol: col.stats["total_with_dollar_and_freetext"] += 1
            drg = cpt = hcpcs = ""
            for ci, ti in code_pairs:
                cv, tv = g(row, ci), g(row, ti).upper()
                if "DRG" in tv and not drg:
                    d = re.sub(r"[^0-9]", "", cv)
                    if 1 <= len(d) <= 3: drg = d.zfill(3)
                elif tv == "CPT" and not cpt: cpt = cv
                elif tv == "HCPCS" and not hcpcs: hcpcs = cv
            s = {
                "description": g(row, desc_i)[:180],
                "ms_drg": drg, "cpt": cpt, "hcpcs": hcpcs,
                "setting": g(row, set_i),
                "payer_name": g(row, payer_i), "plan_name": g(row, plan_i),
                "payer_group": "", "payer_type": "Commercial",
                "methodology": g(row, meth_i),
                "negotiated_dollar": dol, "negotiated_percentage": pct,
                "gross_charge": to_float(g(row, gross_i)), "discounted_cash": to_float(g(row, cash_i)),
                "median_amount": med, "percentile_10th": to_float(g(row, p10_i)), "percentile_90th": p90, "count": cnt,
            }
            if algo: col.add("negotiated_algorithm", algo, s, has_dol, nz_cnt, has_med)
            if gnotes: col.add("additional_generic_notes", gnotes, s, has_dol, nz_cnt, has_med)
            if pnotes and pnotes != gnotes: col.add("additional_payer_notes", pnotes, s, has_dol, nz_cnt, has_med)


def fetch_one(t: dict) -> dict:
    t0 = time.time()
    col = LiveCollector()
    mrf_url = ""
    source_page = ""
    err = ""
    try:
        entries = []
        for url in [f"https://{t['domain']}/cms-hpt.txt", f"https://www.{t['domain']}/cms-hpt.txt"]:
            r = cffi_requests.get(url, impersonate="chrome", allow_redirects=True, timeout=20)
            if r.status_code == 200 and "<html" not in r.text[:1000].lower():
                entries = parse_cms_hpt(r.text, str(r.url))
                if entries:
                    break
        if not entries:
            raise RuntimeError("No cms-hpt.txt entries")
        chosen = next((e for e in entries if t["prefer_loc"] in (e.get("location-name", "").lower())), entries[0])
        mrf_url = chosen["mrf-url"]
        source_page = chosen.get("source-page-url", "")

        resp = cffi_requests.get(mrf_url, impersonate="chrome", allow_redirects=True, stream=True, timeout=60)
        if resp.status_code != 200:
            resp.close()
            raise RuntimeError(f"MRF HTTP {resp.status_code}")
        it = resp.iter_content(chunk_size=65536)
        head = b""
        while len(head) < 4096:
            try:
                c = next(it)
                if c: head += c
            except StopIteration:
                break
        hs = head.lstrip(b"\xef\xbb\xbf \t\r\n")
        if hs[:5].lower() in (b"<!doc", b"<html"):
            resp.close()
            raise RuntimeError("HTML_instead_of_MRF")
        if head.startswith(b"\x1f\x8b"):
            cs = CappedStream(head, it, STREAM_CAP_BYTES)
            with gzip.GzipFile(fileobj=cs, mode="rb") as gz:
                peek = gz.read(2048)
                comb = io.BufferedReader(CappedStream(peek, iter(lambda: gz.read(65536), b""), STREAM_CAP_BYTES))
                if peek.lstrip(b"\xef\xbb\xbf \t\r\n").startswith((b"{", b"[")):
                    parse_json_live(comb, col)
                else:
                    parse_csv_live(comb, col)
        elif head.startswith(b"PK\x03\x04"):
            with tempfile.NamedTemporaryFile(suffix=".zip") as tf:
                tf.write(head)
                dl = len(head)
                for c in it:
                    if c:
                        tf.write(c)
                        dl += len(c)
                        if dl > STREAM_CAP_BYTES:
                            raise RuntimeError("ZIP > cap")
                tf.flush()
                with zipfile.ZipFile(tf.name) as zf:
                    m = sorted([x for x in zf.infolist() if not x.is_dir()], key=lambda x: -x.file_size)[0]
                    with zf.open(m) as zs:
                        peek = zs.read(2048)
                        comb = io.BufferedReader(CappedStream(peek, iter(lambda: zs.read(65536), b""), STREAM_CAP_BYTES))
                        if peek.lstrip(b"\xef\xbb\xbf \t\r\n").startswith((b"{", b"[")):
                            parse_json_live(comb, col)
                        else:
                            parse_csv_live(comb, col)
        else:
            cs = CappedStream(head, it, STREAM_CAP_BYTES)
            if hs.startswith((b"{", b"[")):
                parse_json_live(cs, col)
            else:
                parse_csv_live(cs, col)
        resp.close()
    except Exception as ex:
        err = f"{type(ex).__name__}: {str(ex)[:160]}"

    fsum, tmpls = col.finalize()
    col.meta["mrf_url"] = mrf_url
    col.meta["source_page_url"] = source_page
    return {
        "oria_id": t["oria_id"],
        "replaces_oria_id": t.get("replaces_oria_id", ""),
        "display_name": t["display_name"],
        "hospital_name": col.meta.get("mrf_hospital_name") or t["display_name"],
        "state": t["state"],
        "city": t["city"],
        "health_system": t["health_system"],
        "shared_facility_count": 1,
        "cms_matched": True,
        "cms_facility_id": "",
        "cms_hospital_type": t["cms_hospital_type"],
        "cms_ownership": t["cms_ownership"],
        "cms_ownership_raw": t["cms_ownership"],
        "cms_birthing_friendly": t["cms_birthing_friendly"],
        "cms_emergency_services": t["cms_emergency_services"],
        "cms_overall_rating": "",
        "file_size_bytes": 0,
        "duckdb_size_bytes": 0,
        "suspicious_oria_truncation": False,
        "source": "direct_live_mrf",
        "elapsed_sec": round(time.time() - t0, 1),
        "error": err,
        "meta": col.meta,
        "stats": dict(col.stats),
        "field_summary": fsum,
        "templates": tmpls,
    }


def main():
    out_path = RAW_DIR / "extracted_flagships.jsonl"
    results = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {pool.submit(fetch_one, t): t for t in TARGETS}
        for fut in as_completed(futs):
            r = fut.result()
            results.append(r)
            print(
                f"[Flagship] {r['display_name']:42s} st={r['state']} rows={r['stats'].get('total_payer_rate_entries',0):8d} "
                f"tmpl={len(r['templates']):3d} {r['elapsed_sec']:5.1f}s err={r['error'][:45]}",
                flush=True,
            )
    with open(out_path, "w") as f:
        for r in results:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"Saved {len(results)} flagship supplements -> {out_path}")


if __name__ == "__main__":
    main()
