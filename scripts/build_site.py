#!/usr/bin/env python3
"""
Build the self-contained interactive site at site/index.html
from data/verified_price_shocks.json and data/national_summary.json.

Works offline via file:// and deploys directly to any static host.
"""

import html as html_lib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
SITE_DIR = ROOT / "site"
SITE_DIR.mkdir(parents=True, exist_ok=True)


STATE_NAMES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa",
    "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri",
    "MT": "Montana", "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey",
    "NM": "New Mexico", "NV": "Nevada", "NY": "New York", "NC": "North Carolina", "ND": "North Dakota",
    "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island",
    "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
    "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin",
    "WY": "Wyoming", "DC": "District of Columbia",
}

DRG_PLAIN = {
    "002": "Heart transplant or heart assist device",
    "003": "ECMO life support or major ventilator care",
    "004": "Prolonged ventilator care (tracheostomy)",
    "014": "Stem cell transplant (tandem)",
    "061": "Stroke with clot-busting therapy (major complications)",
    "062": "Stroke with clot-busting therapy (with complications)",
    "063": "Stroke with clot-busting therapy",
    "064": "Brain hemorrhage or major stroke (major complications)",
    "065": "Brain hemorrhage or major stroke (with complications)",
    "066": "Brain hemorrhage or major stroke",
    "193": "Pneumonia with major complications",
    "194": "Pneumonia with complications",
    "195": "Pneumonia",
    "207": "Respiratory failure on ventilator (4+ days)",
    "208": "Respiratory failure on ventilator (under 4 days)",
    "216": "Heart valve surgery with catheterization",
    "219": "Heart valve or major heart surgery",
    "231": "Coronary artery bypass with angioplasty (major complications)",
    "232": "Coronary artery bypass with angioplasty",
    "234": "Coronary artery bypass with catheterization",
    "235": "Coronary artery bypass surgery (major complications)",
    "236": "Coronary artery bypass surgery",
    "245": "Implanted heart defibrillator procedure",
    "247": "Heart artery stent procedure",
    "250": "Catheter heart procedure (major complications)",
    "251": "Catheter heart procedure",
    "260": "Heart pacemaker revision (major complications)",
    "262": "Heart pacemaker revision",
    "280": "Heart attack with major complications",
    "281": "Heart attack with complications",
    "282": "Heart attack",
    "329": "Major bowel surgery (major complications)",
    "330": "Major bowel surgery (with complications)",
    "331": "Major bowel surgery",
    "417": "Gallbladder removal (major complications)",
    "455": "Combined spinal fusion",
    "460": "Spinal fusion",
    "469": "Hip or knee joint replacement (major complications)",
    "470": "Hip or knee joint replacement",
    "472": "Neck (cervical) spinal fusion",
    "637": "Diabetes with major complications",
    "651": "Live-donor kidney transplant",
    "768": "Vaginal delivery with surgical procedure",
    "783": "C-section with major complications",
    "784": "C-section with complications",
    "785": "C-section",
    "786": "C-section with major complications",
    "787": "C-section with complications",
    "788": "C-section",
    "789": "Newborn emergency transfer",
    "791": "Premature newborn with major complications",
    "792": "Premature newborn intensive care",
    "793": "Full-term newborn with major complications",
    "794": "Newborn with medical complications",
    "805": "Vaginal delivery with major complications",
    "806": "Vaginal delivery with complications",
    "807": "Vaginal delivery",
    "870": "Severe sepsis on ventilator (4+ days)",
    "871": "Severe infection (sepsis) with major complications",
    "872": "Severe infection (sepsis)",
    "988": "Operating room surgery (with complications)",
}

ACRONYMS = {
    "HCA", "UPMC", "UT", "UAB", "UC", "VA", "LLC", "NKC", "WTH", "CHI",
    "AHMC", "MUSC", "UMC", "NYU", "UNC", "USC", "LSU", "OHSU", "UNM",
    "USD", "ICU", "II", "III", "IV",
}
LOWER_WORDS = {"of", "and", "the", "for", "at", "in", "on", "to", "a", "an", "de", "du", "la"}

CITY_FIXES = {
    "MCALLEN": "McAllen",
    "BOSTON": "Boston",
    "CLINTON": "Clinton",
    "EASLEY": "Easley",
    "GREENVILLE": "Greenville",
    "MARYVILLE": "Maryville",
    "SENECA": "Seneca",
    "SIMPSONVILLE": "Simpsonville",
    "Faribualt": "Faribault",
    "Albermarle": "Albemarle",
}


def smart_title(text: str) -> str:
    tokens = re.split(r"(\s+|-|/)", text.strip())
    out = []
    word_idx = 0
    for tok in tokens:
        if not tok or re.match(r"^(\s+|-|/)$", tok):
            out.append(tok)
            continue
        clean_alpha = re.sub(r"[^A-Za-z]", "", tok)
        upper = clean_alpha.upper()
        if upper in ACRONYMS:
            out.append(tok.upper())
        elif upper == "INC":
            out.append("Inc.")
        elif upper == "ST":
            out.append("St.")
        elif re.match(r"^MC[A-Z]{2,}$", tok):
            out.append("Mc" + tok[2:].capitalize())
        elif upper == "TRISTAR":
            out.append("TriStar")
        elif upper == "HEALTHCARE":
            out.append("Healthcare")
        elif word_idx > 0 and clean_alpha.lower() in LOWER_WORDS:
            out.append(tok.lower())
        else:
            out.append(tok[0].upper() + tok[1:].lower() if len(tok) > 1 else tok.upper())
        word_idx += 1
    result = "".join(out)
    result = re.sub(r"\s+-\s+", " – ", result)
    return result


def clean_hospital_name(name: str) -> str:
    s = html_lib.unescape(name or "").strip()
    s = re.sub(r"^\d{2}-\d{7}[_\s]+", "", s)
    if s.startswith("BMH "):
        s = "Baptist Memorial Hospital – " + s[4:]
    s = re.sub(r",?\s+LLC$", "", s)
    s = re.sub(r",?\s+INC\.?$", "", s, flags=re.I)
    if s.isupper() or (sum(1 for c in s if c.isupper()) > 0.72 * max(1, sum(1 for c in s if c.isalpha())) and len(s) > 12):
        s = smart_title(s)
    s = s.replace("Hospital Service District No 1 of the Parish of St. Mary", "Ochsner St. Mary")
    s = s.replace("Public Hospital District No. 1 of King County", "Valley Medical Center (Renton)")
    s = re.sub(r"\s{2,}", " ", s).strip(" ,")
    return s


def clean_city(city: str) -> str:
    c = html_lib.unescape(city or "").strip()
    if not c or c.lower() == "not provided":
        return ""
    if c in CITY_FIXES:
        return CITY_FIXES[c]
    if c.isupper():
        return smart_title(c)
    return c


def clean_payer_display(payer_name: str) -> str:
    p = html_lib.unescape(payer_name or "").strip()
    p = re.sub(r"\s*\[\d+\]\s*", "", p)
    p = re.sub(r"\s*[-–]\s*(ALL OTHER PLANS|ALL PLANS|COMM).*$", "", p, flags=re.I)
    p = re.sub(r"\s+(CONTRACTED|GENERIC|ALL PAYER|IP/OP ONLY|ALL)$", "", p, flags=re.I)
    p = re.sub(r"\s+COMM$", "", p, flags=re.I)
    p = p.strip(" -–/")
    low = p.lower()

    if low in ("uhc", "uhc apa", "united", "united healthcare", "united health care", "united healthcare (uhc)", "united healthcare adult", "united healthcare options") or low.startswith("united healthcare"):
        return "UnitedHealthcare"
    if low.startswith("aetna") or "coventry/aetna" in low:
        return "Aetna"
    if low.startswith("cigna"):
        return "Cigna"
    if low in ("bcbs", "bcbsil", "bcbs commercial", "blue cross", "blue cross blue shield", "blue cross out of state", "blue cross exchange", "blue cross blue shield pathway x", "al bcbs", "ar bcbs", "ga bcbs", "va bcbs", "bcbs of tx", "bcbs of kc"):
        if "tx" in low:
            return "Blue Cross Blue Shield of Texas"
        if "kc" in low:
            return "Blue Cross Blue Shield of Kansas City"
        if "bcbsil" in low:
            return "Blue Cross Blue Shield of Illinois"
        return "Blue Cross Blue Shield"
    if "blue cross" in low and "florida" in low:
        return "Florida Blue (BCBS)"
    if "blue cross" in low and "north carolina" in low:
        return "Blue Cross NC"
    if "anthem" in low and "carefirst" in low:
        return "Anthem / CareFirst"
    if low.startswith("anthem") or low == "bcbs - anthem":
        return "Anthem Blue Cross Blue Shield"
    if "bluechoice" in low:
        return "BlueChoice HealthPlan"
    if "blue shield mcare" in low:
        return "Blue Shield of California"
    if low.startswith("humana"):
        return "Humana"
    if low.startswith("kaiser"):
        return "Kaiser Permanente"
    if low.startswith("molina"):
        return "Molina Healthcare"
    if low.startswith("ambetter"):
        return "Ambetter"
    if low.startswith("health net"):
        return "Health Net"
    if low.startswith("healthfirst"):
        return "Healthfirst"
    if low.startswith("emblem"):
        return "EmblemHealth"
    if low.startswith("mvp"):
        return "MVP Health Care"
    if low.startswith("multiplan") or low.startswith("phcs"):
        return "MultiPlan / PHCS"
    if low.startswith("oscar"):
        return "Oscar Health"
    if low.startswith("highmark"):
        return "Highmark Blue Cross Blue Shield"
    if low.startswith("premera"):
        return "Premera Blue Cross"
    if low.startswith("regence"):
        return "Regence BlueShield"
    if low.startswith("wellmark"):
        return "Wellmark Blue Cross Blue Shield"
    if low.startswith("wellcare"):
        return "Wellcare"
    if low.startswith("medica"):
        return "Medica"
    if low.startswith("priority health"):
        return "Priority Health"
    if low.startswith("selecthealth") or low.startswith("select health"):
        return "SelectHealth"
    if low.startswith("geisinger"):
        return "Geisinger Health Plan"
    if low.startswith("upmc"):
        return "UPMC Health Plan"
    if low.startswith("tufts"):
        return "Tufts Health Plan"
    if low.startswith("harvard pilgrim"):
        return "Harvard Pilgrim"
    if low.startswith("tricare"):
        return "TRICARE"
    if low.startswith("champva"):
        return "CHAMPVA"
    if p.isupper() and len(p) > 5:
        return smart_title(p)
    return p


def clean_payer_group(raw_group: str, payer_display: str) -> str:
    g = (raw_group or "").strip()
    if g in ("UnitedHealthcare", "BCBS", "Aetna", "Cigna", "Humana", "Molina", "Kaiser"):
        return "Blue Cross Blue Shield" if g == "BCBS" else g
    low = payer_display.lower()
    if "united" in low:
        return "UnitedHealthcare"
    if "blue cross" in low or "blue shield" in low or "anthem" in low or "highmark" in low or "premera" in low or "regence" in low or "wellmark" in low or "florida blue" in low:
        return "Blue Cross Blue Shield"
    if "aetna" in low:
        return "Aetna"
    if "cigna" in low:
        return "Cigna"
    if "humana" in low:
        return "Humana"
    return "Other insurers"


def clean_procedure_name(code: str, raw_desc: str) -> str:
    c = str(code or "").strip()
    if c in DRG_PLAIN:
        return DRG_PLAIN[c]
    d = html_lib.unescape(raw_desc or "").strip()
    if "NEONATE BIRTHWT" in d.upper():
        return "Extremely low birthweight newborn care"
    if d.lower() == "bariatric surgery":
        return "Bariatric surgery"
    if d.isupper():
        return d.capitalize()
    return d


def procedure_group(code: str, proc_name: str) -> str:
    c = str(code or "").strip()
    low = proc_name.lower()
    if c in {"768", "783", "784", "785", "786", "787", "788", "805", "806", "807"}:
        return "Childbirth & C-section"
    if c in {"870", "871", "872", "003", "004", "207", "208"}:
        return "Sepsis & ICU ventilation"
    if c in {"002", "216", "219", "231", "232", "234", "235", "236", "245", "247", "250", "251", "260", "262", "280", "281", "282"}:
        return "Heart surgery & heart attack"
    if c in {"455", "460", "469", "470", "472"}:
        return "Joint & spine surgery"
    if c in {"329", "330", "331", "417"} or "bariatric" in low:
        return "Bowel & abdominal surgery"
    if c in {"193", "194", "195"}:
        return "Pneumonia"
    if c in {"789", "791", "792", "793", "794"} or "newborn" in low:
        return "Newborn intensive care"
    if c in {"061", "062", "063", "064", "065", "066"}:
        return "Stroke & brain hemorrhage"
    return "Transplants & other"


