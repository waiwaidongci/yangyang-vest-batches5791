"""Validate batch quantities, timing, wetness, and the assigned rack bank."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re

from .spec import COLUMNS, MAX_DRY_MIN, MAX_LEDGER_MIN, MAX_ROWS, MAX_VEST_COUNT, MIN_ROWS, RACK_BANKS

_BATCH_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_INTEGER = re.compile(r"[0-9]{1,5}")


@dataclass(frozen=True)
class VestBatch:
    batch_id: str
    returned_min: int
    required_by_min: int
    wetness_pct: float
    estimated_dry_min: int
    vest_count: int
    rack_bank: str

    @property
    def latest_start_min(self) -> int:
        return self.required_by_min - self.estimated_dry_min


def parse_rows(raw_rows: list[dict[str, str]]) -> list[VestBatch]:
    if not isinstance(raw_rows, list) or not MIN_ROWS <= len(raw_rows) <= MAX_ROWS:
        raise ValueError(f"the ledger must have between {MIN_ROWS} and {MAX_ROWS} batches")
    expected_columns = set(COLUMNS)
    batches = []
    ids = set()
    for line, row in enumerate(raw_rows, start=2):
        if not isinstance(row, dict) or row.keys() != expected_columns:
            raise ValueError(f"CSV line {line}: expected exactly the published columns")
        if any(not isinstance(value, str) for value in row.values()):
            raise ValueError(f"CSV line {line}: every value must be a CSV string")
        batch_id = row["batch_id"].strip()
        if not _BATCH_ID.fullmatch(batch_id) or batch_id in ids:
            raise ValueError(f"CSV line {line}: expected a valid, unique batch_id")
        ids.add(batch_id)
        rack_bank = row["rack_bank"].strip()
        if rack_bank not in RACK_BANKS:
            raise ValueError(f"CSV line {line}: rack_bank must be standard or airflow")

        returned = _read_integer(row, line, "returned_min", 0, MAX_LEDGER_MIN)
        required = _read_integer(row, line, "required_by_min", returned, MAX_LEDGER_MIN)
        dry = _read_integer(row, line, "estimated_dry_min", 1, MAX_DRY_MIN)
        count = _read_integer(row, line, "vest_count", 1, MAX_VEST_COUNT)
        try:
            wetness = Decimal(row["wetness_pct"])
        except InvalidOperation as exc:
            raise ValueError(f"CSV line {line}: wetness_pct must be numeric") from exc
        if not wetness.is_finite() or not 0 <= wetness <= 100:
            raise ValueError(f"CSV line {line}: wetness_pct must be finite and between 0 and 100")
        batches.append(VestBatch(batch_id, returned, required, float(wetness), dry, count, rack_bank))
    return batches


def _read_integer(row: dict[str, str], line: int, key: str, lower: int, upper: int) -> int:
    text = row[key].strip()
    value = int(text) if _INTEGER.fullmatch(text) else None
    if value is None or not lower <= value <= upper:
        raise ValueError(f"CSV line {line}: {key} must be an integer between {lower} and {upper}")
    return value
