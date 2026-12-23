"""Controlled failure / corruption injection for the test split (RRL 3-4).

Only rows with ``split == "test"`` are touched. Selection and type assignment
are deterministic (SHA-256 of seed + encounter_id), so reruns are identical.

Corruption types and the failure class each one represents:

  corruption_type          simulated_failure_class   what changes                              target share
  -----------------------  --------------------------  ---------------------------------------  -------------
  masked_encounter_class   processing                  encounter_class -> "unknown" (metadata  35%
                                                       lost in processing; ML must infer from
                                                       vitals / conditions, not a static rule)
  vital_dropout            storage_dependency         1-2 present vitals set to NULL (dep.      20%
                                                       fetch returned a partial record); chosen
                                                       only from rows that have >= 1 vital
  stale_timestamp          ingestion                  encounter_start moved 72-240 h earlier;  25%
                                                       record_age_hours grows (stale queue item)
  format_anomaly           invalid_format             payload JSON truncated at 60%            20%
                                                       (schema_valid=False; parser rejects it)

Quotas apply to the corrupted rows only. If too few test rows have vitals, the
vital_dropout shortfall is filled with masked_encounter_class rows.

Every corruption is reflected in the payload text, so payload_size_bytes and
schema_valid are recomputed from the corrupted payload.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pandas as pd

from pipeline.labeling import KNOWN_ENCOUNTER_CLASSES, VITAL_COLUMNS

CORRUPTION_TYPES: tuple[str, ...] = (
    "masked_encounter_class",
    "vital_dropout",
    "format_anomaly",
    "stale_timestamp",
)

# Target mix in percent (sums to 100). vital_dropout needs at least one vital;
# when it is not applicable the row falls back to stale_timestamp.
CORRUPTION_WEIGHTS: dict[str, int] = {
    "masked_encounter_class": 35,
    "vital_dropout": 20,
    "stale_timestamp": 25,
    "format_anomaly": 20,
}

FAILURE_CLASS: dict[str, str] = {
    "masked_encounter_class": "processing",
    "vital_dropout": "storage_dependency",
    "format_anomaly": "invalid_format",
    "stale_timestamp": "ingestion",
}

NO_CORRUPTION = "none"
NO_FAILURE = "none"


def _hash_int(*parts: Any) -> int:
    """Deterministic non-negative integer from the parts."""
    text = "|".join(str(p) for p in parts)
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:12], 16)


def _hash_hex(*parts: Any) -> str:
    text = "|".join(str(p) for p in parts)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _update_payload(payload_text: str, mutate) -> tuple[str, dict[str, Any] | None]:
    """Parse payload JSON, let mutate() edit the dict, return (text|original, dict)."""
    try:
        obj = json.loads(payload_text)
    except Exception:
        return payload_text, None
    if not isinstance(obj, dict):
        return payload_text, None
    mutate(obj)
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False), obj


def _clean_vital_count(row: dict[str, Any]) -> int:
    return sum(1 for v in VITAL_COLUMNS if pd.notna(row.get(v)))


def inject_failures(
    df: pd.DataFrame,
    *,
    fraction: float,
    seed: int,
    test_mask_col: str = "split",
    test_value: str = "test",
) -> pd.DataFrame:
    """Return a copy of ``df`` with failures injected into the test split.

    Required columns: encounter_id, split, encounter_class_observed,
    encounter_start_utc, payload_text, VITAL_COLUMNS, clean_expected_fields.
    Adds: is_corrupted, corruption_type, simulated_failure_class.
    """
    out = df.copy()
    out["is_corrupted"] = False
    out["corruption_type"] = NO_CORRUPTION
    out["simulated_failure_class"] = NO_FAILURE

    # --- 1. choose test rows and their corruption type --------------------
    test_ids = out.loc[out[test_mask_col] == test_value, "encounter_id"].astype(str).tolist()
    n_test = len(test_ids)
    if n_test == 0 or fraction <= 0:
        return out
    n_corr = min(n_test, max(1, int(round(n_test * fraction))))

    # Quotas per type from CORRUPTION_WEIGHTS; the remainder goes to the last type.
    total_w = sum(CORRUPTION_WEIGHTS[t] for t in CORRUPTION_TYPES)
    quotas: dict[str, int] = {}
    assigned = 0
    for t in CORRUPTION_TYPES:
        quotas[t] = int(round(n_corr * CORRUPTION_WEIGHTS[t] / total_w))
        assigned += quotas[t]
    quotas[CORRUPTION_TYPES[-1]] += n_corr - assigned

    # Rows eligible for vital_dropout need >= 1 vital sign; all rows for the rest.
    vital_counts = out[list(VITAL_COLUMNS)].apply(pd.to_numeric, errors="coerce").notna().sum(axis=1)
    has_vital = dict(zip(out["encounter_id"].astype(str), vital_counts.astype(int)))

    type_of: dict[str, str] = {}
    for t in CORRUPTION_TYPES:
        pool = [eid for eid in test_ids if eid not in type_of and (t != "vital_dropout" or has_vital.get(eid, 0) > 0)]
        pool.sort(key=lambda eid: _hash_hex("noise-select", seed, t, eid))
        for eid in pool[: quotas[t]]:
            type_of[eid] = t
    # Shortfall (e.g. not enough vital-bearing rows) -> fill from any remaining rows.
    if len(type_of) < n_corr:
        rest = [eid for eid in test_ids if eid not in type_of]
        rest.sort(key=lambda eid: _hash_hex("noise-select-fill", seed, eid))
        for eid in rest[: n_corr - len(type_of)]:
            type_of[eid] = CORRUPTION_TYPES[0]

    # --- 2. apply the corruption to each chosen row ------------------------
    mask = out["encounter_id"].astype(str).isin(set(type_of))
    idxs = out.index[mask].tolist()
    for order, idx in enumerate(sorted(idxs, key=lambda i: str(out.at[i, "encounter_id"]))):
        row = out.loc[idx]
        eid = str(row["encounter_id"])
        ctype = type_of[eid]

        payload_text = str(row.get("payload_text") or "")
        payload_size_before = len(payload_text.encode("utf-8"))

        if ctype == "masked_encounter_class":
            out.at[idx, "encounter_class_observed"] = "unknown"

            def _mut(obj, _eid=eid):
                obj["encounter_class"] = None
                obj.setdefault("_fault", {})["masked_fields"] = ["encounter_class"]

            new_text, _ = _update_payload(payload_text, _mut)
            out.at[idx, "payload_text"] = new_text

        elif ctype == "vital_dropout":
            present = [v for v in VITAL_COLUMNS if pd.notna(row.get(v))]
            # Drop 1, or 2 when at least 2 are present; which ones is deterministic.
            k = 1 if len(present) == 1 else 1 + (_hash_int("drop-n", seed, eid) % 2)
            k = min(k, len(present))
            ordered = sorted(present, key=lambda v: _hash_hex("drop-which", seed, eid, v))
            dropped = ordered[:k]
            for v in dropped:
                out.at[idx, v] = float("nan")

            def _mut(obj, _dropped=dropped):
                vit = obj.get("vitals")
                if isinstance(vit, dict):
                    for v in _dropped:
                        vit[v] = None
                obj.setdefault("_fault", {})["dropped_vitals"] = list(_dropped)

            new_text, _ = _update_payload(payload_text, _mut)
            out.at[idx, "payload_text"] = new_text

        elif ctype == "format_anomaly":
            # Truncate the JSON payload -> parser rejects it (schema_valid=False).
            cut = max(1, int(len(payload_text) * 0.6))
            out.at[idx, "payload_text"] = payload_text[:cut]

        elif ctype == "stale_timestamp":
            shift_h = 72 + (_hash_int("stale-hours", seed, eid) % (240 - 72 + 1))
            old_start = out.at[idx, "encounter_start_utc"]
            if pd.notna(old_start):
                new_start = pd.Timestamp(old_start) - pd.Timedelta(hours=int(shift_h))
                out.at[idx, "encounter_start_utc"] = new_start
                iso = new_start.strftime("%Y-%m-%dT%H:%M:%SZ")

                def _mut(obj, _iso=iso, _shift=int(shift_h)):
                    obj["encounter_start_utc"] = _iso
                    obj.setdefault("_fault", {})["stale_shift_hours"] = _shift

                new_text, _ = _update_payload(payload_text, _mut)
                out.at[idx, "payload_text"] = new_text

        out.at[idx, "is_corrupted"] = True
        out.at[idx, "corruption_type"] = ctype
        out.at[idx, "simulated_failure_class"] = FAILURE_CLASS[ctype]

    return out


def completeness(
    encounter_class_observed: Any,
    vitals: dict[str, Any],
    clean_expected_fields: int,
) -> float:
    """completeness_ratio = observed core fields / core fields present before noise.

    Core fields (7): encounter_class + heart_rate, systolic_bp, diastolic_bp,
    respiratory_rate, spo2, temperature. "unknown"/missing class counts as absent.
    Clean rows therefore always have 1.0; corrupted rows lose 1 field (masked
    class) or 1-2 vitals (vital dropout).
    """
    ec = str(encounter_class_observed or "").strip().lower()
    present = 1 if ec in KNOWN_ENCOUNTER_CLASSES else 0
    present += sum(1 for v in VITAL_COLUMNS if vitals.get(v) is not None and vitals.get(v) == vitals.get(v))
    if clean_expected_fields <= 0:
        return 0.0
    return round(min(present, clean_expected_fields) / clean_expected_fields, 4)
