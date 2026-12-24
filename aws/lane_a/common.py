"""Shared helpers and local adapters for the Lane A AWS pipeline.

Lane A runs as four AWS Lambdas behind a Step Functions state machine:

    Ingest -> Validate -> Process -> Store

Every handler uses the helpers in this module. Tests inject the in-memory S3
and DynamoDB adapters, so every handler runs with no AWS credentials. The AWS
adapters use boto3, which is imported only when the default adapters are built
inside AWS Lambda.

Rules shared with Phase 1 and Phase 2 live in ``pipeline.labeling``. This
module calls those rules. It does not copy them.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import secrets
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Sequence

from pipeline.labeling import (
    DEFAULT_DEID_SALT,
    URGENCY_ID,
    VITAL_COLUMNS,
    age_band,
    classify_urgency,
    count_phi_fields,
    hash_key,
    sensitivity_label,
    summarize_vitals,
)

# --------------------------------------------------------------------------- #
# 1. Constants
# --------------------------------------------------------------------------- #
ALLOWED_PIPELINE_TYPES: tuple[str, ...] = ("emergency", "routine", "research")

REQUIRED_FIELDS: tuple[str, ...] = (
    "encounter_id",
    "patient_id",
    "encounter_start_utc",
    "encounter_class_observed",
)

PREFIX_INPUT = "input/"
PREFIX_PROCESSED = "processed/"
PREFIX_INVALID = "invalid/"
PREFIX_BACKUP = "backup/"
PREFIX_STAGING = "processed/_staging/"

# Execution-state fields stored in DynamoDB.
STATE_FIELDS: tuple[str, ...] = (
    "execution_id",
    "stage",
    "status",
    "record_count",
    "valid_count",
    "invalid_count",
    "failure_category",
    "checksum",
    "updated_at",
)

STATUS_INGESTED = "INGESTED"
STATUS_VALID = "VALID"
STATUS_INVALID = "INVALID"
STATUS_PROCESSED = "PROCESSED"
STATUS_COMPLETED = "COMPLETED"
STATUS_FAILED = "FAILED"


# --------------------------------------------------------------------------- #
# 2. Structured JSON logger
# --------------------------------------------------------------------------- #
def utc_now_iso() -> str:
    """Current UTC time with millisecond precision and Z suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def new_id(prefix: str) -> str:
    """Sortable unique id: <prefix>-YYYYMMDDTHHMMSSZ-<8 hex chars>."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{prefix}-{stamp}-{secrets.token_hex(4)}"


def log_json(level: str, event: str, **fields: Any) -> dict[str, Any]:
    """Write one structured JSON log line to stdout and return the record.

    Log only ids, keys, counts and status values. Never log record payloads,
    because payloads can hold PHI.
    """
    record: dict[str, Any] = {
        "timestamp_utc": utc_now_iso(),
        "level": level.upper(),
        "event": event,
    }
    record.update({k: v for k, v in fields.items() if v is not None})
    print(json.dumps(record, sort_keys=True, default=str))
    return record


# --------------------------------------------------------------------------- #
# 3. Errors (exception class names are visible to Step Functions as Error names)
# --------------------------------------------------------------------------- #
class LaneAError(Exception):
    """Base error for expected Lane A failures."""

    failure_category = "LANE_A_ERROR"

    def __init__(self, message: str = "", *, failure_category: str | None = None):
        super().__init__(message or self.failure_category)
        if failure_category:
            self.failure_category = failure_category


class EmptyFileError(LaneAError):
    failure_category = "EMPTY_FILE"


class InvalidHeaderError(LaneAError):
    failure_category = "INVALID_HEADER"


class InvalidPayloadError(LaneAError):
    failure_category = "INVALID_SCHEMA"


class UnsupportedFormatError(LaneAError):
    failure_category = "UNSUPPORTED_FORMAT"


class InputObjectNotFoundError(LaneAError):
    failure_category = "INPUT_NOT_FOUND"


class InvalidInputKeyError(LaneAError):
    failure_category = "INVALID_INPUT_KEY"


class MissingStagingObjectError(LaneAError):
    failure_category = "STAGING_NOT_FOUND"


# --------------------------------------------------------------------------- #
# 4. Checksum and record-count helpers
# --------------------------------------------------------------------------- #
def sha256_bytes(data: bytes) -> str:
    """SHA-256 hex digest of one bytes object."""
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    """SHA-256 hex digest of UTF-8 text."""
    return sha256_bytes(text.encode("utf-8"))


def record_count(records: Sequence[Mapping[str, Any]]) -> int:
    """Number of records in one batch."""
    return len(records)


def json_bytes(obj: Any) -> bytes:
    """Canonical compact JSON bytes (stable checksum for equal content)."""
    text = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return text.encode("utf-8")


def csv_bytes(fieldnames: Sequence[str], rows: Iterable[Mapping[str, Any]]) -> bytes:
    """CSV bytes with a header row and deterministic line endings."""
    buf = io.StringIO()
    names = list(fieldnames)
    writer = csv.DictWriter(buf, fieldnames=names, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({name: ("" if row.get(name) is None else row.get(name)) for name in names})
    return buf.getvalue().encode("utf-8")


# --------------------------------------------------------------------------- #
# 5. Input parsing and validation
# --------------------------------------------------------------------------- #
_ISO_DATE_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$"
)


def normalize_pipeline_type(value: Any) -> str:
    """Lowercase and strip the pipeline type."""
    return str(value or "").strip().lower()


def is_blank(value: Any) -> bool:
    """True for None, NaN or an empty/whitespace string."""
    if value is None:
        return True
    try:
        if value != value:  # NaN / NaT
            return True
    except Exception:
        pass
    return str(value).strip() == ""


def is_valid_iso_datetime(value: Any) -> bool:
    """True when value is an ISO date or ISO timestamp."""
    if is_blank(value):
        return False
    text = str(value).strip()
    if not _ISO_DATE_RE.match(text):
        return False
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def normalize_iso_datetime(value: Any) -> str:
    """Convert an ISO date/timestamp to UTC text: YYYY-MM-DDTHH:MM:SSZ."""
    text = str(value).strip()
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def detect_format(key: str) -> str:
    """Input format from the object key extension: csv or json."""
    low = str(key or "").lower()
    if low.endswith(".csv"):
        return "csv"
    if low.endswith(".json"):
        return "json"
    raise UnsupportedFormatError(f"Unsupported input format for key: {key}")


def parse_records(fmt: str, body: bytes) -> tuple[list[str], list[dict[str, Any]]]:
    """Parse CSV or JSON object bytes into (headers, records).

    CSV: first row is the header, each following row is one record.
    JSON: a list of objects, or {"records": [...]}.
    """
    try:
        text = body.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InvalidPayloadError(f"Input is not valid UTF-8: {exc}") from None
    if not text.strip():
        raise EmptyFileError("Input object is empty")

    if fmt == "csv":
        reader = csv.DictReader(io.StringIO(text))
        headers = [str(h).strip() for h in (reader.fieldnames or [])]
        if not headers or all(h == "" for h in headers):
            raise InvalidPayloadError("CSV header row is missing")
        records: list[dict[str, Any]] = []
        for row in reader:
            if row is None:
                continue
            records.append({k: v for k, v in row.items() if k is not None})
        if not records:
            raise EmptyFileError("CSV file has a header but no data rows")
        return headers, records

    if fmt == "json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise InvalidPayloadError(f"Invalid JSON: {exc}") from None
        if isinstance(data, dict) and "records" in data:
            data = data["records"]
        if not isinstance(data, list):
            raise InvalidPayloadError("JSON input must be a list of records or {'records': [...]}")
        records = []
        headers_seen: list[str] = []
        for item in data:
            if not isinstance(item, dict):
                raise InvalidPayloadError("Each JSON record must be an object")
            records.append(dict(item))
            for key in item:
                if key not in headers_seen:
                    headers_seen.append(str(key))
        if not records:
            raise EmptyFileError("JSON record list is empty")
        return headers_seen, records

    raise UnsupportedFormatError(f"Unsupported format: {fmt}")


def missing_required_columns(headers: Sequence[str]) -> list[str]:
    """Required schema fields that are absent from the header."""
    present = {str(h).strip() for h in headers}
    return [field for field in REQUIRED_FIELDS if field not in present]


def _validate_one(record: Mapping[str, Any], seen: set[tuple[str, str]]) -> str:
    """Return the failure reason for one record, or '' when valid."""
    if is_blank(record.get("patient_id")):
        return "MISSING_PATIENT_ID"
    if is_blank(record.get("encounter_id")):
        return "MISSING_REQUIRED_FIELD"
    if not is_valid_iso_datetime(record.get("encounter_start_utc")):
        return "INVALID_DATE_FORMAT"
    key = (str(record.get("patient_id")).strip(), str(record.get("encounter_id")).strip())
    if key in seen:
        return "DUPLICATE_RECORD"
    seen.add(key)
    return ""


def evaluate_records(
    headers: Sequence[str], records: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Apply the Lane A record rules to a parsed batch.

    Duplicate rule: the first row for (patient_id, encounter_id) is kept. Every
    later row with the same pair is flagged DUPLICATE_RECORD.
    """
    missing_cols = missing_required_columns(headers)
    if missing_cols:
        category = "MISSING_PATIENT_ID" if "patient_id" in missing_cols else "INVALID_SCHEMA"
        invalid = [
            {"row_number": i, "record": dict(rec), "failure_reason": category}
            for i, rec in enumerate(records, 1)
        ]
        return {
            "valid_records": [],
            "invalid_rows": invalid,
            "record_count": len(records),
            "valid_count": 0,
            "invalid_count": len(records),
            "failure_category": category,
            "failure_reasons": {category: len(records)},
        }

    valid: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []
    reason_counts: dict[str, int] = {}
    seen: set[tuple[str, str]] = set()
    for idx, record in enumerate(records, 1):
        reason = _validate_one(record, seen)
        if reason:
            invalid.append({"row_number": idx, "record": dict(record), "failure_reason": reason})
            reason_counts[reason] = reason_counts.get(reason, 0) + 1
        else:
            valid.append(dict(record))

    return {
        "valid_records": valid,
        "invalid_rows": invalid,
        "record_count": len(records),
        "valid_count": len(valid),
        "invalid_count": len(invalid),
        "failure_category": invalid[0]["failure_reason"] if invalid else "",
        "failure_reasons": reason_counts,
    }