def fmt_pct_clean(p: float) -> str:
    if abs(p - round(p)) < 0.05:
        return f"{int(round(p))}%"
    return f"{p:.1f}%"


def format_rule_short(s: dict) -> str:
    cfg = s.get("slider_config") or {}
    cat = s["category"]
    if cat == "stop_loss_first_dollar":
        pct = fmt_pct_clean(float(cfg.get("pct", 0)))
        thr = int(round(cfg.get("threshold", 0)))
        return f"{pct} of full bill over ${thr:,}"
    if cat == "stop_loss_excess_only":
        pct = fmt_pct_clean(float(cfg.get("pct", 0)))
        thr = int(round(cfg.get("threshold", 0)))
        return f"+{pct} of charges over ${thr:,}"
    if cat == "stop_loss_to_per_diem":
        rate = int(round(cfg.get("per_diem_rate", 0)))
        thr = int(round(cfg.get("threshold", 0)))
        return f"${rate:,}/day if charges reach ${thr:,}"
    if cat == "case_rate_plus_per_diem":
        rate = int(round(cfg.get("per_diem_rate", 0)))
        days = int(cfg.get("included_days", 1))
        return f"+${rate:,}/day after Day {days}"
    if cat == "tiered_per_diem":
        tiers = cfg.get("tiers") or []
        if len(tiers) >= 2:
            r1 = int(round(tiers[0]["rate_dollars"]))
            r2 = int(round(tiers[1]["rate_dollars"]))
            sd = int(tiers[1]["start_day"])
            return f"${r1:,}/day, then ${r2:,}/day (Day {sd}+)"
    if cat == "implant_or_drug_carveout":
        pct = fmt_pct_clean(float(cfg.get("pct", 0)))
        thr = float(cfg.get("threshold", 0))
        if thr > 0:
            return f"+{pct} of implant charges over ${int(round(thr)):,}"
        return f"+{pct} of surgical implant charges"
    return s.get("scenario_title", "")


def rule_type_label(cat: str) -> str:
    return {
        "stop_loss_first_dollar": "First-dollar override",
        "stop_loss_excess_only": "Excess-only add-on",
        "stop_loss_to_per_diem": "Switch to daily rate",
        "case_rate_plus_per_diem": "Extra-day charge",
        "tiered_per_diem": "Escalating daily rate",
        "implant_or_drug_carveout": "Implant add-on",
    }.get(cat, "Contract override")


def filter_clinical_realism(shocks: list[dict]) -> list[dict]:
    """
    Filter out entries that fail clinical or actuarial scrutiny:
    - Front-loaded daily schedules where later days cost less than Day 1
    - Non-inpatient emergency activation CPT codes
    - Location-mismatched records, post-acute swing-bed stays, and ambiguous per-diem base ratio
    - Implausible high-threshold synthetic-charge stop-loss combos on routine deliveries,
      uncomplicated pneumonia, gallbladder removal, or minor stays without claims corroboration
    """
    childbirth_codes = {"768", "783", "784", "785", "786", "787", "788", "805", "806", "807"}
    pneumonia_codes = {"193", "194", "195"}
    routine_surg_codes = {"417", "418", "419", "620", "637", "872"}
    cath_no_stent_codes = {"250", "251"}

    kept = []
    for s in shocks:
        cat = s["category"]
        code = str(s.get("billing_code") or "").strip()
        cfg = s.get("slider_config") or {}
        thr = float(cfg.get("threshold") or 0)
        corrob = s.get("corroboration_status") in ("corroborated_p90", "corroborated_median")

        if cat == "tiered_per_diem":
            tiers = cfg.get("tiers") or []
            if len(tiers) < 2 or tiers[-1]["rate_dollars"] <= tiers[0]["rate_dollars"]:
                continue
        if s.get("code_type") == "CPT":
            continue
        if s["id"] in (237, 238, 246, 370):
            continue

        if cat in ("stop_loss_first_dollar", "stop_loss_excess_only", "stop_loss_to_per_diem") and not corrob:
            if code in childbirth_codes and thr > 100_000:
                continue
            if code in pneumonia_codes and thr > 125_000:
                continue
            if code in routine_surg_codes and thr > 110_000:
                continue
            if code in cath_no_stent_codes and thr > 200_000:
                continue
            if code == "064" and thr > 500_000:
                continue
            if code == "216" and thr > 800_000:
                continue
            if code == "330" and thr > 300_000:
                continue
            if code == "469" and thr > 250_000:
                continue
            if code == "871" and thr > 200_000:
                continue
            if code == "794" and thr > 100_000:
                continue

        kept.append(s)
    return kept


def build_clean_record(s: dict) -> dict:
    code = str(s.get("billing_code") or "").strip()
    raw_desc = html_lib.unescape(s.get("procedure_description") or "")
    cat = s["category"]
    cfg = dict(s.get("slider_config") or {})

    if cfg.get("mode") == "los_per_diem" and code in {"768", "783", "784", "785", "786", "787", "788", "805", "806", "807"}:
        if cfg.get("included_days", 1) <= 5:
            cfg["max_los"] = min(int(cfg.get("max_los", 15)), 12)
    if cfg.get("mode") == "los_per_diem" and s["id"] == 154:
        cfg["max_los"] = 12

    payer_display = clean_payer_display(s.get("payer_name") or "")
    proc_plain = clean_procedure_name(code, raw_desc)
    state = (s.get("state") or "").strip()

    is_stop_loss = cat in ("stop_loss_first_dollar", "stop_loss_excess_only", "stop_loss_to_per_diem")
    thr = float(cfg.get("threshold") or 0) if is_stop_loss else None

    return {
        "id": s["id"],
        "hospital": clean_hospital_name(s.get("hospital_name") or ""),
        "city": clean_city(s.get("city") or ""),
        "state": state,
        "state_name": STATE_NAMES.get(state, state),
        "system": (s.get("health_system") or "").strip(),
        "ownership": (s.get("cms_ownership") or "Unknown").strip() or "Unknown",
        "payer": payer_display,
        "payer_group": clean_payer_group(s.get("payer_group") or "", payer_display),
        "plan": html_lib.unescape((s.get("plan_name") or "").strip()),
        "code": code,
        "code_type": (s.get("code_type") or "").strip(),
        "procedure": proc_plain,
        "procedure_group": procedure_group(code, proc_plain),
        "category": cat,
        "is_stop_loss": is_stop_loss,
        "rule_label": rule_type_label(cat),
        "rule_short": format_rule_short(s),
        "base": round(float(s.get("naive_listed_dollar") or 0), 2),
        "compiled": round(float(s.get("compiled_contract_price") or 0), 2),
        "delta": round(float(s.get("delta_dollars") or 0), 2),
        "delta_pct": round(float(s.get("delta_pct") or 0), 1),
        "threshold": thr,
        "median_allowed": s.get("reported_median_allowed"),
        "reported_count": (s.get("reported_count") or "").strip(),
        "corroborated": s.get("corroboration_status") in ("corroborated_p90", "corroborated_median"),
        "summary": html_lib.unescape((s.get("plain_english_summary") or "").strip()),
        "verbatim": html_lib.unescape((s.get("verbatim_clause") or "").strip()),
        "mrf_field": (s.get("mrf_field") or "").strip(),
        "mrf_updated": (s.get("mrf_last_updated") or "").strip(),
        "mrf_url": (s.get("mrf_url") or "").strip(),
        "cfg": cfg,
    }


def sort_contracts(records: list[dict]) -> list[dict]:
    """Place verified stop-loss contracts first (with claims-corroborated & featured cases at top)."""
    featured_order = {184: 0, 140: 1, 180: 2, 255: 3, 48: 4, 70: 5, 227: 6, 154: 7}
    cat_rank = {
        "stop_loss_first_dollar": 0,
        "stop_loss_excess_only": 1,
        "stop_loss_to_per_diem": 2,
        "case_rate_plus_per_diem": 3,
        "tiered_per_diem": 4,
        "implant_or_drug_carveout": 5,
    }

    def key(r: dict):
        return (
            0 if r["id"] in featured_order else 1,
            featured_order.get(r["id"], 99),
            0 if r["is_stop_loss"] else 1,
            0 if r["corroborated"] else 1,
            cat_rank.get(r["category"], 9),
            -r["delta"],
        )

    return sorted(records, key=key)


