"""The 8 core Lane A demo scenarios as local inputs.

Inputs only. Every scenario runs through the real handlers in
``aws.lane_a.runner.run_pipeline`` with in-memory adapters.
"""

from __future__ import annotations

import csv
import io
import json
from typing import Any

BUCKET = "lane-a-demo-bucket"


def csv_body(rows: list[dict[str, Any]]) -> bytes:
    fieldnames: list[str] = []
    for row in rows:
        for key in row:
            if key not in fieldnames:
                fieldnames.append(key)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: row.get(key, "") for key in fieldnames})
    return buf.getvalue().encode("utf-8")


EMERGENCY_ROWS = [
    {
        "encounter_id": "enc-1",
        "patient_id": "pat-1",
        "encounter_start_utc": "2026-01-02T10:30:00Z",
        "encounter_class_observed": "emergency",
        "heart_rate": "140",
        "spo2": "88",
        "FIRST": "Jane",
        "LAST": "Doe",
    },
    {
        "encounter_id": "enc-2",
        "patient_id": "pat-2",
        "encounter_start_utc": "2026-01-02T11:00:00Z",
        "encounter_class_observed": "emergency",
        "heart_rate": "88",
        "spo2": "98",
        "FIRST": "John",
        "LAST": "Smith",
    },
]

ROUTINE_ROWS = [
    {
        "encounter_id": "enc-r1",
        "patient_id": "pat-r1",
        "encounter_start_utc": "2026-01-04T08:00:00Z",
        "encounter_class_observed": "outpatient",
        "heart_rate": "72",
        "spo2": "98",
    },
    {
        "encounter_id": "enc-r2",
        "patient_id": "pat-r2",
        "encounter_start_utc": "2026-01-04T09:00:00Z",
        "encounter_class_observed": "wellness",
        "heart_rate": "68",
        "spo2": "99",
    },
]

RESEARCH_ROWS = [
    {
        "encounter_id": "enc-res1",
        "patient_id": "pat-res1",
        "encounter_start_utc": "2026-01-03T09:15:00Z",
        "encounter_class_observed": "ambulatory",
        "heart_rate": "70",
        "spo2": "98",
        "FIRST": "Alice",
        "LAST": "Brown",
        "BIRTHDATE": "1980-05-10",
        "GENDER": "F",
        "SSN": "123-45-6789",
    },
    {
        "encounter_id": "enc-res2",
        "patient_id": "pat-res2",
        "encounter_start_utc": "2026-01-03T10:45:00Z",
        "encounter_class_observed": "outpatient",
        "heart_rate": "76",
        "spo2": "99",
        "FIRST": "Bob",
        "LAST": "Green",
        "BIRTHDATE": "1992-02-20",
        "GENDER": "M",
    },
]


def scenario_definitions() -> list[dict[str, Any]]:
    """Return the 8 Lane A scenarios: name, description, key, pipeline_type, body."""
    return [
        {
            "name": "valid_emergency",
            "description": "Valid emergency batch (P0, PHI kept internal)",
            "key": "input/emergency_batch.csv",
            "pipeline_type": "emergency",
            "body": csv_body(EMERGENCY_ROWS),
        },
        {
            "name": "valid_routine",
            "description": "Valid routine batch (JSON input, P2)",
            "key": "input/routine_batch.json",
            "pipeline_type": "routine",
            "body": json.dumps(ROUTINE_ROWS).encode("utf-8"),
        },
        {
            "name": "valid_research",
            "description": "Valid research batch (de-identified)",
            "key": "input/research_batch.csv",
            "pipeline_type": "research",
            "body": csv_body(RESEARCH_ROWS),
        },
        {
            "name": "missing_patient_id",
            "description": "Missing patient_id (quarantined)",
            "key": "input/batch.csv",
            "pipeline_type": "emergency",
            "body": csv_body(
                [
                    {
                        "encounter_id": "enc-1",
                        "patient_id": "",
                        "encounter_start_utc": "2026-01-02T10:30:00Z",
                        "encounter_class_observed": "emergency",
                    }
                ]
            ),
        },
        {
            "name": "unknown_pipeline_type",
            "description": "Unknown pipeline_type (quarantined)",
            "key": "input/batch.csv",
            "pipeline_type": "experimental",
            "body": csv_body(ROUTINE_ROWS),
        },
        {
            "name": "bad_date_format",
            "description": "Bad date format (quarantined)",
            "key": "input/batch.csv",
            "pipeline_type": "emergency",
            "body": csv_body(
                [
                    {
                        "encounter_id": "enc-1",
                        "patient_id": "pat-1",
                        "encounter_start_utc": "15/01/2026",
                        "encounter_class_observed": "emergency",
                    }
                ]
            ),
        },
        {
            "name": "duplicate_record",
            "description": "Duplicate record (first kept, later row quarantined)",
            "key": "input/batch.csv",
            "pipeline_type": "emergency",
            "body": csv_body(
                [
                    {
                        "encounter_id": "enc-dup",
                        "patient_id": "pat-dup",
                        "encounter_start_utc": "2026-01-05T10:00:00Z",
                        "encounter_class_observed": "emergency",
                    },
                    {
                        "encounter_id": "enc-dup",
                        "patient_id": "pat-dup",
                        "encounter_start_utc": "2026-01-05T10:00:00Z",
                        "encounter_class_observed": "emergency",
                    },
                ]
            ),
        },
        {
            "name": "empty_file",
            "description": "Empty file (fails at ingest)",
            "key": "input/empty.csv",
            "pipeline_type": "emergency",
            "body": b"",
        },
    ]