def rejected_rows_bytes(
    fmt: str, headers: Sequence[str], invalid_rows: Sequence[Mapping[str, Any]]
) -> bytes:
    """Serialize rejected rows, with failure_reason and row_number columns."""
    rows: list[dict[str, Any]] = []
    for item in invalid_rows:
        row = dict(item["record"])
        row["failure_reason"] = item["failure_reason"]
        row["row_number"] = item["row_number"]
        rows.append(row)
    if fmt == "csv":
        fieldnames = list(headers) + ["failure_reason", "row_number"]
        return csv_bytes(fieldnames, rows)
    return json_bytes(rows)


# --------------------------------------------------------------------------- #
# 6. S3 and DynamoDB adapters (in-memory for pytest, boto3 for Lambda)
# --------------------------------------------------------------------------- #
class InMemoryS3:
    """In-memory S3 stand-in for local tests. No AWS credentials needed."""

    def __init__(self, objects: Mapping[tuple[str, str], bytes] | None = None):
        self.objects: dict[tuple[str, str], bytes] = dict(objects or {})
        self.metadata: dict[tuple[str, str], dict[str, str]] = {}

    def put_object(
        self, bucket: str, key: str, body: bytes | str, metadata: Mapping[str, Any] | None = None
    ) -> None:
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.objects[(bucket, key)] = bytes(body)
        self.metadata[(bucket, key)] = {str(k): str(v) for k, v in (metadata or {}).items()}

    def get_object(self, bucket: str, key: str) -> bytes:
        try:
            return self.objects[(bucket, key)]
        except KeyError:
            raise KeyError(f"s3://{bucket}/{key}") from None

    def exists(self, bucket: str, key: str) -> bool:
        return (bucket, key) in self.objects

    def delete_object(self, bucket: str, key: str) -> None:
        self.objects.pop((bucket, key), None)
        self.metadata.pop((bucket, key), None)

    def list_objects(self, bucket: str, prefix: str = "") -> list[str]:
        return sorted(k for (b, k) in self.objects if b == bucket and k.startswith(prefix))


