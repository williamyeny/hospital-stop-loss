#!/usr/bin/env python3
"""
Stage 1: Build the national US hospital catalog by combining:
  1. Trilliant Health Oria Hospital MRF Data Directory (7,916 facilities -> ~5,417 unique MRFs)
  2. Official CMS Hospital General Information dataset (xubh-q36u, ~5,435 Medicare hospitals)

Deduplicates multi-campus shared MRFs, enriches each hospital with CMS Hospital Type,
Hospital Ownership, Birthing-Friendly designation, Emergency Services, Star Rating,
and normalized Health System labels, and saves data/raw/hospital_catalog.json.
"""

import csv
import io
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data" / "raw"
RAW_DIR.mkdir(parents=True, exist_ok=True)

ORIA_INDEX_URL = "https://oria-data.trillianthealth.com/search-index.json"
CMS_META_URL = "https://data.cms.gov/provider-data/api/1/metastore/schemas/dataset/items/xubh-q36u"
CMS_FALLBACK_CSV = (
    "https://data.cms.gov/provider-data/sites/default/files/resources/"
    "d3bf87c5505155f549d603688414f3c6_1793059553/Hospital_General_Information_2.csv"
)

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA",
    "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD",
    "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
    "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC",
    "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC",
}

STOPWORDS = {
    "hospital", "medical", "center", "health", "healthcare", "system",
    "regional", "community", "memorial", "general", "inc", "llc", "corp",
    "the", "of", "at", "in", "and", "for", "campus", "main", "clinic",
    "district", "authority", "county", "city", "saint", "st", "mount", "mt",
}

SYSTEM_PATTERNS = [
    ("HCA Healthcare", ["hcahealthcare.com", "hca ", "medical city", "tristar", "methodist healthcare system", "parallon"]),
    ("CommonSpirit Health", ["commonspirit.org", "dignityhealth", "catholichealth", "chi health", "chi st", "chi memorial", "virginia mason"]),
    ("Ascension", ["ascension.org", "ascension ", "seton ", "via christi"]),
    ("AdventHealth", ["adventhealth.com", "adventhealth"]),
    ("Tenet Healthcare", ["tenethealth.com", "tenet ", "abrazo", "carondelet", "desert regional", "piedmont medical"]),
    ("Providence", ["providence.org", "providence ", "swedish medical", "kadlec", "covenant health"]),
    ("Trinity Health", ["trinity-health.org", "trinity health", "mercyone", "mount carmel", "saint alphonsus", "holy cross"]),
    ("Community Health Systems (CHS)", ["chs.net", "quorum", "lutheran health", "northwest health"]),
    ("Universal Health Services (UHS)", ["uhsinc.com", "uhs ", "valley health system", "southwest healthcare"]),
    ("Lifepoint Health", ["lifepointhealth.net", "lifepoint", "scionhealth"]),
    ("Kaiser Permanente", ["kp.org", "kaiser"]),
    ("Banner Health", ["bannerhealth.com", "banner "]),
    ("Intermountain Health", ["imail.org", "intermountain", "sclhealth"]),
    ("Baylor Scott & White", ["bswhealth.org", "baylor scott", "baylor medical", "baylor university"]),
    ("Advocate Health / Atrium", ["atriumhealth.org", "advocatehealth.org", "aurora.org", "wakehealth.edu", "navicent"]),
    ("Prime Healthcare", ["primehealthcare.com", "prime healthcare"]),
    ("Mercy", ["mercy.net", "mercy hospital"]),
    ("Bon Secours Mercy Health", ["bsmhealth.org", "bonsecours", "bon secours"]),
    ("Cleveland Clinic", ["ccf.org", "cleveland clinic"]),
    ("Northwell Health", ["northwell.edu", "northwell"]),
    ("UPMC", ["upmc.edu", "upmc "]),
    ("Ochsner Health", ["ochsner.org", "ochsner"]),
    ("Sanford Health", ["sanfordhealth.org", "sanford "]),
    ("Corewell Health", ["corewellhealth.org", "beaumont.org", "spectrumhealth.org"]),
    ("Mass General Brigham", ["mgb.org", "partners.org", "massachusetts general", "brigham and women"]),
    ("NYU Langone Health", ["nyulangone.org", "nyu langone"]),
    ("Mount Sinai Health System", ["mountsinai.org", "mount sinai"]),
    ("Stanford Health Care", ["stanfordhealthcare.org", "stanford health"]),
    ("University of California Health", ["ucsf.edu", "ucla.edu", "ucsd.edu", "ucdavis.edu", "uci.edu"]),
    ("Penn Medicine", ["pennmedicine.upenn.edu", "uphs.upenn.edu", "penn medicine"]),
    ("Duke Health", ["duke.edu", "duke university", "duke regional", "duke raleigh"]),
    ("Vanderbilt Health", ["vumc.org", "vanderbilt"]),
    ("Wellstar Health System", ["wellstar.org", "wellstar"]),
    ("Memorial Hermann", ["memorialhermann.org", "memorial hermann"]),
    ("Novant Health", ["novanthealth.org", "novant "]),
    ("OhioHealth", ["ohiohealth.com", "ohiohealth"]),
    ("Christus Health", ["christushealth.org", "christus "]),
    ("Avera Health", ["avera.org", "avera "]),
    ("Geisinger", ["geisinger.edu", "geisinger"]),
    ("Henry Ford Health", ["hfhs.org", "henry ford"]),
    ("Sentara Health", ["sentara.com", "sentara"]),
    ("Adventist Health", ["ah.org", "adventist health"]),
    ("Essentia Health", ["essentiahealth.org", "essentia"]),
    ("OSF HealthCare", ["osfhealthcare.org", "osf "]),
    ("Ballad Health", ["balladhealth.org", "ballad "]),
    ("Piedmont Healthcare", ["piedmont.org", "piedmont "]),
    ("Baptist Health", ["baptisthealth", "baptist-health", "bmhcc.org"]),
    ("Methodist Health", ["methodisthealth", "bestcare.org", "mhd.com"]),
    ("Steward / Quorum / Regional", ["steward.org"]),
    ("Encompass Health", ["encompasshealth.com", "encompass health"]),
    ("Acadia / Behavioral Chains", ["acadiahealthcare.com"]),
]