def main() -> None:
    shocks_payload = json.loads((DATA_DIR / "verified_price_shocks.json").read_text())
    national = json.loads((DATA_DIR / "national_summary.json").read_text())

    raw_shocks = shocks_payload["shocks"]
    kept_raw = filter_clinical_realism(raw_shocks)
    records = sort_contracts([build_clean_record(s) for s in kept_raw])

    # Pull exact featured real-life cases for sections 02, 03, 04
    by_id = {r["id"]: r for r in records}
    case_first_dollar = by_id[184]   # Oklahoma Heart Hospital (OK) · Aetna · Coronary bypass
    case_excess_only = by_id[180]    # Temple Health - Chestnut Hill Hospital (PA) · Aetna · Severe pneumonia
    case_daily_switch = by_id[255]   # Deaconess Illinois Red Bud Regional Hospital (IL) · UnitedHealthcare · Severe pneumonia

    nc = national["national_corpus"]
    sv = national["signal_vs_slop"]
    own = national["by_ownership_acute"]
    audit = national["shock_verification_audit"]

    stop_loss_count = sum(1 for r in records if r["is_stop_loss"])
    hospital_count = len({r["hospital"] for r in records})
    state_count = len({r["state"] for r in records})

    for_profit_pct = round(own["For-Profit"]["has_stoploss_concrete"] / own["For-Profit"]["hospitals"] * 100, 1)
    nonprofit_pct = round(own["Nonprofit"]["has_stoploss_concrete"] / own["Nonprofit"]["hospitals"] * 100, 1)
    govt_pct = round(own["Government"]["has_stoploss_concrete"] / own["Government"]["hospitals"] * 100, 1)

    compact_national = {
        "national_corpus": {
            "unique_hospital_mrfs_parsed": nc["unique_hospital_mrfs_parsed"],
            "facilities_represented": nc["facilities_represented"],
            "states_and_dc_covered": nc["states_and_dc_covered"],
            "total_payer_rate_entries": nc["total_payer_rate_entries"],
            "total_rows_with_freetext": nc["total_rows_with_freetext"],
            "pct_rows_with_freetext": nc["pct_rows_with_freetext"],
            "hospitals_with_executable_rule": nc["hospitals_with_executable_rule"],
            "pct_hospitals_with_executable_rule": nc["pct_hospitals_with_executable_rule"],
            "hospitals_with_stoploss_concrete": nc["hospitals_with_stoploss_concrete"],
            "pct_hospitals_with_stoploss_concrete": nc["pct_hospitals_with_stoploss_concrete"],
            "hospitals_omitting_stoploss_threshold": nc["hospitals_omitting_stoploss_threshold"],
            "pct_hospitals_omitting_stoploss_threshold": nc["pct_hospitals_omitting_stoploss_threshold"],
            "hospitals_vague_stoploss_only": nc["hospitals_vague_stoploss_only"],
            "hospitals_with_perdiem_concrete": nc["hospitals_with_perdiem_concrete"],
            "pct_hospitals_with_perdiem_concrete": nc["pct_hospitals_with_perdiem_concrete"],
            "hospitals_with_carveout_concrete": nc["hospitals_with_carveout_concrete"],
            "pct_hospitals_with_carveout_concrete": nc["pct_hospitals_with_carveout_concrete"],
            "hospitals_with_real_gcp": nc["hospitals_with_real_gcp"],
            "hospitals_with_cms_placeholder_copy_paste": nc["hospitals_with_cms_placeholder_copy_paste"],
        },
        "signal_vs_slop": {
            "global_unique_templates_total": sv["global_unique_templates_total"],
            "tier2_exact_clauses_compiled": sv["tier2_exact_clauses_compiled"],
            "occurrence_weighted_pct": sv["occurrence_weighted_pct"],
        },
        "by_ownership_acute": own,
        "by_state": national["by_state"],
        "verification_audit": {
            "candidates_audited": audit["candidates_audited_by_neon"],
            "verified_passed_full_dataset": audit["verified_passed"],
            "clinically_verified_lookup_count": len(records),
            "stop_loss_lookup_count": stop_loss_count,
        },
    }

    embedded_data = {
        "records": records,
        "featured": {
            "first_dollar": case_first_dollar,
            "excess_only": case_excess_only,
            "daily_switch": case_daily_switch,
        },
        "national": compact_national,
    }

    # Prevent closing script tags inside inline JSON
    json_blob = json.dumps(embedded_data, separators=(",", ":")).replace("</", "<\\/")

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Extracting hospital stop-loss pricing from price-transparency documents</title>
<meta name="description" content="How hospital stop-loss clauses override flat negotiated prices, interactive examples from real hospital contracts, and an open lookup of 295 verified rules across 38 states.">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&display=swap" rel="stylesheet">
<style>
  :root {{
    --bg: #F8F2E4;
    --bg-band: #F2E2C2;
    --surface: #FFFBF3;
    --surface-muted: #EFE4CC;
    --ink: #241D18;
    --ink-2: #52483E;
    --ink-3: #7A6F62;
    --border: #DDD0B6;
    --border-strong: rgba(36, 29, 24, 0.28);
    --accent: #C44821;
    --accent-hover: #A43817;
    --accent-soft: #F9E6DC;
    --win-ink: #235B3F;
    --win-bg: #E4F0E8;
    --mid-ink: #8A540E;
    --mid-bg: #F7EBD0;
    --lose-ink: #A63319;
    --lose-bg: #F9E4DC;
    --sans: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
    --max: 1080px;
    --prose: 700px;
  }}

  *, *::before, *::after {{ box-sizing: border-box; }}
  html {{ scroll-behavior: smooth; }}

  body {{
    margin: 0;
    background: var(--bg);
    color: var(--ink);
    font-family: var(--sans);
    font-size: 17px;
    line-height: 1.65;
    font-variant-numeric: tabular-nums;
    -webkit-font-smoothing: antialiased;
    text-rendering: optimizeLegibility;
  }}

  code {{
    font-family: inherit;
    font-weight: 500;
  }}

  a {{
    color: var(--accent);
    text-decoration-thickness: 1px;
    text-underline-offset: 3px;
  }}
  a:hover {{ color: var(--accent-hover); }}

  .container {{
    max-width: var(--max);
    margin: 0 auto;
    padding: 0 28px;
  }}

  /* Header */
  .site-header {{
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    position: sticky;
    top: 0;
    z-index: 40;
  }}
  .header-inner {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 24px;
    min-height: 68px;
  }}
  .brand {{
    display: inline-flex;
    align-items: center;
    gap: 12px;
    color: var(--ink);
    text-decoration: none;
    font-size: 15px;
    font-weight: 500;
    letter-spacing: -0.01em;
  }}
  .brand:hover {{ color: var(--ink); }}
  .brand-mark {{
    width: 28px;
    height: 28px;
    flex-shrink: 0;
  }}
  .nav-links {{
    display: flex;
    align-items: center;
    gap: 28px;
    font-size: 15px;
  }}
  .nav-links a {{
    color: var(--ink-2);
    text-decoration: none;
  }}
  .nav-links a:hover {{
    color: var(--ink);
    text-decoration: underline;
  }}

  /* Hero */
  .hero {{
    background: var(--bg-band);
    border-bottom: 1px solid var(--border);
    padding: 68px 0 64px;
  }}
  .hero-content {{
    max-width: 760px;
  }}
  .hero h1 {{
    margin: 0 0 24px;
    font-size: clamp(32px, 4.6vw, 48px);
    font-weight: 400;
    line-height: 1.12;
    letter-spacing: -0.025em;
    color: var(--ink);
  }}
  .hero-lead {{
    margin: 0 0 18px;
    font-size: 19px;
    line-height: 1.65;
    color: var(--ink-2);
    max-width: 700px;
  }}
  .hero-lead:last-child {{
    margin-bottom: 0;
  }}

  /* Buttons */
  .btn {{
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 8px;
    font-family: var(--sans);
    font-size: 15px;
    font-weight: 500;
    padding: 13px 22px;
    border-radius: 4px;
    border: 1px solid var(--ink);
    cursor: pointer;
    text-decoration: none;
    transition: background-color 0.15s ease, color 0.15s ease, border-color 0.15s ease;
  }}
  .btn-primary {{
    background: var(--ink);
    color: var(--surface);
  }}
  .btn-primary:hover {{
    background: #3B3028;
    color: var(--surface);
  }}
  .btn-secondary {{
    background: var(--surface);
    color: var(--ink);
    border-color: var(--border-strong);
  }}
  .btn-secondary:hover {{
    background: var(--surface-muted);
    color: var(--ink);
    border-color: var(--ink);
  }}
  .hero-meta {{
    font-family: var(--sans);
    font-size: 13px;
    color: var(--ink-3);
  }}

  /* Sections */
  section {{
    padding: 84px 0;
    border-bottom: 1px solid var(--border);
  }}
  .section-head {{
    max-width: var(--prose);
    margin-bottom: 48px;
  }}
  .section-head h2 {{
    margin: 0 0 14px;
    font-size: clamp(28px, 3.6vw, 40px);
    font-weight: 400;
    line-height: 1.15;
    letter-spacing: -0.02em;
    color: var(--ink);
  }}
  .section-head p {{
    margin: 0;
    color: var(--ink-2);
    font-size: 17px;
  }}

  /* Four numbered pricing blocks */
  .pattern-block {{
    padding: 56px 0;
    border-top: 1px solid var(--border);
  }}
  .pattern-block:first-of-type {{
    padding-top: 8px;
    border-top: none;
  }}
  .pattern-block:last-of-type {{
    padding-bottom: 0;
  }}
  .pattern-num {{
    font-family: var(--sans);
    font-size: 14px;
    font-weight: 500;
    color: var(--accent);
    margin-bottom: 8px;
  }}
  .pattern-title {{
    margin: 0 0 14px;
    font-size: clamp(24px, 2.8vw, 31px);
    font-weight: 400;
    line-height: 1.2;
    letter-spacing: -0.018em;
    color: var(--ink);
  }}
  .pattern-desc {{
    margin: 0 0 28px;
    max-width: var(--prose);
    color: var(--ink-2);
    font-size: 17px;
  }}

  /* Interactive card inside each pattern */
  .case-card {{
    background: var(--surface);
    border: 1px solid var(--border-strong);
    border-radius: 4px;
    overflow: hidden;
    margin-bottom: 24px;
  }}
  .case-top {{
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    justify-content: space-between;
    gap: 8px 20px;
    padding: 18px 24px;
    background: var(--surface-muted);
    border-bottom: 1px solid var(--border);
  }}
  .case-name {{
    font-size: 16px;
    font-weight: 600;
    color: var(--ink);
  }}
  .case-sub {{
    font-size: 14px;
    color: var(--ink-2);
    margin-top: 2px;
  }}
  .case-source {{
    font-family: var(--sans);
    font-size: 12px;
    white-space: nowrap;
  }}

  .case-body {{
    padding: 24px;
  }}

  .chart-layout {{
    display: grid;
    grid-template-columns: minmax(0, 1.55fr) minmax(250px, 0.95fr);
    gap: 28px;
    align-items: center;
  }}

  .chart-frame {{
    width: 100%;
    position: relative;
  }}
  .chart-svg {{
    width: 100%;
    height: auto;
    display: block;
    user-select: none;
    touch-action: pan-y;
    cursor: ew-resize;
  }}
  .chart-hint {{
    font-family: var(--sans);
    font-size: 11px;
    color: var(--ink-3);
    margin-top: 6px;
  }}

  /* Readout + controls beside chart */
  .controls-col {{
    display: flex;
    flex-direction: column;
    gap: 18px;
  }}
  .readout-grid {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 12px;
  }}
  .readout-box {{
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 4px;
    padding: 12px 14px;
  }}
  .readout-box.highlight {{
    background: var(--accent-soft);
    border-color: rgba(196, 72, 33, 0.35);
  }}
  .readout-k {{
    font-size: 12.5px;
    color: var(--ink-3);
    margin-bottom: 4px;
  }}
  .readout-v {{
    font-family: var(--sans);
    font-size: 20px;
    font-weight: 500;
    color: var(--ink);
    font-variant-numeric: tabular-nums;
  }}
  .readout-box.highlight .readout-v {{
    color: var(--accent);
  }}
  .readout-note {{
    font-size: 13px;
    color: var(--ink-2);
    line-height: 1.5;
    padding: 10px 12px;
    background: var(--bg);
    border-left: 3px solid var(--accent);
  }}

  .slider-group {{
    display: flex;
    flex-direction: column;
    gap: 8px;
  }}
  .slider-header {{
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 8px;
    font-size: 13px;
    color: var(--ink-2);
  }}
  .slider-val {{
    font-family: var(--sans);
    font-size: 14px;
    font-weight: 500;
    color: var(--ink);
  }}
  input[type="range"] {{
    -webkit-appearance: none;
    appearance: none;
    width: 100%;
    height: 6px;
    background: var(--surface-muted);
    border: 1px solid var(--border);
    border-radius: 999px;
    outline: none;
  }}
  input[type="range"]::-webkit-slider-thumb {{
    -webkit-appearance: none;
    appearance: none;
    width: 18px;
    height: 18px;
    border-radius: 50%;
    background: var(--accent);
    border: 2px solid var(--surface);
    box-shadow: 0 1px 3px rgba(36, 29, 24, 0.35);
    cursor: pointer;
  }}
  input[type="range"]::-moz-range-thumb {{
    width: 18px;
    height: 18px;
    border-radius: 50%;
    background: var(--accent);
    border: 2px solid var(--surface);
    box-shadow: 0 1px 3px rgba(36, 29, 24, 0.35);
    cursor: pointer;
  }}

  .day-pills {{
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }}
  .day-pill {{
    font-family: var(--sans);
    font-size: 12px;
    padding: 5px 10px;
    border: 1px solid var(--border-strong);
    background: var(--surface);
    color: var(--ink-2);
    border-radius: 4px;
    cursor: pointer;
  }}
  .day-pill.active {{
    background: var(--ink);
    color: var(--surface);
    border-color: var(--ink);
  }}

  .raw-toggle {{
    margin-top: 18px;
    padding-top: 14px;
    border-top: 1px solid var(--border);
    font-size: 13.5px;
    color: var(--ink-2);
  }}
  .raw-toggle summary {{
    cursor: pointer;
    color: var(--ink-2);
    font-weight: 500;
    list-style: none;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    user-select: none;
  }}
  .raw-toggle summary::-webkit-details-marker {{ display: none; }}
  .raw-toggle summary::before {{
    content: "+";
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 18px;
    height: 18px;
    border-radius: 50%;
    border: 1px solid var(--border-strong);
    font-size: 13px;
    line-height: 1;
    color: var(--ink-2);
  }}
  .raw-toggle[open] summary::before {{
    content: "−";
    background: var(--ink);
    color: var(--surface);
    border-color: var(--ink);
  }}
  .raw-toggle summary:hover {{ color: var(--ink); }}
  .raw-body {{
    margin-top: 10px;
    padding: 12px 14px;
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 4px;
    font-size: 13px;
    line-height: 1.55;
    color: var(--ink);
  }}
  .raw-meta {{
    font-size: 12px;
    color: var(--ink-3);
    margin-bottom: 6px;
  }}

  /* Party outcomes (Hospital / Insurer / Patient) */
  .parties-grid {{
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 16px;
  }}
  .party-card {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 4px;
    padding: 18px 20px;
  }}
  .party-top {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 6px 8px;
    margin-bottom: 10px;
  }}
  .party-name {{
    font-size: 14px;
    font-weight: 600;
    color: var(--ink);
  }}
  .stance {{
    font-family: var(--sans);
    font-size: 11px;
    font-weight: 500;
    padding: 3px 8px;
    border-radius: 3px;
  }}
  .stance-win {{ background: var(--win-bg); color: var(--win-ink); }}
  .stance-mid {{ background: var(--mid-bg); color: var(--mid-ink); }}
  .stance-lose {{ background: var(--lose-bg); color: var(--lose-ink); }}
  .party-card p {{
    margin: 0;
    font-size: 14.5px;
    line-height: 1.55;
    color: var(--ink-2);
  }}

  /* Lookup section */
  .lookup-controls {{
    background: var(--surface);
    border: 1px solid var(--border-strong);
    border-radius: 4px;
    padding: 20px;
    margin-bottom: 18px;
  }}
  .filter-row {{
    display: grid;
    grid-template-columns: minmax(210px, 1.4fr) repeat(3, minmax(140px, 1fr));
    gap: 12px;
    margin-bottom: 14px;
  }}
  .field label {{
    display: block;
    font-size: 13px;
    font-weight: 500;
    color: var(--ink-2);
    margin-bottom: 6px;
  }}
  .field input,
  .field select {{
    width: 100%;
    font-family: var(--sans);
    font-size: 14.5px;
    color: var(--ink);
    background: var(--bg);
    border: 1px solid var(--border-strong);
    border-radius: 4px;
    padding: 10px 12px;
    outline: none;
  }}
  .field input:focus,
  .field select:focus {{
    border-color: var(--accent);
    background: var(--surface);
  }}

  .pill-bar {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding-top: 14px;
    border-top: 1px solid var(--border);
  }}
  .rule-pills {{
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }}
  .rule-pill {{
    font-family: var(--sans);
    font-size: 13.5px;
    padding: 6px 12px;
    border-radius: 4px;
    border: 1px solid var(--border-strong);
    background: var(--bg);
    color: var(--ink-2);
    cursor: pointer;
    transition: background-color 0.12s ease, color 0.12s ease, border-color 0.12s ease;
  }}
  .rule-pill:hover {{
    border-color: var(--ink);
    color: var(--ink);
  }}
  .rule-pill.active {{
    background: var(--ink);
    color: var(--surface);
    border-color: var(--ink);
  }}
  .pill-count {{
    font-family: var(--sans);
    font-size: 11.5px;
    opacity: 0.78;
    margin-left: 4px;
  }}

  .lookup-meta-row {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    margin-bottom: 12px;
    font-size: 14px;
    color: var(--ink-2);
  }}
  .sort-wrap {{
    display: inline-flex;
    align-items: center;
    gap: 8px;
    font-size: 13.5px;
  }}
  .sort-wrap select {{
    font-family: var(--sans);
    font-size: 13.5px;
    color: var(--ink);
    background: var(--surface);
    border: 1px solid var(--border-strong);
    border-radius: 4px;
    padding: 5px 10px;
  }}

  /* Accordion rows inspired by AIWI's clean horizontal rules + circular + buttons */
  .contract-list {{
    border-top: 1px solid var(--border-strong);
    background: var(--surface);
    border-left: 1px solid var(--border);
    border-right: 1px solid var(--border);
    border-bottom: 1px solid var(--border-strong);
    border-radius: 4px;
  }}
  .contract-item {{
    border-bottom: 1px solid var(--border);
  }}
  .contract-item:last-child {{
    border-bottom: none;
  }}
  .contract-trigger {{
    width: 100%;
    text-align: left;
    background: transparent;
    border: none;
    padding: 18px 20px;
    display: grid;
    grid-template-columns: minmax(0, 1.55fr) minmax(0, 1.25fr) minmax(130px, 0.7fr) auto;
    gap: 16px;
    align-items: center;
    cursor: pointer;
    color: inherit;
    font-family: inherit;
  }}
  .contract-trigger:hover {{
    background: rgba(242, 226, 194, 0.32);
  }}
  .c-hosp {{
    font-size: 15.5px;
    font-weight: 600;
    color: var(--ink);
    line-height: 1.3;
  }}
  .c-loc {{
    font-size: 13px;
    color: var(--ink-3);
    margin-top: 3px;
  }}
  .c-proc {{
    font-size: 14.5px;
    color: var(--ink);
    line-height: 1.35;
  }}
  .c-payer {{
    font-size: 13px;
    color: var(--ink-2);
    margin-top: 3px;
  }}
  .c-price-col {{
    text-align: right;
  }}
  .c-base {{
    font-family: var(--sans);
    font-size: 14.5px;
    font-weight: 500;
    color: var(--ink);
  }}
  .c-rule-short {{
    font-family: var(--sans);
    font-size: 12px;
    color: var(--accent);
    margin-top: 3px;
  }}
  .c-badge {{
    display: inline-block;
    font-family: var(--sans);
    font-size: 11px;
    padding: 2px 7px;
    border-radius: 3px;
    background: var(--surface-muted);
    color: var(--ink-2);
    margin-top: 5px;
  }}
  .c-badge.stop-loss {{
    background: var(--accent-soft);
    color: var(--accent);
  }}
  .c-plus {{
    width: 30px;
    height: 30px;
    border-radius: 50%;
    border: 1px solid var(--border-strong);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-family: var(--sans);
    font-size: 18px;
    line-height: 1;
    color: var(--ink-2);
    flex-shrink: 0;
    transition: background-color 0.15s ease, color 0.15s ease, border-color 0.15s ease;
  }}
  .contract-item.open .c-plus {{
    background: var(--ink);
    color: var(--surface);
    border-color: var(--ink);
  }}

  .contract-detail {{
    display: none;
    padding: 4px 20px 22px;
    background: var(--bg);
    border-top: 1px solid var(--border);
  }}
  .contract-item.open .contract-detail {{
    display: block;
  }}
  .detail-inner {{
    padding-top: 18px;
  }}
  .detail-summary {{
    margin: 0 0 16px;
    font-size: 15px;
    color: var(--ink-2);
    max-width: 780px;
  }}
  .detail-foot {{
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
    margin-top: 16px;
    padding-top: 14px;
    border-top: 1px solid var(--border);
    font-size: 13px;
    color: var(--ink-3);
  }}

  .load-more-wrap {{
    text-align: center;
    margin-top: 20px;
  }}
  .empty-state {{
    padding: 42px 24px;
    text-align: center;
    color: var(--ink-2);
  }}

  /* Methodology */
  .prose-col {{
    max-width: var(--prose);
  }}
  .prose-col p {{
    margin: 0 0 20px;
    color: var(--ink-2);
  }}
  .prose-col p:last-child {{
    margin-bottom: 0;
  }}
  .stat-strip {{
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 16px;
    margin: 34px 0;
  }}
  .stat-card {{
    background: var(--surface);
    border: 1px solid var(--border-strong);
    border-radius: 4px;
    padding: 20px 22px;
  }}
  .stat-num {{
    font-family: var(--sans);
    font-size: clamp(22px, 2.4vw, 28px);
    font-weight: 500;
    line-height: 1.15;
    color: var(--ink);
    margin-bottom: 8px;
    white-space: nowrap;
  }}
  .stat-label {{
    font-size: 14px;
    color: var(--ink-2);
    line-height: 1.45;
  }}
  .callout {{
    margin-top: 28px;
    padding: 18px 22px;
    background: var(--surface-muted);
    border-left: 4px solid var(--accent);
    border-radius: 0 4px 4px 0;
    font-size: 15.5px;
    color: var(--ink-2);
  }}
  .callout strong {{
    color: var(--ink);
  }}

  /* Download CTA section */
  .cta-section {{
    background: var(--bg-band);
    border-bottom: none;
    padding: 84px 0;
  }}
  .cta-box {{
    max-width: 780px;
  }}
  .cta-box h2 {{
    margin: 0 0 24px;
    font-size: clamp(28px, 3.4vw, 38px);
    font-weight: 400;
    line-height: 1.16;
    letter-spacing: -0.02em;
  }}
  .cta-buttons {{
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    margin-bottom: 20px;
  }}
  .cta-note {{
    font-family: var(--sans);
    font-size: 13px;
    color: var(--ink-3);
  }}

  @media (max-width: 740px) {{
    .chart-layout {{ grid-template-columns: 1fr; }}
    .parties-grid {{ grid-template-columns: 1fr; }}
    .filter-row {{ grid-template-columns: 1fr 1fr; }}
    .stat-strip {{ grid-template-columns: 1fr; }}
    .contract-trigger {{
      grid-template-columns: minmax(0, 1fr) auto;
      gap: 10px 14px;
    }}
    .c-price-col {{ text-align: left; grid-column: 1 / 2; }}
    .c-plus {{ grid-row: 1 / 3; grid-column: 2 / 3; align-self: center; }}
  }}
  @media (max-width: 600px) {{
    .container {{ padding: 0 18px; }}
    .nav-links {{ display: none; }}
    .hero {{ padding: 52px 0 48px; }}
    section {{ padding: 60px 0; }}
    .filter-row {{ grid-template-columns: 1fr; }}
    .readout-grid {{ grid-template-columns: 1fr; }}
  }}