class S3Storage:
    """Thin boto3 S3 adapter used in AWS Lambda."""

    def __init__(self, client: Any = None):
        if client is None:
            import boto3  # imported only when AWS adapters are used

            client = boto3.client("s3")
        self.client = client

    def put_object(
        self, bucket: str, key: str, body: bytes | str, metadata: Mapping[str, Any] | None = None
    ) -> None:
        if isinstance(body, str):
            body = body.encode("utf-8")
        kwargs: dict[str, Any] = {
            "Bucket": bucket,
            "Key": key,
            "Body": body,
            "ServerSideEncryption": "AES256",
        }
        if metadata:
            kwargs["Metadata"] = {str(k): str(v) for k, v in metadata.items()}
        self.client.put_object(**kwargs)

    def get_object(self, bucket: str, key: str) -> bytes:
        try:
            return self.client.get_object(Bucket=bucket, Key=key)["Body"].read()
        except Exception as exc:  # pragma: no cover - requires AWS
            code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
            if code in ("NoSuchKey", "404", "NotFound"):
                raise KeyError(f"s3://{bucket}/{key}") from None
            raise

    def exists(self, bucket: str, key: str) -> bool:  # pragma: no cover - requires AWS
        try:
            self.client.head_object(Bucket=bucket, Key=key)
            return True
        except Exception as exc:
            code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
            if code in ("NoSuchKey", "404", "NotFound"):
                return False
            raise

    def delete_object(self, bucket: str, key: str) -> None:  # pragma: no cover - requires AWS
        self.client.delete_object(Bucket=bucket, Key=key)


