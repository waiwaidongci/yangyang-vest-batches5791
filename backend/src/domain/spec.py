"""CSV and analysis options for the maritime training hall rack ledger."""

COLUMNS = (
    "batch_id",
    "returned_min",
    "required_by_min",
    "wetness_pct",
    "estimated_dry_min",
    "vest_count",
    "rack_bank",
)
RACK_BANKS = ("standard", "airflow")
MIN_ROWS = 4
MAX_ROWS = 512
MAX_LEDGER_MIN = 10_080
MAX_DRY_MIN = 1_440
MAX_VEST_COUNT = 200

# Fixed operational units keep the same differences comparable across ledgers.
FEATURE_SCALES = {
    "returned_min": 120.0,
    "estimated_dry_min": 60.0,
    "wetness_pct": 25.0,
    "deadline_slack_min": 90.0,
}

PARAMETERS = {
    "clusters": {
        "type": "integer", "default": 3, "minimum": 2, "maximum": 8,
        "description": "Number of timing groups. Must be smaller than the number of batches.",
    },
    "affinity_scale": {
        "type": "number", "default": 1.0, "minimum": 0.10, "maximum": 5.0,
        "description": "Gaussian graph bandwidth in scaled timing and wetness units.",
    },
    "standard_rack_slots": {
        "type": "integer", "default": 18, "minimum": 0, "maximum": MAX_VEST_COUNT,
        "description": "Available positions in the standard rack bank.",
    },
    "airflow_rack_slots": {
        "type": "integer", "default": 12, "minimum": 0, "maximum": MAX_VEST_COUNT,
        "description": "Available positions in the airflow rack bank.",
    },
    "turnaround_buffer_min": {
        "type": "integer", "default": 10, "minimum": 0, "maximum": 120,
        "description": "Staff reset time after unloading a rack wave.",
    },
}
EXAMPLE_OPTIONS = {name: field["default"] for name, field in PARAMETERS.items()}

SCHEDULING_NOTE = (
    "Minutes are relative to 00:00 on the ledger start day. Drying durations are staff estimates. "
    "Each rack wave holds complete batches from one timing group. Unloading follows the slowest "
    "estimated finish, and the reset buffer follows unloading. "
    "The plan supports rack turnover and staffing. Staff record the actual drying completion separately."
)
