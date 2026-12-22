"""Deterministic ground-truth rules: urgency tier, vital abnormality, PHI count.

All thresholds live here so the Word spec, the review slides and the code
cannot drift apart. See README.md section "Labeling rules" for the same tables.

PRIORITY / TIE-BREAKING (first matching rule wins, evaluated top to bottom):
  P0 Critical
    1. encounter class in {emergency, inpatient}
    2. any CRITICAL vital (score == 1.0, value at/over the critical bound)
    3. any critical condition keyword in REASONDESCRIPTION or linked conditions
  P1 Urgent
    4. encounter class in {urgentcare, snf, hospice}
    5. any ABNORMAL vital (0 < score < 1.0)
    6. any urgent condition keyword
  P2 Routine / Research
    7. everything else (ambulatory, outpatient, wellness, virtual, ...)

Missing values never trigger a rule. A record can match several rules of the
same tier; the reason string records all matched rules for that tier.
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Any, Mapping, Sequence

# --------------------------------------------------------------------------- #
# 1. Encounter classes
# --------------------------------------------------------------------------- #
P0_ENCOUNTER_CLASSES = frozenset({"emergency", "inpatient"})
P1_ENCOUNTER_CLASSES = frozenset({"urgentcare", "snf", "hospice"})
# ambulatory, outpatient, wellness, virtual -> P2 unless a vital/condition rule fires
KNOWN_ENCOUNTER_CLASSES = frozenset(
    {
        "ambulatory",
        "wellness",
        "outpatient",
        "emergency",
        "urgentcare",
        "inpatient",
        "hospice",
        "snf",
        "virtual",
        "home",
        "other",
    }
)

URGENCY_ID = {"P0": 0, "P1": 1, "P2": 2}

# --------------------------------------------------------------------------- #
# 2. Vital signs: LOINC code -> canonical column, reference ranges
#    lo/hi        = normal range (inclusive)
#    crit_lo/hi   = critical bounds (value <= crit_lo or >= crit_hi -> P0)
#    score        = distance outside normal range / distance from normal to
#                   critical bound, clipped to [0, 1]
# --------------------------------------------------------------------------- #
VITAL_SPECS: dict[str, dict[str, Any]] = {
    "heart_rate": {
        "lo": 50.0, "hi": 100.0, "crit_lo": 40.0, "crit_hi": 130.0, "unit": "/min", "codes": ("8867-4",),
    },
    "systolic_bp": {
        "lo": 90.0, "hi": 140.0, "crit_lo": 70.0, "crit_hi": 180.0, "unit": "mmHg", "codes": ("8480-6",),
    },
    "diastolic_bp": {
        "lo": 60.0, "hi": 90.0, "crit_lo": 40.0, "crit_hi": 120.0, "unit": "mmHg", "codes": ("8462-4",),
    },
    "respiratory_rate": {
        "lo": 12.0, "hi": 20.0, "crit_lo": 8.0, "crit_hi": 30.0, "unit": "/min", "codes": ("9279-1",),
    },
    "spo2": {
        "lo": 95.0, "hi": 100.0, "crit_lo": 90.0, "crit_hi": 110.0, "unit": "%", "codes": ("2708-6", "59408-5"),
    },
    "temperature": {
        "lo": 36.1, "hi": 38.0, "crit_lo": 35.0, "crit_hi": 40.0, "unit": "Cel", "codes": ("8310-5",),
    },
}
VITAL_COLUMNS: tuple[str, ...] = tuple(VITAL_SPECS.keys())

# LOINC code -> canonical vital column
VITAL_CODE_TO_COLUMN: dict[str, str] = {
    code: name for name, spec in VITAL_SPECS.items() for code in spec["codes"]
}

# --------------------------------------------------------------------------- #
# 3. Condition keyword lists (lowercase substring match on condition text)
#    Order matters: first keyword in the tuple that matches is reported.
# --------------------------------------------------------------------------- #
CRITICAL_CONDITION_KEYWORDS: tuple[str, ...] = (
    "myocardial infarction",
    "heart attack",
    "cardiac arrest",
    "ventricular fibrillation",
    "septic shock",
    "sepsis",
    "cerebrovascular accident",
    "stroke",
    "intracranial hemorrhage",
    "subarachnoid hemorrhage",
    "cerebral hemorrhage",
    "pulmonary embolism",
    "respiratory failure",
    "acute respiratory distress",
    "anaphylaxis",
    "unstable angina",
    "aortic dissection",
    "cardiac tamponade",
    "diabetic ketoacidosis",
    "status epilepticus",
    "acute renal failure",
    "acute kidney injury",
    "pneumothorax",
    "traumatic brain injury",
    "spinal cord injury",
    "third degree burn",
    "appendicitis",
    "ectopic pregnancy",
    "placental abruption",
    "eclampsia",
    "meningitis",
    "encephalitis",
    "overdose",
    "poisoning",
    "gunshot wound",
    "stab wound",
    "exsanguination",
    "hemorrhage",
    "coma",
)

URGENT_CONDITION_KEYWORDS: tuple[str, ...] = (
    "fracture",
    "sprain",
    "strain",
    "dislocation",
    "concussion",
    "laceration",
    "burn",
    "asthma",
    "pneumonia",
    "acute bronchitis",
    "urinary tract infection",
    "calculus of kidney",
    "kidney stone",
    "renal colic",
    "cellulitis",
    "abscess",
    "seizure",
    "syncope",
    "chest pain",
    "abdominal pain",
    "deep vein thrombosis",
    "atrial fibrillation",
    "heart failure",
    "copd exacerbation",
    "hyperglycemia",
    "hypoglycemia",
    "dehydration",
    "influenza",
    "covid",
    "otitis media",
    "gastroenteritis",
    "vomiting",
    "fever",
    "anemia",
    "hypotension",
    "hyponatremia",
    "hyperkalemia",
    "hypokalemia",
    "transient ischemic attack",
    "angina",
    "pericarditis",
    "pleurisy",
)


# --------------------------------------------------------------------------- #
# 4. Vital abnormality scoring
# --------------------------------------------------------------------------- #
def vital_status(name: str, value: float | None) -> tuple[float, str]:
    """Return (score in [0,1], severity) for one vital value.

    severity: "normal" (score 0), "abnormal" (0 < score < 1),
              "critical" (score == 1.0, value at or past the critical bound).
    """
    if value is None or value != value:  # None or NaN
        return 0.0, "missing"
    spec = VITAL_SPECS[name]
    lo, hi, crit_lo, crit_hi = spec["lo"], spec["hi"], spec["crit_lo"], spec["crit_hi"]
    score = 0.0
    if value > hi:
        score = (value - hi) / (crit_hi - hi) if crit_hi > hi else 1.0
    elif value < lo:
        score = (lo - value) / (lo - crit_lo) if lo > crit_lo else 1.0
    score = float(min(max(score, 0.0), 1.0))
    if score >= 1.0:
        return 1.0, "critical"
    if score > 0.0:
        return score, "abnormal"
    return 0.0, "normal"


def summarize_vitals(vitals: Mapping[str, float | None]) -> dict[str, Any]:
    """Aggregate vital scores for one record.

    vital_abnormality_score = max score over the observed vitals (0..1)
    vital_abnormality_sum   = sum of scores (captures multi-vital abnormality)
    """
    scores: dict[str, float] = {}
    severities: dict[str, str] = {}
    for name in VITAL_COLUMNS:
        s, sev = vital_status(name, vitals.get(name))
        scores[name] = s
        severities[name] = sev
    abnormal = [n for n, sev in severities.items() if sev in ("abnormal", "critical")]
    critical = [n for n, sev in severities.items() if sev == "critical"]
    return {
        "vital_abnormality_score": round(max(scores.values()) if scores else 0.0, 4),
        "vital_abnormality_sum": round(sum(scores.values()), 4),
        "abnormal_vital_count": len(abnormal),
        "critical_vital_count": len(critical),
        "abnormal_vitals": abnormal,
        "critical_vitals": critical,
        "critical": len(critical) > 0,
        "abnormal": len(abnormal) > 0,
    }


def _first_keyword(text: str, keywords: Sequence[str]) -> str | None:
    """First keyword (in tuple order) that is a substring of lowercased text."""
    if not text:
        return None
    low = text.lower()
    for kw in keywords:
        if kw in low:
            return kw
    return None


# --------------------------------------------------------------------------- #
# 5. Urgency classification
# --------------------------------------------------------------------------- #
def classify_urgency(
    encounter_class: str | None,
    vitals: Mapping[str, float | None],
    condition_text: str = "",
) -> tuple[str, str]:
    """Return (tier, reason) where tier is P0 / P1 / P2.

    ``condition_text`` should contain REASONDESCRIPTION plus every condition
    DESCRIPTION linked to the encounter (any case, any separator).
    """
    ec = (encounter_class or "").strip().lower()
    vs = summarize_vitals(vitals)
    ctext = condition_text or ""

    # --- P0 ---------------------------------------------------------------
    if ec in P0_ENCOUNTER_CLASSES:
        return "P0", f"encounter_class:{ec}"
    if vs["critical"]:
        return "P0", "critical_vital:" + ",".join(vs["critical_vitals"])
    kw = _first_keyword(ctext, CRITICAL_CONDITION_KEYWORDS)
    if kw:
        return "P0", f"critical_condition:{kw}"

    # --- P1 ---------------------------------------------------------------
    if ec in P1_ENCOUNTER_CLASSES:
        return "P1", f"encounter_class:{ec}"
    if vs["abnormal"]:
        return "P1", "abnormal_vital:" + ",".join(vs["abnormal_vitals"])
    kw = _first_keyword(ctext, URGENT_CONDITION_KEYWORDS)
    if kw:
        return "P1", f"urgent_condition:{kw}"

    # --- P2 ---------------------------------------------------------------
    return "P2", "routine"


# --------------------------------------------------------------------------- #
# 6. Sensitivity labels / PHI counting / de-identification helpers
# --------------------------------------------------------------------------- #
# Direct identifiers (HIPAA Safe Harbor category): unique to the person.
DIRECT_IDENTIFIER_FIELDS: tuple[str, ...] = (
    "SSN",
    "DRIVERS",
    "PASSPORT",
    "FIRST",
    "MIDDLE",
    "LAST",
    "MAIDEN",
    "PREFIX",
    "SUFFIX",
    "ADDRESS",
    "ZIP",
    "LAT",
    "LON",
    "BIRTHDATE",
    "DEATHDATE",
)
# Quasi-identifiers: can re-identify when combined.
QUASI_IDENTIFIER_FIELDS: tuple[str, ...] = (
    "CITY",
    "STATE",
    "COUNTY",
    "FIPS",
    "RACE",
    "ETHNICITY",
    "GENDER",
    "BIRTHPLACE",
    "MARITAL",
    "INCOME",
    "HEALTHCARE_EXPENSES",
    "HEALTHCARE_COVERAGE",
)
# Synthea survey observations that contain free-text PHI (e.g. home address).
FREE_TEXT_PHI_OBSERVATIONS: frozenset[str] = frozenset(
    {"Address", "Patient phone number", "Phone number"}
)
# Patient columns copied into the clinical payload / demographic block.
PATIENT_PAYLOAD_FIELDS: tuple[str, ...] = DIRECT_IDENTIFIER_FIELDS + QUASI_IDENTIFIER_FIELDS

# Deterministic salt for synthetic de-identification. CHANGE for real PHI.
DEFAULT_DEID_SALT = "HC-RECOVERY-SYNTHEA-DEID-v1"


def _present(value: Any) -> bool:
    """True when a value is not null/empty string."""
    if value is None:
        return False
    try:
        if value != value:  # NaN / NaT
            return False
    except Exception:
        pass
    return str(value).strip() != ""


def count_phi_fields(patient_row: Mapping[str, Any], free_text_phi_types: int = 0) -> int:
    """phi_field_count = present direct identifiers + present quasi-identifiers
    + distinct free-text PHI fields (e.g. an 'Address' survey observation).

    Free-text PHI is counted per distinct field type, not per row, so repeated
    annual wellness surveys do not inflate the count."""
    n = sum(1 for f in DIRECT_IDENTIFIER_FIELDS if _present(patient_row.get(f)))
    n += sum(1 for f in QUASI_IDENTIFIER_FIELDS if _present(patient_row.get(f)))
    return int(n + max(int(free_text_phi_types), 0))


def sensitivity_label(phi_field_count: int) -> str:
    """PHI when any identifier/quasi-identifier is present, else De-identified."""
    return "PHI" if phi_field_count > 0 else "De-identified"


def hash_key(salt: str, value: str) -> str:
    """Deterministic keyed hash (HMAC-SHA256, first 16 hex chars) for keys."""
    return hmac.new(salt.encode("utf-8"), str(value).encode("utf-8"), hashlib.sha256).hexdigest()[:16]


def age_band(age_years: float | None) -> str:
    """Coarse age band (HIPAA-style) used in the de-identified subset."""
    if age_years is None or age_years != age_years:
        return "unknown"
    a = int(age_years)
    if a < 18:
        return "0-17"
    if a < 35:
        return "18-34"
    if a < 50:
        return "35-49"
    if a < 65:
        return "50-64"
    if a < 80:
        return "65-79"
    return "80+"