class InMemoryDynamoDB:
    """In-memory DynamoDB execution-state table for local tests."""

    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {}

    def _blank_item(self, execution_id: str) -> dict[str, Any]:
        return {
            "execution_id": execution_id,
            "stage": "",
            "status": "",
            "record_count": 0,
            "valid_count": 0,
            "invalid_count": 0,
            "failure_category": "",
            "checksum": "",
            "updated_at": "",
        }

    def put_state(self, execution_id: str, fields: Mapping[str, Any]) -> dict[str, Any]:
        item = self.items.get(execution_id, self._blank_item(execution_id))
        item = dict(item)
        item.update(fields)
        item["execution_id"] = execution_id
        if not item.get("updated_at"):
            item["updated_at"] = utc_now_iso()
        self.items[execution_id] = item
        return dict(item)

    def get_state(self, execution_id: str) -> dict[str, Any] | None:
        item = self.items.get(execution_id)
        return dict(item) if item is not None else None


class DynamoDBStateStore:
    """boto3 DynamoDB adapter for the Lane A execution table."""

    def __init__(self, table_name: str | None = None, table: Any = None):
        self.table_name = table_name or os.environ.get("LANE_A_TABLE_NAME", "lane-a-executions")
        if table is None:
            import boto3  # imported only when AWS adapters are used

            table = boto3.resource("dynamodb").Table(self.table_name)
        self.table = table

    def put_state(self, execution_id: str, fields: Mapping[str, Any]) -> dict[str, Any]:
        item = dict(fields)
        item["execution_id"] = execution_id
        if not item.get("updated_at"):
            item["updated_at"] = utc_now_iso()
        names: dict[str, str] = {}
        values: dict[str, Any] = {}
        sets: list[str] = []
        for i, (key, value) in enumerate(item.items()):
            if key == "execution_id":
                continue
            name = f"#f{i}"
            value_name = f":v{i}"
            names[name] = key
            values[value_name] = value
            sets.append(f"{name} = {value_name}")
        self.table.update_item(
            Key={"execution_id": execution_id},
            UpdateExpression="SET " + ", ".join(sets),
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )
        return item

    def get_state(self, execution_id: str) -> dict[str, Any] | None:
        response = self.table.get_item(Key={"execution_id": execution_id})
        return response.get("Item")


def update_execution_state(
    state: Any,
    execution_id: str,
    *,
    stage: str,
    status: str,
    record_count: int = 0,
    valid_count: int = 0,
    invalid_count: int = 0,
    failure_category: str = "",
    checksum: str = "",
    **extra: Any,
) -> dict[str, Any]:
    """Write the full execution-state record and return the stored item."""
    fields: dict[str, Any] = {
        "stage": stage,
        "status": status,
        "record_count": int(record_count),
        "valid_count": int(valid_count),
        "invalid_count": int(invalid_count),
        "failure_category": failure_category or "",
        "checksum": checksum or "",
        "updated_at": utc_now_iso(),
    }
    fields.update(extra)
    return state.put_state(execution_id, fields)


def resolve_adapters(event: Mapping[str, Any], storage: Any = None, state: Any = None) -> tuple[Any, Any]:
    """Return the injected adapters, or build the AWS adapters for Lambda."""
    if storage is None:
        storage = S3Storage()
    if state is None:
        table_name = event.get("state_table_name") or os.environ.get(
            "LANE_A_TABLE_NAME", "lane-a-executions"
        )
        state = DynamoDBStateStore(str(table_name))
    return storage, state


def get_input_bucket(event: Mapping[str, Any]) -> str:
    """Input bucket from the event, else the LaneABucket environment variable."""
    bucket = str(event.get("input_bucket") or os.environ.get("LANE_A_BUCKET") or "").strip()
    if not bucket:
        raise LaneAError("input_bucket is required", failure_category="INVALID_EVENT")
    return bucket


def deid_salt() -> str:
    """HMAC salt for research de-identification.

    Reads LANE_A_DEID_SALT in AWS. The default salt is for synthetic Synthea
    data only. Use a long random value in the deployed parameter.
    """
    return os.environ.get("LANE_A_DEID_SALT") or DEFAULT_DEID_SALT


__all__ = [name for name in dir() if not name.startswith("_")]