</style>
</head>
<body>

<header class="site-header">
  <div class="container header-inner">
    <a class="brand" href="#top">
      <svg class="brand-mark" viewBox="0 0 28 28" fill="none" aria-hidden="true">
        <rect x="1" y="1" width="26" height="26" rx="3" stroke="#241D18" stroke-width="1.5" fill="#F8F2E4"/>
        <path d="M5 19H14V11L23 6" stroke="#C44821" stroke-width="2.2" stroke-linecap="square" stroke-linejoin="miter"/>
        <line x1="14" y1="5" x2="14" y2="23" stroke="#241D18" stroke-width="1" stroke-dasharray="2 2" opacity="0.5"/>
      </svg>
      <span>Hospital Stop-Loss Pricing</span>
    </a>
    <nav class="nav-links" aria-label="Page sections">
      <a href="#how-it-works">How it works</a>
      <a href="#lookup">Contract lookup</a>
      <a href="#methodology">Methodology</a>
      <a href="#download">Download data</a>
    </nav>
  </div>
</header>

<main id="top">
  <div class="hero">
    <div class="container">
      <div class="hero-content">
        <h1>Extracting hospital stop-loss pricing from price-transparency documents</h1>
        <p class="hero-lead">
          Normally, a hospital and an insurer agree on a flat price for a procedure. But what happens when a stay becomes unusually expensive?
        </p>
        <p class="hero-lead">
          A stop-loss clause keeps the hospital from losing too much money. Once charges pass a set dollar amount, the contract switches from a flat price to one of three rules: paying a percentage of the entire bill, adding a percentage of the charges above that threshold, or switching to a daily rate.
        </p>
      </div>
    </div>
  </div>

  <!-- SECTION 1: FOUR PRICING PATTERNS -->
  <section id="how-it-works">
    <div class="container">
      <div class="section-head">
        <h2>Hospital stop-loss pricing rules</h2>
      </div>

      <!-- 01: NO STOP-LOSS -->
      <article class="pattern-block" id="pattern-none">
        <div class="pattern-num">01</div>
        <h3 class="pattern-title">No stop-loss (pure flat rate)</h3>
        <p class="pattern-desc">
          The insurer pays one fixed amount for the entire stay, no matter how many tests, drugs, or extra days are needed.
        </p>

        <div class="case-card">
          <div class="case-top">
            <div>
              <div class="case-name">Real example: Geisinger ProvenCare</div>
              <div class="case-sub">Geisinger Health Plan · Coronary artery bypass surgery</div>
            </div>
            <a class="case-source" href="https://pubmed.ncbi.nlm.nih.gov/17893498/" target="_blank" rel="noopener noreferrer">Published study ↗</a>
          </div>
          <div class="case-body" id="widget-none"></div>
        </div>

        <div class="parties-grid">
          <div class="party-card">
            <div class="party-top">
              <span class="party-name">Hospital</span>
              <span class="stance stance-mid">Wins easy stays, eats disasters</span>
            </div>
            <p>Keeps the leftover margin when a stay is short and uncomplicated, but absorbs unlimited losses if a patient has a severe complication. That gives hospitals a strong financial reason to keep stays short and efficient.</p>
          </div>
          <div class="party-card">
            <div class="party-top">
              <span class="party-name">Insurer &amp; employer</span>
              <span class="stance stance-win">Predictable costs</span>
            </div>
            <p>Knows the exact cost in advance, even on difficult stays, and cannot be hit with higher payouts simply because a hospital raises its itemized list prices.</p>
          </div>
          <div class="party-card">
            <div class="party-top">
              <span class="party-name">Patient</span>
              <span class="stance stance-win">Clearer bills</span>
            </div>
            <p>Faces predictable cost-sharing and lower long-term premium pressure. The main trade-off is that a flat payment can give hospitals a modest financial incentive to discharge patients quickly.</p>
          </div>
        </div>
      </article>

      <!-- 02: FIRST-DOLLAR OVERRIDE -->
      <article class="pattern-block" id="pattern-first-dollar">
        <div class="pattern-num">02</div>
        <h3 class="pattern-title">First-dollar override</h3>
        <p class="pattern-desc">
          Once charges cross the threshold, the flat rate is discarded completely. The insurer pays a set percentage of the entire bill, creating an abrupt price jump right at the cutoff.
        </p>

        <div class="case-card">
          <div class="case-top">
            <div>
              <div class="case-name">Real example: {html_lib.escape(case_first_dollar["hospital"])}</div>
              <div class="case-sub">{html_lib.escape(case_first_dollar["payer"])} · {html_lib.escape(case_first_dollar["procedure"])}</div>
            </div>
            <a class="case-source" href="{html_lib.escape(case_first_dollar["mrf_url"])}" target="_blank" rel="noopener noreferrer">Official price file ↗</a>
          </div>
          <div class="case-body" id="widget-first-dollar"></div>
        </div>

        <div class="parties-grid">
          <div class="party-card">
            <div class="party-top">
              <span class="party-name">Hospital</span>
              <span class="stance stance-win">Biggest upside</span>
            </div>
            <p>Protected from catastrophic losses and rewarded with a sudden jump in revenue the moment charges cross the line. Because the hospital sets its own sticker prices, raising list prices pushes more stays across the cutoff.</p>
          </div>
          <div class="party-card">
            <div class="party-top">
              <span class="party-name">Insurer &amp; employer</span>
              <span class="stance stance-lose">Exposed to a cliff</span>
            </div>
            <p>Crossing the threshold by a single dollar can add tens of thousands to the claim. Insurers typically accept this clause when a local hospital has strong negotiating leverage or offers a lower headline flat rate in exchange.</p>
          </div>
          <div class="party-card">
            <div class="party-top">
              <span class="party-name">Patient</span>
              <span class="stance stance-lose">Highest surprise risk</span>
            </div>
            <p>Standard plans cap your yearly in-network spending, so you will not owe the full spike personally. Still, a sharp bill jump can slam coinsurance straight into your yearly cap and flows back into everyone's premiums over time.</p>
          </div>
        </div>
      </article>

      <!-- 03: EXCESS-ONLY ADD-ON -->
      <article class="pattern-block" id="pattern-excess">
        <div class="pattern-num">03</div>
        <h3 class="pattern-title">Excess-only add-on</h3>
        <p class="pattern-desc">
          Once charges pass the threshold, the insurer adds a percentage of only the charges above that mark.
        </p>

        <div class="case-card">
          <div class="case-top">
            <div>
              <div class="case-name">Real example: {html_lib.escape(case_excess_only["hospital"])}</div>
              <div class="case-sub">{html_lib.escape(case_excess_only["payer"])} · {html_lib.escape(case_excess_only["procedure"])}</div>
            </div>
            <a class="case-source" href="{html_lib.escape(case_excess_only["mrf_url"])}" target="_blank" rel="noopener noreferrer">Official price file ↗</a>
          </div>
          <div class="case-body" id="widget-excess"></div>
        </div>

        <div class="parties-grid">
          <div class="party-card">
            <div class="party-top">
              <span class="party-name">Hospital</span>
              <span class="stance stance-mid">Protected, no windfall</span>
            </div>
            <p>Gets financial relief on genuinely extreme cases without receiving a sudden jackpot for barely crossing the threshold. Higher sticker prices still increase payouts once a stay moves well above the line.</p>
          </div>
          <div class="party-card">
            <div class="party-top">
              <span class="party-name">Insurer &amp; employer</span>
              <span class="stance stance-mid">Shared risk</span>
            </div>
            <p>Shares the cost of major complications without being exposed to a $1 price cliff. Borderline stays are much harder to nudge into a huge payout.</p>
          </div>
          <div class="party-card">
            <div class="party-top">
              <span class="party-name">Patient</span>
              <span class="stance stance-mid">Smoother, milder risk</span>
            </div>
            <p>A borderline complication will not abruptly push your coinsurance into your yearly out-of-pocket cap. Extra costs only grow substantially on genuinely severe stays, though they still track marked-up itemized charges.</p>
          </div>
        </div>
      </article>

      <!-- 04: SWITCH TO DAILY RATE -->
      <article class="pattern-block" id="pattern-daily">
        <div class="pattern-num">04</div>
        <h3 class="pattern-title">Switch to a daily rate</h3>
        <p class="pattern-desc">
          Once charges hit the threshold, the flat rate is replaced by a fixed daily fee multiplied by every day of the stay.
        </p>

        <div class="case-card">
          <div class="case-top">
            <div>
              <div class="case-name">Real example: {html_lib.escape(case_daily_switch["hospital"])}</div>
              <div class="case-sub">{html_lib.escape(case_daily_switch["payer"])} · {html_lib.escape(case_daily_switch["procedure"])}</div>
            </div>
            <a class="case-source" href="{html_lib.escape(case_daily_switch["mrf_url"])}" target="_blank" rel="noopener noreferrer">Official price file ↗</a>
          </div>
          <div class="case-body" id="widget-daily"></div>
        </div>

        <div class="parties-grid">
          <div class="party-card">
            <div class="party-top">
              <span class="party-name">Hospital</span>
              <span class="stance stance-mid">Paid per night</span>
            </div>
            <p>Wins on long, drawn-out hospitalizations because every extra night adds another full daily fee. Earns less than a percentage-of-charges rule on a short stay with very expensive drugs or implants.</p>
          </div>
          <div class="party-card">
            <div class="party-top">
              <span class="party-name">Insurer &amp; employer</span>
              <span class="stance stance-mid">Shielded from supply markups</span>
            </div>
            <p>Still faces a step jump at the threshold and pays more for longer stays, but once the daily rate takes over, marked-up pills, lab tests, and supplies cannot keep pushing the bill higher.</p>
          </div>
          <div class="party-card">
            <div class="party-top">
              <span class="party-name">Patient</span>
              <span class="stance stance-mid">Depends on stay length</span>
            </div>
            <p>Worse if you barely cross the line or stay a long time, because the sudden jump can push you toward your yearly cap and the hospital loses its financial reason to speed up discharge. Better on a short, intense stay where a few daily fees cost far less than a percentage of a huge itemized bill.</p>
          </div>
        </div>
      </article>
    </div>
  </section>

  <!-- SECTION 2: GENERAL LOOKUP -->
  <section id="lookup">
    <div class="container">
      <div class="section-head">
        <h2>Search verified hospital contracts</h2>
      </div>

      <div class="lookup-controls">
        <div class="filter-row">
          <div class="field">
            <label for="f-search">Hospital, city, or procedure</label>
            <input id="f-search" type="search" placeholder="e.g. Oklahoma Heart, Chicago, C-section..." autocomplete="off">
          </div>
          <div class="field">
            <label for="f-state">State</label>
            <select id="f-state"><option value="">All states ({state_count})</option></select>
          </div>
          <div class="field">
            <label for="f-proc">Procedure</label>
            <select id="f-proc"><option value="">All procedures</option></select>
          </div>
          <div class="field">
            <label for="f-payer">Insurer</label>
            <select id="f-payer"><option value="">All insurers</option></select>
          </div>
        </div>

        <div class="pill-bar">
          <div class="rule-pills" id="rule-pills" role="group" aria-label="Filter by pricing rule type"></div>
        </div>
      </div>

      <div class="lookup-meta-row">
        <div id="lookup-status">Loading contracts...</div>
        <div class="sort-wrap">
          <label for="f-sort">Sort by</label>
          <select id="f-sort">
            <option value="featured">Stop-loss first</option>
            <option value="delta">Largest bill increase</option>
            <option value="base_asc">Lowest listed flat price</option>
            <option value="hospital">Hospital name (A–Z)</option>
          </select>
        </div>
      </div>

      <div class="contract-list" id="contract-list"></div>
      <div class="load-more-wrap" id="load-more-wrap"></div>
    </div>
  </section>

  <!-- SECTION 3: METHODOLOGY -->
  <section id="methodology">
    <div class="container">
      <div class="section-head">
        <h2>How we extracted this data</h2>
      </div>

      <div class="prose-col">
        <p>
          Federal rules require every U.S. hospital to post a downloadable file listing the rates it negotiated with health insurers. On the surface, these files look like clean price tables showing a single flat dollar amount for childbirth, pneumonia, or heart surgery. In practice, hospitals often place the real billing triggers (stop-loss thresholds, extra-day fees, and surgical implant add-ons) inside unstructured notes columns. Standard price-comparison tools usually read only the flat dollar column and skip those notes.
        </p>
        <p>
          To measure what is inside those notes nationwide, we downloaded and scanned <strong>{nc["unique_hospital_mrfs_parsed"]:,} unique hospital price files</strong> representing <strong>{nc["facilities_represented"]:,} facilities</strong> across all 50 states and Washington, D.C. Across <strong>4.06 billion</strong> insurer rate rows, <strong>{sv["occurrence_weighted_pct"]["executable_pricing_rule"]}%</strong> of stored notes contain actual pricing math that changes the bill.
        </p>
        <p>
          Because hospitals repeat the same contract wording across thousands of procedures, masking numbers collapsed 3.37 billion text cells into <strong>{sv["global_unique_templates_total"]:,} unique templates</strong>. We used language models to turn those English clauses into structured formulas, compiled 15,000 exact verbatim hospital clauses with their real dollar thresholds, ran each formula through a deterministic calculator, and independently audited <strong>{audit["candidates_audited_by_neon"]:,}</strong> candidate contracts for exact wording, arithmetic, and medical realism. Removing implausible scenarios, ambiguous wording, and duplicate campuses left <strong>{audit["verified_passed"]} audited contracts</strong> in the open dataset and <strong>{len(records)} clinically grounded contracts</strong> in the lookup above.
        </p>
      </div>

      <div class="stat-strip">
        <div class="stat-card">
          <div class="stat-num">{nc["pct_hospitals_omitting_stoploss_threshold"]}%</div>
          <div class="stat-label">of hospitals ({nc["hospitals_omitting_stoploss_threshold"]:,} of {nc["unique_hospital_mrfs_parsed"]:,}) publish no concrete stop-loss dollar trigger, including {nc["hospitals_vague_stoploss_only"]:,} that admit a stop-loss applies without naming the amount.</div>
        </div>
        <div class="stat-card">
          <div class="stat-num">{for_profit_pct}% vs. {govt_pct}%</div>
          <div class="stat-label">For-profit acute care hospitals publish concrete stop-loss triggers at {for_profit_pct}%, compared with {nonprofit_pct}% at nonprofits and {govt_pct}% at government hospitals.</div>
        </div>
        <div class="stat-card">
          <div class="stat-num">{nc["hospitals_with_cms_placeholder_copy_paste"]} vs. {nc["hospitals_with_real_gcp"]}</div>
          <div class="stat-label">More hospitals ({nc["hospitals_with_cms_placeholder_copy_paste"]}) accidentally left Medicare's fake example insurers ("Platform Health Insurance") in their live files than used the contract-provisions column for real rules ({nc["hospitals_with_real_gcp"]}).</div>
        </div>
      </div>

      <div class="prose-col">
        <div class="callout">
          <strong>What these numbers do and do not show:</strong> Public price files describe contracted payment rules, not individual patient bills. Most hospitals do not report how often a stop-loss clause is triggered in practice; when a hospital published its past median paid amount, we display it alongside the formula. People on standard ACA-compliant health plans are still protected by federal annual out-of-pocket limits for in-network care, so most of a large stop-loss spike is paid by the insurer or employer and shows up indirectly in premiums and deductibles.
        </div>
      </div>
    </div>
  </section>

  <!-- SECTION 4: DOWNLOAD CTA -->
  <section class="cta-section" id="download">
    <div class="container">
      <div class="cta-box">
        <h2>Download the extracted dataset</h2>
        <div class="cta-buttons">
          <button type="button" class="btn btn-primary" id="btn-dl-csv">Download verified contracts (CSV)</button>
          <button type="button" class="btn btn-secondary" id="btn-dl-json">Download verified contracts (JSON)</button>
          <button type="button" class="btn btn-secondary" id="btn-dl-summary">Download national summary (JSON)</button>
        </div>
        <div class="cta-note">
          Source files: Trilliant Health Oria hospital MRF index + live hospital CMS v3 standardcharges files + CMS Hospital General Information.
        </div>
      </div>
    </div>
  </section>