def norm_text(s: str) -> str:
    s = (s or "").lower()
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def name_tokens(s: str) -> set[str]:
    toks = set(norm_text(s).split())
    core = toks - STOPWORDS
    return core if core else toks


def extract_zip5(addr: str) -> str:
    m = re.search(r"\b(\d{5})(?:-\d{4})?\b", addr or "")
    return m.group(1) if m else ""


def extract_state_from_addr(addr: str) -> str:
    m = re.search(r",?\s+([A-Z]{2})\s+\d{5}\b", addr or "")
    if m and m.group(1) in US_STATES:
        return m.group(1)
    return ""


def simplify_ownership(raw: str) -> str:
    r = (raw or "").lower()
    if "proprietary" in r or "physician" in r:
        return "For-Profit"
    if "non-profit" in r or "nonprofit" in r or "voluntary" in r:
        return "Nonprofit"
    if "government" in r or "veterans" in r or "department of defense" in r or "tribal" in r:
        return "Government"
    return "Unknown"


def infer_system(location_name: str, hospital_name: str, email: str) -> str:
    blob = f"{location_name or ''} {hospital_name or ''} {email or ''}".lower()
    for label, pats in SYSTEM_PATTERNS:
        if any(p in blob for p in pats):
            return label
    return "Independent / Regional"


def is_specialty_non_acute_name(name: str) -> bool:
    n = (name or "").lower()
    return any(
        w in n
        for w in [
            "behavioral", "psychiatric", "psych ", "mental health", "rehabilitation",
            "rehab hospital", "encompass health", "freestanding er", "emergency room",
            "emergency department", "urgent care", "surgery center", "surgical center",
            "ambulatory", "outpatient", "long term acute", "ltac", "select specialty",
            "kindred hospital", "post acute", "pam health", "cornerstone specialty",
            "shriners", "wellness center", "addiction", "recovery center", "clinic",
        ]
    )


def facility_preference_score(x: dict) -> tuple:
    """Rank entries sharing the same MRF file so we pick the main acute hospital campus."""
    loc = (x.get("locationName") or "").strip()
    hosp = (x.get("hospitalName") or "").strip()
    low = loc.lower()
    bad_er = any(w in low for w in ["emergency", " er ", " er", "freestanding", "urgent", "clinic", "outpatient", "rehab", "behavioral", "psych", "lab", "imaging", "pharmacy"])
    good_main = any(w in low for w in ["medical center", "hospital", "memorial", "regional", "general", "university"])
    has_city = (x.get("city") or "") not in ("", "Not provided")
    has_addr = (x.get("address") or "") not in ("", "Not provided")
    valid_st = (x.get("state") or "") in US_STATES
    same_as_hosp = norm_text(loc) == norm_text(hosp)
    return (
        0 if bad_er else 1,
        1 if valid_st else 0,
        1 if good_main else 0,
        1 if same_as_hosp else 0,
        1 if has_addr else 0,
        1 if has_city else 0,
        -len(loc),
    )