</main>

<script id="app-data" type="application/json">{json_blob}</script>
<script>
(function() {{
  const DATA = JSON.parse(document.getElementById("app-data").textContent);
  const RECORDS = DATA.records;
  const FEATURED = DATA.featured;
  const NATIONAL = DATA.national;

  function fmtMoney(n) {{
    if (n == null || isNaN(n)) return "—";
    return "$" + Math.round(n).toLocaleString("en-US");
  }}

  function fmtShort(n) {{
    if (n >= 1000000) {{
      const v = n / 1000000;
      return "$" + (Math.abs(v - Math.round(v * 10) / 10) < 0.01 ? v.toFixed(1) : v.toFixed(2)) + "M";
    }}
    if (n >= 1000) {{
      const k = n / 1000;
      return "$" + (Math.abs(k - Math.round(k)) < 0.05 ? Math.round(k) : k.toFixed(1)) + "k";
    }}
    return "$" + Math.round(n);
  }}

  function esc(str) {{
    return String(str == null ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }}

  function evalContract(cfg, val, losOverride) {{
    const m = cfg.mode;
    const base = Number(cfg.base_rate || 0);
    let price = base;
    if (m === "flat_only") {{
      price = base;
    }} else if (m === "charges_first_dollar") {{
      price = val > cfg.threshold ? (cfg.pct / 100) * val : base;
    }} else if (m === "charges_excess") {{
      price = val > cfg.threshold ? base + (cfg.pct / 100) * (val - cfg.threshold) : base;
    }} else if (m === "charges_and_los") {{
      const days = losOverride != null ? losOverride : (cfg.default_los || 5);
      price = val >= cfg.threshold ? days * cfg.per_diem_rate : base;
    }} else if (m === "los_per_diem") {{
      const extra = Math.max(0, val - (cfg.included_days || 1));
      price = base + extra * cfg.per_diem_rate;
    }} else if (m === "tiered_los") {{
      const tiers = cfg.tiers || [];
      let sum = 0;
      const days = Math.max(1, Math.round(val));
      for (let d = 1; d <= days; d++) {{
        let rate = tiers.length ? tiers[tiers.length - 1].rate_dollars : base;
        for (let i = 0; i < tiers.length; i++) {{
          const t = tiers[i];
          const ed = t.end_day == null ? 9999 : t.end_day;
          if (d >= t.start_day && d <= ed) {{
            rate = t.rate_dollars;
            break;
          }}
        }}
        sum += rate;
      }}
      price = sum;
    }} else if (m === "implant_carveout") {{
      const thr = Number(cfg.threshold || 0);
      if (cfg.excess_only !== false) {{
        price = base + (cfg.pct / 100) * Math.max(0, val - thr);
      }} else {{
        price = base + (val > thr ? (cfg.pct / 100) * val : 0);
      }}
    }}
    if (cfg.max_cap != null) {{
      price = Math.min(price, cfg.max_cap);
    }}
    return price;
  }}

  function getAxisSpec(cfg) {{
    const m = cfg.mode;
    if (m === "flat_only" || m === "charges_first_dollar" || m === "charges_excess" || m === "charges_and_los") {{
      const minX = cfg.min_charges;
      const maxX = cfg.max_charges;
      const step = maxX - minX > 600000 ? 10000 : (maxX - minX > 200000 ? 5000 : 1000);
      return {{
        xLabel: "Hospital billed charges (sticker price) →",
        sliderLabel: "Hospital billed charges",
        minX,
        maxX,
        step,
        defaultX: cfg.default_charges,
        fmtX: fmtMoney,
        fmtTickX: fmtShort,
        threshold: m === "flat_only" ? null : cfg.threshold,
        isDayMode: false,
      }};
    }}
    if (m === "implant_carveout") {{
      return {{
        xLabel: "Surgical implant charges →",
        sliderLabel: "Implant charges",
        minX: cfg.min_implant || 0,
        maxX: cfg.max_implant || 60000,
        step: 1000,
        defaultX: cfg.default_implant || 18000,
        fmtX: fmtMoney,
        fmtTickX: fmtShort,
        threshold: cfg.threshold > 0 ? cfg.threshold : null,
        isDayMode: false,
      }};
    }}
    const minD = cfg.min_los || 1;
    const maxD = cfg.max_los || 15;
    let thrDay = null;
    if (m === "los_per_diem") thrDay = cfg.included_days || 1;
    if (m === "tiered_los" && cfg.tiers && cfg.tiers.length >= 2) thrDay = cfg.tiers[1].start_day;
    return {{
      xLabel: "Length of stay (days) →",
      sliderLabel: "Length of stay",
      minX: minD,
      maxX: maxD,
      step: 1,
      defaultX: cfg.default_los || Math.min(maxD, (thrDay || 3) + 3),
      fmtX: (v) => Math.round(v) + (Math.round(v) === 1 ? " day" : " days"),
      fmtTickX: (v) => "Day " + Math.round(v),
      threshold: thrDay,
      isDayMode: true,
    }};
  }}

  function buildPolylinePoints(cfg, spec, losVal) {{
    const pts = [];
    const m = cfg.mode;
    if (spec.isDayMode) {{
      for (let d = spec.minX; d <= spec.maxX; d++) {{
        pts.push([d, evalContract(cfg, d, losVal)]);
      }}
      return pts;
    }}
    const thr = spec.threshold;
    const minX = spec.minX;
    const maxX = spec.maxX;
    pts.push([minX, evalContract(cfg, minX, losVal)]);
    if (thr != null && thr > minX && thr < maxX) {{
      if (m === "charges_first_dollar") {{
        pts.push([thr, cfg.base_rate]);
        pts.push([thr, (cfg.pct / 100) * thr]);
      }} else if (m === "charges_and_los") {{
        pts.push([thr, cfg.base_rate]);
        pts.push([thr, (losVal || cfg.default_los || 5) * cfg.per_diem_rate]);
      }} else {{
        pts.push([thr, evalContract(cfg, thr, losVal)]);
      }}
    }}
    pts.push([maxX, evalContract(cfg, maxX, losVal)]);
    return pts;
  }}

  function renderChartSVG(svgEl, cfg, spec, currentX, losVal, opts) {{
    const W = 560;
    const H = opts.compact ? 248 : 284;
    const padL = 62;
    const padR = 20;
    const padT = 46;
    const padB = 46;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const pts = buildPolylinePoints(cfg, spec, losVal);
    let maxY = Math.max(cfg.base_rate * 1.4, ...pts.map(p => p[1]));
    if (opts.fixedMaxY) maxY = Math.max(maxY, opts.fixedMaxY);
    if (opts.medianAllowed) maxY = Math.max(maxY, opts.medianAllowed * 1.15);
    // Round maxY to a clean tick ceiling
    const mag = Math.pow(10, Math.floor(Math.log10(Math.max(maxY, 1000))));
    const norm = maxY / mag;
    const niceMult = norm <= 1.2 ? 1.2 : norm <= 1.5 ? 1.5 : norm <= 2 ? 2 : norm <= 2.5 ? 2.5 : norm <= 3 ? 3 : norm <= 4 ? 4 : norm <= 5 ? 5 : norm <= 6 ? 6 : norm <= 8 ? 8 : 10;
    const yTop = Math.ceil((niceMult * mag) / 1000) * 1000;

    const sx = (x) => padL + ((x - spec.minX) / Math.max(1, spec.maxX - spec.minX)) * plotW;
    const sy = (y) => padT + plotH - (y / Math.max(1, yTop)) * plotH;

    const strokeCol = cfg.mode === "flat_only" ? "#235B3F" : "#C44821";
    let parts = [];
    // Plot background
    parts.push(`<rect x="${{padL}}" y="${{padT}}" width="${{plotW}}" height="${{plotH}}" fill="#FFFBF3"/>`);

    // Top-left Y-axis title (color-coded to the plotted payment line)
    parts.push(`<text x="${{padL}}" y="15" text-anchor="start" fill="${{strokeCol}}" font-family="Inter, -apple-system, BlinkMacSystemFont, sans-serif" font-size="12" font-weight="600">↑ What the insurer pays</text>`);

    // Horizontal gridlines + Y ticks
    const ySteps = 4;
    for (let i = 0; i <= ySteps; i++) {{
      const yVal = (yTop / ySteps) * i;
      const yPos = sy(yVal);
      parts.push(`<line x1="${{padL}}" y1="${{yPos.toFixed(1)}}" x2="${{W - padR}}" y2="${{yPos.toFixed(1)}}" stroke="${{i === 0 ? "#241D18" : "#E8DEC8"}}" stroke-width="${{i === 0 ? 1.2 : 1}}"/>`);
      parts.push(`<text x="${{padL - 9}}" y="${{(yPos + 4).toFixed(1)}}" text-anchor="end" fill="#7A6F62" font-family="Inter, -apple-system, BlinkMacSystemFont, sans-serif" font-size="11">${{i === 0 ? "$0" : fmtShort(yVal)}}</text>`);
    }}

    // X ticks
    const xTickCount = spec.isDayMode ? Math.min(5, spec.maxX - spec.minX) : 4;
    for (let i = 0; i <= xTickCount; i++) {{
      const xVal = spec.minX + ((spec.maxX - spec.minX) / Math.max(1, xTickCount)) * i;
      const xPos = sx(xVal);
      parts.push(`<line x1="${{xPos.toFixed(1)}}" y1="${{padT + plotH}}" x2="${{xPos.toFixed(1)}}" y2="${{padT + plotH + 5}}" stroke="#7A6F62" stroke-width="1"/>`);
      parts.push(`<text x="${{xPos.toFixed(1)}}" y="${{padT + plotH + 18}}" text-anchor="middle" fill="#7A6F62" font-family="Inter, -apple-system, BlinkMacSystemFont, sans-serif" font-size="11">${{spec.fmtTickX(xVal)}}</text>`);
    }}

    // X-axis title
    parts.push(`<text x="${{(padL + plotW / 2).toFixed(1)}}" y="${{H - 6}}" text-anchor="middle" fill="#52483E" font-family="Inter, -apple-system, BlinkMacSystemFont, sans-serif" font-size="12" font-weight="500">${{esc(spec.xLabel)}}</text>`);

    // Shaded trigger region
    if (spec.threshold != null && spec.threshold > spec.minX && spec.threshold < spec.maxX) {{
      const tx = sx(spec.threshold);
      parts.push(`<rect x="${{tx.toFixed(1)}}" y="${{padT}}" width="${{(padL + plotW - tx).toFixed(1)}}" height="${{plotH}}" fill="#C44821" opacity="0.06"/>`);
      parts.push(`<line x1="${{tx.toFixed(1)}}" y1="${{padT - 4}}" x2="${{tx.toFixed(1)}}" y2="${{padT + plotH}}" stroke="#C44821" stroke-width="1.25" stroke-dasharray="4 3" opacity="0.8"/>`);
      const labelAnchor = tx > padL + plotW * 0.68 ? "end" : (tx < padL + plotW * 0.22 ? "start" : "middle");
      const thrText = spec.isDayMode ? ("After Day " + spec.threshold) : ("Threshold: " + fmtMoney(spec.threshold));
      parts.push(`<text x="${{tx.toFixed(1)}}" y="${{padT - 10}}" text-anchor="${{labelAnchor}}" fill="#A43817" font-family="Inter, -apple-system, BlinkMacSystemFont, sans-serif" font-size="11" font-weight="500">${{thrText}}</text>`);
    }}

    // Optional historical median payout marker
    if (opts.medianAllowed && opts.medianAllowed <= yTop) {{
      const my = sy(opts.medianAllowed);
      parts.push(`<line x1="${{padL}}" y1="${{my.toFixed(1)}}" x2="${{W - padR}}" y2="${{my.toFixed(1)}}" stroke="#235B3F" stroke-width="1.2" stroke-dasharray="3 3" opacity="0.85"/>`);
      parts.push(`<text x="${{padL + 6}}" y="${{(my - 6).toFixed(1)}}" text-anchor="start" fill="#235B3F" stroke="#FFFBF3" stroke-width="4" paint-order="stroke" font-family="Inter, -apple-system, BlinkMacSystemFont, sans-serif" font-size="10.5" font-weight="500">Past median paid: ${{fmtMoney(opts.medianAllowed)}}</text>`);
    }}

    // Flat base reference dashed line when price exceeds base
    const baseY = sy(cfg.base_rate);
    parts.push(`<line x1="${{padL}}" y1="${{baseY.toFixed(1)}}" x2="${{W - padR}}" y2="${{baseY.toFixed(1)}}" stroke="#7A6F62" stroke-width="1" stroke-dasharray="2 3" opacity="0.55"/>`);

    // Main pricing curve
    const dAttr = pts.map((p, idx) => `${{idx === 0 ? "M" : "L"}}${{sx(p[0]).toFixed(1)}},${{sy(p[1]).toFixed(1)}}`).join(" ");
    parts.push(`<path d="${{dAttr}}" fill="none" stroke="${{strokeCol}}" stroke-width="2.75" stroke-linejoin="round" stroke-linecap="round"/>`);

    // Current interactive marker
    const curYVal = evalContract(cfg, currentX, losVal);
    const cx = sx(currentX);
    const cy = sy(curYVal);
    parts.push(`<line x1="${{cx.toFixed(1)}}" y1="${{cy.toFixed(1)}}" x2="${{cx.toFixed(1)}}" y2="${{padT + plotH}}" stroke="#241D18" stroke-width="1" stroke-dasharray="2 2" opacity="0.45"/>`);
    parts.push(`<circle cx="${{cx.toFixed(1)}}" cy="${{cy.toFixed(1)}}" r="6" fill="${{strokeCol}}" stroke="#FFFBF3" stroke-width="2.2"/>`);

    // Floating value pill near active point (avoid colliding with top edge or median label)
    const pillText = fmtMoney(curYVal);
    const pillW = pillText.length * 7.6 + 16;
    const pillH = 22;
    let pillX = cx - pillW / 2;
    if (pillX < padL + 4) pillX = padL + 4;
    if (pillX + pillW > W - padR - 4) pillX = W - padR - 4 - pillW;
    let pillY = cy - pillH - 10;
    const medianY = opts.medianAllowed && opts.medianAllowed <= yTop ? sy(opts.medianAllowed) : null;
    const hitsMedian = medianY != null && pillY < medianY + 4 && pillY + pillH > medianY - 18 && pillX < padL + 200;
    if (pillY < padT + 2 || hitsMedian) pillY = cy + 12;
    if (pillY + pillH > padT + plotH - 2) pillY = cy - pillH - 10;
    parts.push(`<rect x="${{pillX.toFixed(1)}}" y="${{pillY.toFixed(1)}}" width="${{pillW.toFixed(1)}}" height="${{pillH}}" rx="3" fill="#241D18"/>`);
    parts.push(`<text x="${{(pillX + pillW / 2).toFixed(1)}}" y="${{(pillY + 15).toFixed(1)}}" text-anchor="middle" fill="#FFFBF3" font-family="Inter, -apple-system, BlinkMacSystemFont, sans-serif" font-size="11.5" font-weight="500">${{pillText}}</text>`);

    svgEl.setAttribute("viewBox", `0 0 ${{W}} ${{H}}`);
    svgEl.innerHTML = parts.join("");
  }}

  function mountInteractiveWidget(container, cfg, opts) {{
    const spec = getAxisSpec(cfg);
    let currentX = opts.initialX != null ? opts.initialX : spec.defaultX;
    let losVal = cfg.default_los || 5;
    const showDays = cfg.mode === "charges_and_los";

    const dayChoices = [3, 5, 7, 10];
    const dayHtml = showDays ? `
      <div class="slider-group">
        <div class="slider-header">
          <span>Length of stay</span>
          <span class="slider-val" data-los-label>${{losVal}} days</span>
        </div>
        <div class="day-pills">
          ${{dayChoices.map(d => `<button type="button" class="day-pill${{d === losVal ? " active" : ""}}" data-day="${{d}}">${{d}} days</button>`).join("")}}
        </div>
      </div>
    ` : "";

    const verbatimHtml = opts.verbatim ? `
      <details class="raw-toggle">
        <summary>See raw data</summary>
        <div class="raw-body">
          <div class="raw-meta">${{esc(opts.rawLabel || "Source column")}}: <code>${{esc(opts.mrfField || "notes")}}</code></div>
          <div>${{opts.rawUnquoted ? esc(opts.verbatim) : '"' + esc(opts.verbatim) + '"'}}</div>
        </div>
      </details>
    ` : "";

    const showNote = cfg.mode !== "flat_only";

    container.innerHTML = `
      <div class="chart-layout">
        <div class="chart-frame">
          <svg class="chart-svg" role="img" aria-label="Interactive hospital price curve"></svg>
          <div class="chart-hint">Drag the slider or click anywhere on the graph</div>
        </div>
        <div class="controls-col">
          <div class="readout-grid">
            <div class="readout-box">
              <div class="readout-k">Listed flat price</div>
              <div class="readout-v">${{fmtMoney(cfg.base_rate)}}</div>
            </div>
            <div class="readout-box" data-paid-box>
              <div class="readout-k">Insurer pays</div>
              <div class="readout-v" data-paid-val>—</div>
            </div>
          </div>
          <div class="slider-group">
            <div class="slider-header">
              <span>${{esc(spec.sliderLabel)}}</span>
              <span class="slider-val" data-x-label>—</span>
            </div>
            <input type="range" min="${{spec.minX}}" max="${{spec.maxX}}" step="${{spec.step}}" value="${{currentX}}">
          </div>
          ${{dayHtml}}
          ${{showNote ? '<div class="readout-note" data-status-note></div>' : ''}}
        </div>
      </div>
      ${{verbatimHtml}}
    `;

    const svgEl = container.querySelector(".chart-svg");
    const rangeEl = container.querySelector('input[type="range"]');
    const xLabelEl = container.querySelector("[data-x-label]");
    const paidValEl = container.querySelector("[data-paid-val]");
    const paidBoxEl = container.querySelector("[data-paid-box]");
    const noteEl = container.querySelector("[data-status-note]");
    const losLabelEl = container.querySelector("[data-los-label]");

    function update() {{
      const price = evalContract(cfg, currentX, losVal);
      const diff = price - cfg.base_rate;
      xLabelEl.textContent = spec.fmtX(currentX);
      paidValEl.textContent = fmtMoney(price);
      paidBoxEl.classList.toggle("highlight", diff > 0.5);

      if (!noteEl) {{
        // no status note for pure flat rate
      }} else if (cfg.mode === "charges_first_dollar") {{
        if (currentX > cfg.threshold) {{
          noteEl.textContent = `Threshold crossed: the ${{fmtMoney(cfg.base_rate)}} flat rate is dropped, and the plan pays ${{cfg.pct}}% of the full ${{fmtMoney(currentX)}} bill (+${{fmtMoney(diff)}} above the listed rate).`;
        }} else {{
          noteEl.textContent = `Still below the ${{fmtMoney(cfg.threshold)}} threshold, so the ${{fmtMoney(cfg.base_rate)}} flat rate applies. Drag past ${{fmtMoney(cfg.threshold)}} to see the jump.`;
        }}
      }} else if (cfg.mode === "charges_excess") {{
        if (currentX > cfg.threshold) {{
          const excess = currentX - cfg.threshold;
          noteEl.textContent = `${{fmtMoney(excess)}} over the ${{fmtMoney(cfg.threshold)}} line: adds ${{cfg.pct}}% of that excess (+${{fmtMoney(diff)}}) on top of the ${{fmtMoney(cfg.base_rate)}} flat rate.`;
        }} else {{
          noteEl.textContent = `Below the ${{fmtMoney(cfg.threshold)}} threshold, so only the ${{fmtMoney(cfg.base_rate)}} flat rate applies. Notice there is no cliff when you cross it.`;
        }}
      }} else if (cfg.mode === "charges_and_los") {{
        if (currentX >= cfg.threshold) {{
          noteEl.textContent = `Threshold reached: the flat rate is replaced by ${{losVal}} days × ${{fmtMoney(cfg.per_diem_rate)}}/day = ${{fmtMoney(price)}} (+${{fmtMoney(diff)}} above the listed rate).`;
        }} else {{
          noteEl.textContent = `Under the ${{fmtMoney(cfg.threshold)}} trigger, so the ${{fmtMoney(cfg.base_rate)}} flat rate applies regardless of stay length.`;
        }}
      }} else if (cfg.mode === "los_per_diem") {{
        const inc = cfg.included_days || 1;
        if (currentX > inc) {{
          const extra = Math.round(currentX - inc);
          noteEl.textContent = `${{extra}} extra ${{extra === 1 ? "day" : "days"}} past Day ${{inc}} at ${{fmtMoney(cfg.per_diem_rate)}}/day adds +${{fmtMoney(diff)}} to the listed rate.`;
        }} else {{
          noteEl.textContent = `Within the first ${{inc}} ${{inc === 1 ? "day" : "days"}} covered by the ${{fmtMoney(cfg.base_rate)}} base rate.`;
        }}
      }} else if (cfg.mode === "tiered_los") {{
        noteEl.textContent = `A ${{Math.round(currentX)}}-day stay totals ${{fmtMoney(price)}} across the contract's daily tiers.`;
      }} else if (cfg.mode === "implant_carveout") {{
        noteEl.textContent = `Adds ${{cfg.pct}}% of surgical implant charges (+${{fmtMoney(diff)}}) on top of the ${{fmtMoney(cfg.base_rate)}} base rate.`;
      }}

      renderChartSVG(svgEl, cfg, spec, currentX, losVal, opts);
    }}

    rangeEl.addEventListener("input", () => {{
      currentX = Number(rangeEl.value);
      update();
    }});

    if (showDays) {{
      container.querySelectorAll(".day-pill").forEach(btn => {{
        btn.addEventListener("click", () => {{
          losVal = Number(btn.dataset.day);
          if (losLabelEl) losLabelEl.textContent = losVal + " days";
          container.querySelectorAll(".day-pill").forEach(b => b.classList.toggle("active", b === btn));
          update();
        }});
      }});
    }}

    // Click or drag directly on the SVG plot
    let dragging = false;
    function setFromPointer(ev) {{
      const rect = svgEl.getBoundingClientRect();
      const padL = 62 / 560;
      const padR = 20 / 560;
      const rel = (ev.clientX - rect.left) / rect.width;
      const t = Math.max(0, Math.min(1, (rel - padL) / (1 - padL - padR)));
      const raw = spec.minX + t * (spec.maxX - spec.minX);
      const snapped = Math.round(raw / spec.step) * spec.step;
      currentX = Math.max(spec.minX, Math.min(spec.maxX, snapped));
      rangeEl.value = currentX;
      update();
    }}
    svgEl.addEventListener("pointerdown", (ev) => {{
      dragging = true;
      svgEl.setPointerCapture(ev.pointerId);
      setFromPointer(ev);
    }});
    svgEl.addEventListener("pointermove", (ev) => {{
      if (dragging) setFromPointer(ev);
    }});
    svgEl.addEventListener("pointerup", () => {{ dragging = false; }});
    svgEl.addEventListener("pointercancel", () => {{ dragging = false; }});

    update();
  }}

  // Mount the four explainer widgets
  mountInteractiveWidget(
    document.getElementById("widget-none"),
    {{
      mode: "flat_only",
      base_rate: FEATURED.first_dollar.base,
      min_charges: 50000,
      max_charges: 200000,
      default_charges: 110000,
    }},
    {{
      fixedMaxY: 130000,
      verbatim: "Geisinger ProvenCare charges a single fixed package fee for elective coronary artery bypass surgery, covering preoperative care, the hospital stay, and 90 days of related complications with no extra outlier bill. Plotted using a $41,758 flat rate to match example 02.",
      mrfField: "Annals of Surgery (2007)",
      rawLabel: "Source",
      rawUnquoted: true,
    }}
  );

  mountInteractiveWidget(
    document.getElementById("widget-first-dollar"),
    FEATURED.first_dollar.cfg,
    {{
      fixedMaxY: 130000,
      medianAllowed: FEATURED.first_dollar.median_allowed,
      verbatim: FEATURED.first_dollar.verbatim,
      mrfField: FEATURED.first_dollar.mrf_field,
    }}
  );

  mountInteractiveWidget(
    document.getElementById("widget-excess"),
    FEATURED.excess_only.cfg,
    {{
      verbatim: FEATURED.excess_only.verbatim,
      mrfField: FEATURED.excess_only.mrf_field,
    }}
  );

  mountInteractiveWidget(
    document.getElementById("widget-daily"),
    FEATURED.daily_switch.cfg,
    {{
      fixedMaxY: 60000,
      verbatim: FEATURED.daily_switch.verbatim,
      mrfField: FEATURED.daily_switch.mrf_field,
    }}
  );

  // ---------------- LOOKUP SECTION ----------------
  const searchInput = document.getElementById("f-search");
  const stateSelect = document.getElementById("f-state");
  const procSelect = document.getElementById("f-proc");
  const payerSelect = document.getElementById("f-payer");
  const sortSelect = document.getElementById("f-sort");
  const pillsWrap = document.getElementById("rule-pills");
  const listEl = document.getElementById("contract-list");
  const statusEl = document.getElementById("lookup-status");
  const loadMoreEl = document.getElementById("load-more-wrap");

  // Populate filter dropdowns
  const stateCounts = {{}};
  const procCounts = {{}};
  const payerCounts = {{}};
  RECORDS.forEach(r => {{
    stateCounts[r.state] = (stateCounts[r.state] || 0) + 1;
    procCounts[r.procedure_group] = (procCounts[r.procedure_group] || 0) + 1;
    payerCounts[r.payer_group] = (payerCounts[r.payer_group] || 0) + 1;
  }});

  Object.keys(stateCounts)
    .sort((a, b) => (RECORDS.find(r => r.state === a).state_name).localeCompare(RECORDS.find(r => r.state === b).state_name))
    .forEach(st => {{
      const name = RECORDS.find(r => r.state === st).state_name;
      const opt = document.createElement("option");
      opt.value = st;
      opt.textContent = `${{name}} (${{stateCounts[st]}})`;
      stateSelect.appendChild(opt);
    }});

  Object.keys(procCounts)
    .sort((a, b) => procCounts[b] - procCounts[a])
    .forEach(pg => {{
      const opt = document.createElement("option");
      opt.value = pg;
      opt.textContent = `${{pg}} (${{procCounts[pg]}})`;
      procSelect.appendChild(opt);
    }});

  Object.keys(payerCounts)
    .sort((a, b) => (a === "Other insurers" ? 1 : b === "Other insurers" ? -1 : payerCounts[b] - payerCounts[a]))
    .forEach(pg => {{
      const opt = document.createElement("option");
      opt.value = pg;
      opt.textContent = `${{pg}} (${{payerCounts[pg]}})`;
      payerSelect.appendChild(opt);
    }});

  const ruleOptions = [
    {{ key: "all", label: "All rules", count: RECORDS.length }},
    {{ key: "stop_loss_all", label: "All stop-loss", count: RECORDS.filter(r => r.is_stop_loss).length }},
    {{ key: "stop_loss_first_dollar", label: "First-dollar override", count: RECORDS.filter(r => r.category === "stop_loss_first_dollar").length }},
    {{ key: "stop_loss_excess_only", label: "Excess-only add-on", count: RECORDS.filter(r => r.category === "stop_loss_excess_only").length }},
    {{ key: "stop_loss_to_per_diem", label: "Switch to daily rate", count: RECORDS.filter(r => r.category === "stop_loss_to_per_diem").length }},
    {{ key: "other_overrides", label: "Extra-day & implant rules", count: RECORDS.filter(r => !r.is_stop_loss).length }},
  ];

  let activeRule = "all";
  let shownLimit = 15;
  const openIds = new Set();

  function renderRulePills() {{
    pillsWrap.innerHTML = ruleOptions.map(o => `
      <button type="button" class="rule-pill${{o.key === activeRule ? " active" : ""}}" data-rule="${{o.key}}">
        ${{esc(o.label)}}<span class="pill-count">${{o.count}}</span>
      </button>
    `).join("");
    pillsWrap.querySelectorAll(".rule-pill").forEach(btn => {{
      btn.addEventListener("click", () => {{
        activeRule = btn.dataset.rule;
        shownLimit = 15;
        renderRulePills();
        renderLookup();
      }});
    }});
  }}

  function getFiltered() {{
    const q = searchInput.value.trim().toLowerCase();
    const st = stateSelect.value;
    const pr = procSelect.value;
    const py = payerSelect.value;

    let rows = RECORDS.filter(r => {{
      if (st && r.state !== st) return false;
      if (pr && r.procedure_group !== pr) return false;
      if (py && r.payer_group !== py) return false;
      if (activeRule === "stop_loss_all" && !r.is_stop_loss) return false;
      if (activeRule === "other_overrides" && r.is_stop_loss) return false;
      if (activeRule !== "all" && activeRule !== "stop_loss_all" && activeRule !== "other_overrides" && r.category !== activeRule) return false;
      if (q) {{
        const hay = `${{r.hospital}} ${{r.city}} ${{r.state}} ${{r.state_name}} ${{r.system}} ${{r.payer}} ${{r.procedure}} ${{r.code}} ${{r.rule_label}}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }}
      return true;
    }});

    const sortMode = sortSelect.value;
    if (sortMode === "delta") {{
      rows = rows.slice().sort((a, b) => b.delta - a.delta);
    }} else if (sortMode === "base_asc") {{
      rows = rows.slice().sort((a, b) => a.base - b.base);
    }} else if (sortMode === "hospital") {{
      rows = rows.slice().sort((a, b) => a.hospital.localeCompare(b.hospital));
    }}
    return rows;
  }}

  function renderLookup() {{
    const rows = getFiltered();
    const visible = rows.slice(0, shownLimit);
    statusEl.textContent = rows.length === 0
      ? "No matching contracts"
      : `Showing ${{visible.length}} of ${{rows.length}} matching ${{rows.length === 1 ? "contract" : "contracts"}}`;

    if (rows.length === 0) {{
      listEl.innerHTML = `<div class="empty-state">No contracts match those filters. <button type="button" class="btn btn-secondary" id="btn-reset-filters" style="margin-left:10px;padding:7px 14px;font-size:13.5px;">Reset filters</button></div>`;
      loadMoreEl.innerHTML = "";
      const resetBtn = document.getElementById("btn-reset-filters");
      if (resetBtn) {{
        resetBtn.addEventListener("click", () => {{
          searchInput.value = "";
          stateSelect.value = "";
          procSelect.value = "";
          payerSelect.value = "";
          activeRule = "all";
          shownLimit = 15;
          renderRulePills();
          renderLookup();
        }});
      }}
      return;
    }}

    listEl.innerHTML = visible.map(r => {{
      const isOpen = openIds.has(r.id);
      const locText = [r.city, r.state].filter(Boolean).join(", ");
      const ownTag = r.ownership && r.ownership !== "Unknown" ? ` · ${{r.ownership}}` : "";
      const medTag = r.corroborated && r.median_allowed ? ` · Past median paid: ${{fmtMoney(r.median_allowed)}}` : "";
      return `
        <div class="contract-item${{isOpen ? " open" : ""}}" data-id="${{r.id}}">
          <button type="button" class="contract-trigger" aria-expanded="${{isOpen ? "true" : "false"}}">
            <div>
              <div class="c-hosp">${{esc(r.hospital)}}</div>
              <div class="c-loc">${{esc(locText)}}${{esc(ownTag)}}</div>
            </div>
            <div>
              <div class="c-proc">${{esc(r.procedure)}}</div>
              <div class="c-payer">${{esc(r.payer)}}${{esc(medTag)}}</div>
            </div>
            <div class="c-price-col">
              <div class="c-base">${{fmtMoney(r.base)}} flat</div>
              <div class="c-rule-short">${{esc(r.rule_short)}}</div>
              <span class="c-badge${{r.is_stop_loss ? " stop-loss" : ""}}">${{esc(r.rule_label)}}</span>
            </div>
            <span class="c-plus" aria-hidden="true">${{isOpen ? "−" : "+"}}</span>
          </button>
          <div class="contract-detail">
            <div class="detail-inner">
              <p class="detail-summary">${{esc(r.summary)}}</p>
              <div class="detail-widget" data-widget-id="${{r.id}}"></div>
              <div class="detail-foot">
                <span>${{r.mrf_updated ? "File updated " + esc(r.mrf_updated) : ""}}</span>
                ${{r.mrf_url ? `<a href="${{esc(r.mrf_url)}}" target="_blank" rel="noopener noreferrer">Official price file ↗</a>` : ""}}
              </div>
            </div>
          </div>
        </div>
      `;
    }}).join("");

    // Wire expanders and lazily mount chart on open
    listEl.querySelectorAll(".contract-item").forEach(item => {{
      const id = Number(item.dataset.id);
      const rec = RECORDS.find(x => x.id === id);
      const btn = item.querySelector(".contract-trigger");
      const plus = item.querySelector(".c-plus");
      const widgetHost = item.querySelector(".detail-widget");

      function ensureMounted() {{
        if (!widgetHost.dataset.mounted) {{
          widgetHost.dataset.mounted = "1";
          mountInteractiveWidget(widgetHost, rec.cfg, {{
            compact: true,
            medianAllowed: rec.corroborated ? rec.median_allowed : null,
            verbatim: rec.verbatim,
            mrfField: rec.mrf_field,
          }});
        }}
      }}

      if (openIds.has(id)) ensureMounted();

      btn.addEventListener("click", () => {{
        const nowOpen = !item.classList.contains("open");
        item.classList.toggle("open", nowOpen);
        btn.setAttribute("aria-expanded", nowOpen ? "true" : "false");
        plus.textContent = nowOpen ? "−" : "+";
        if (nowOpen) {{
          openIds.add(id);
          ensureMounted();
        }} else {{
          openIds.delete(id);
        }}
      }});
    }});

    if (rows.length > visible.length) {{
      const rem = rows.length - visible.length;
      loadMoreEl.innerHTML = `<button type="button" class="btn btn-secondary" id="btn-load-more">Show more contracts (${{rem}} remaining)</button>`;
      document.getElementById("btn-load-more").addEventListener("click", () => {{
        shownLimit += 25;
        renderLookup();
      }});
    }} else {{
      loadMoreEl.innerHTML = "";
    }}
  }}

  searchInput.addEventListener("input", () => {{ shownLimit = 15; renderLookup(); }});
  stateSelect.addEventListener("change", () => {{ shownLimit = 15; renderLookup(); }});
  procSelect.addEventListener("change", () => {{ shownLimit = 15; renderLookup(); }});
  payerSelect.addEventListener("change", () => {{ shownLimit = 15; renderLookup(); }});
  sortSelect.addEventListener("change", () => {{ renderLookup(); }});

  renderRulePills();
  renderLookup();

  // ---------------- DOWNLOAD BUTTONS ----------------
  function triggerDownload(filename, content, mime) {{
    const blob = new Blob([content], {{ type: mime }});
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }}

  function csvCell(v) {{
    const s = v == null ? "" : String(v);
    if (/[",\\n\\r]/.test(s)) return '"' + s.replace(/"/g, '""') + '"';
    return s;
  }}

  document.getElementById("btn-dl-csv").addEventListener("click", () => {{
    const cols = [
      "id", "hospital", "city", "state", "system", "ownership",
      "payer", "plan", "code_type", "code", "procedure", "procedure_group",
      "category", "rule_label", "rule_short", "base", "compiled", "delta",
      "delta_pct", "threshold", "median_allowed", "reported_count",
      "mrf_field", "mrf_updated", "mrf_url", "summary", "verbatim"
    ];
    const lines = [cols.join(",")];
    RECORDS.forEach(r => {{
      lines.push(cols.map(c => csvCell(r[c])).join(","));
    }});
    triggerDownload("hospital_stop_loss_verified_contracts.csv", lines.join("\\n"), "text/csv;charset=utf-8");
  }});

  document.getElementById("btn-dl-json").addEventListener("click", () => {{
    triggerDownload(
      "hospital_stop_loss_verified_contracts.json",
      JSON.stringify(RECORDS, null, 2),
      "application/json;charset=utf-8"
    );
  }});

  document.getElementById("btn-dl-summary").addEventListener("click", () => {{
    triggerDownload(
      "hospital_stop_loss_national_summary.json",
      JSON.stringify(NATIONAL, null, 2),
      "application/json;charset=utf-8"
    );
  }});
}})();
</script>
</body>
</html>
"""

    out_path = SITE_DIR / "index.html"
    out_path.write_text(html_doc, encoding="utf-8")
    size_kb = out_path.stat().st_size / 1024
    print(f"Built {out_path} ({size_kb:.1f} KB) with {len(records)} verified contracts ({stop_loss_count} stop-loss).")


if __name__ == "__main__":
    main()