def load_oria_index() -> list[dict]:
    cache = RAW_DIR / "oria_search_index.json"
    if cache.exists():
        return json.load(open(cache))
    data = httpx.get(ORIA_INDEX_URL, timeout=60).json()
    with open(cache, "w") as f:
        json.dump(data, f)
    return data


def load_cms_hospitals() -> list[dict]:
    cache = RAW_DIR / "cms_hospital_general_info.csv"
    if not cache.exists():
        csv_url = CMS_FALLBACK_CSV
        try:
            meta = httpx.get(CMS_META_URL, timeout=20).json()
            dists = meta.get("distribution") or []
            if dists and dists[0].get("downloadURL"):
                csv_url = dists[0]["downloadURL"]
        except Exception:
            pass
        resp = httpx.get(csv_url, timeout=60)
        resp.raise_for_status()
        cache.write_text(resp.text, encoding="utf-8")
    with open(cache, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def match_cms(entry: dict, cms_by_state_zip: dict, cms_by_state: dict) -> tuple[dict | None, str]:
    st = entry.get("state") or ""
    if st not in US_STATES:
        st = extract_state_from_addr(entry.get("address") or "")
    if st not in US_STATES:
        return None, ""

    zip5 = extract_zip5(entry.get("address") or "")
    loc = (entry.get("locationName") or "").strip()
    hosp = (entry.get("hospitalName") or "").strip()
    city = norm_text(entry.get("city") or "")
    if city == "not provided":
        city = ""

    cand_names = [n for n in [loc, hosp] if n]
    cand_norms = [norm_text(n) for n in cand_names]
    cand_toks = [name_tokens(n) for n in cand_names]

    def score_cms(c: dict) -> float:
        cn = c["_norm_name"]
        ct = c["_tokens"]
        best = 0.0
        for nm, toks in zip(cand_norms, cand_toks):
            if nm == cn:
                best = max(best, 100.0)
            elif nm and cn and (nm in cn or cn in nm) and min(len(nm), len(cn)) >= 8:
                best = max(best, 85.0)
            else:
                inter = len(toks & ct)
                if inter > 0:
                    jacc = inter / len(toks | ct)
                    cov = inter / max(min(len(toks), len(ct)), 1)
                    sc = 50.0 * jacc + 30.0 * cov
                    if inter == 1 and len(toks) >= 2 and len(ct) >= 2:
                        sc *= 0.6
                    best = max(best, sc)
        if city and city == c["_norm_city"]:
            best += 12.0
        return best

    # 1) Try same state + ZIP first (very high precision)
    if zip5 and (st, zip5) in cms_by_state_zip:
        cands = cms_by_state_zip[(st, zip5)]
        scored = sorted(((score_cms(c), c) for c in cands), key=lambda x: -x[0])
        if scored and scored[0][0] >= 35.0:
            return scored[0][1], "state_zip_name"
        if len(cands) == 1 and not is_specialty_non_acute_name(loc):
            return cands[0], "state_zip_unique"

    # 2) Try same state name + city match
    cands = cms_by_state.get(st, [])
    best_sc, best_c = 0.0, None
    for c in cands:
        sc = score_cms(c)
        if sc > best_sc:
            best_sc, best_c = sc, c
    if best_c and best_sc >= 62.0:
        return best_c, "state_name"
    return None, ""


def main():
    oria = load_oria_index()
    cms_rows = load_cms_hospitals()
    print(f"Loaded Oria entries: {len(oria):,} | CMS Medicare hospitals: {len(cms_rows):,}")

    # Index CMS rows
    cms_by_state_zip = defaultdict(list)
    cms_by_state = defaultdict(list)
    for r in cms_rows:
        st = (r.get("State") or "").strip().upper()
        z = (r.get("ZIP Code") or "").strip()[:5]
        r["_norm_name"] = norm_text(r.get("Facility Name") or "")
        r["_tokens"] = name_tokens(r.get("Facility Name") or "")
        r["_norm_city"] = norm_text(r.get("City/Town") or "")
        if st:
            cms_by_state[st].append(r)
            if z:
                cms_by_state_zip[(st, z)].append(r)

    # Deduplicate Oria by (fileSizeBytes, duckdbSize) -> unique underlying MRF files
    groups = defaultdict(list)
    for x in oria:
        if x.get("status") != "completed" or not x.get("duckdbSize"):
            continue
        k = (x.get("fileSizeBytes"), x.get("duckdbSize"))
        groups[k].append(x)

    catalog = []
    match_counts = Counter()
    for idx_i, (k, members) in enumerate(groups.items()):
        members.sort(key=facility_preference_score, reverse=True)
        primary = members[0]

        # Match CMS across members if primary doesn't match
        cms_match, match_method = match_cms(primary, cms_by_state_zip, cms_by_state)
        if cms_match is None and len(members) > 1:
            for alt in members[1:5]:
                cms_match, match_method = match_cms(alt, cms_by_state_zip, cms_by_state)
                if cms_match:
                    break
        match_counts[match_method or "unmatched"] += 1

        st = (primary.get("state") or "").strip().upper()
        if st not in US_STATES:
            st = extract_state_from_addr(primary.get("address") or "")
        if st not in US_STATES and cms_match:
            st = (cms_match.get("State") or "").strip().upper()

        city = (primary.get("city") or "").strip()
        if city.lower() in ("", "not provided") and cms_match:
            city = (cms_match.get("City/Town") or "").strip().title()

        loc_name = (primary.get("locationName") or "").strip()
        hosp_name = (primary.get("hospitalName") or "").strip()
        display_name = loc_name or hosp_name
        if cms_match and len(display_name) < 4:
            display_name = (cms_match.get("Facility Name") or "").strip().title()

        cms_type = cms_match.get("Hospital Type", "") if cms_match else ""
        if not cms_type and is_specialty_non_acute_name(f"{loc_name} {hosp_name}"):
            cms_type = "Inferred Specialty/Behavioral/Rehab"

        suspicious_trunc = (primary.get("fileSizeBytes", 0) > 50_000_000 and primary.get("duckdbSize", 0) < 4_000_000)

        rec = {
            "oria_id": primary["id"],
            "display_name": display_name,
            "location_name": loc_name,
            "hospital_name": hosp_name,
            "state": st,
            "city": city,
            "address": (primary.get("address") or "").strip(),
            "contact_email": (primary.get("contactEmail") or "").strip(),
            "health_system": infer_system(loc_name, hosp_name, primary.get("contactEmail") or ""),
            "file_format": primary.get("fileFormat") or "",
            "file_size_bytes": primary.get("fileSizeBytes") or 0,
            "duckdb_size_bytes": primary.get("duckdbSize") or 0,
            "duckdb_url": f"https://oria-data.trillianthealth.com/data/store/completed/{primary['id']}/20260718/{primary['id']}_parsed.duckdb",
            "oria_page_url": f"https://oria-data.trillianthealth.com/hospital/{primary['id']}",
            "shared_facility_count": len(members),
            "shared_location_names": [m.get("locationName", "").strip() for m in members[:10]],
            "suspicious_oria_truncation": suspicious_trunc,
            "cms_matched": cms_match is not None,
            "cms_match_method": match_method,
            "cms_facility_id": cms_match.get("Facility ID", "") if cms_match else "",
            "cms_facility_name": cms_match.get("Facility Name", "") if cms_match else "",
            "cms_hospital_type": cms_type,
            "cms_ownership_raw": cms_match.get("Hospital Ownership", "") if cms_match else "",
            "cms_ownership": simplify_ownership(cms_match.get("Hospital Ownership", "")) if cms_match else "Unknown",
            "cms_emergency_services": cms_match.get("Emergency Services", "") if cms_match else "",
            "cms_birthing_friendly": cms_match.get("Meets criteria for birthing friendly designation", "") if cms_match else "",
            "cms_overall_rating": cms_match.get("Hospital overall rating", "") if cms_match else "",
        }
        catalog.append(rec)

    catalog.sort(key=lambda r: (r["duckdb_size_bytes"], r["state"], r["oria_id"]))

    out_path = RAW_DIR / "hospital_catalog.json"
    with open(out_path, "w") as f:
        json.dump(catalog, f)

    valid_states = {r["state"] for r in catalog if r["state"] in US_STATES}
    print(f"\nBuilt national catalog: {len(catalog):,} unique hospital MRFs covering {sum(r['shared_facility_count'] for r in catalog):,} facilities")
    print(f"Valid US states + DC covered: {len(valid_states)}/51")
    print(f"Total DuckDB volume: {sum(r['duckdb_size_bytes'] for r in catalog) / 1024**3:.2f} GB")
    print("CMS match breakdown:", dict(match_counts))
    print("CMS Hospital Types:", Counter(r["cms_hospital_type"] or "Unmatched/Other" for r in catalog).most_common(10))
    print("CMS Ownership:", Counter(r["cms_ownership"] for r in catalog).most_common(6))
    print("Top Health Systems:", Counter(r["health_system"] for r in catalog).most_common(15))
    print(f"Saved {out_path}")


if __name__ == "__main__":
    main()
