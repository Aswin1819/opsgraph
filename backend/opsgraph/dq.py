"""Data-quality checks run on every fetched batch, BEFORE it is loaded.

Each check returns a DQResult with status pass | warn | fail. Results are
stored in ops.dq_result and shown on the Pipelines page; anything not 'pass'
is an alert. A 'fail' on a *blocking* check (a required field vanished from
the source schema) stops the load and leaves the watermark where it was, so
the next run retries the same window once the adapter is fixed.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass
class DQResult:
    check_name: str
    status: str  # pass | warn | fail
    metric: float | None = None
    threshold: float | None = None
    details: dict[str, Any] = field(default_factory=dict)
    blocking: bool = False  # fail + blocking => don't load


def _is_null(v: Any) -> bool:
    return v is None or (isinstance(v, str) and v.strip() in {"", "-0-"})


def check_nulls(
    records: list[dict], required: list[str], warn_at: float = 0.02, fail_at: float = 0.20
) -> list[DQResult]:
    """Share of records missing each required field. A fail blocks the load: required fields include
    the business key, and loading 20%+ of rows without it would collapse them into one bogus key."""
    out = []
    n = len(records) or 1
    for f in required:
        missing = sum(1 for r in records if _is_null(r.get(f)))
        rate = missing / n
        status = "fail" if rate >= fail_at else "warn" if rate >= warn_at else "pass"
        out.append(
            DQResult(
                f"null_rate:{f}",
                status,
                round(rate, 4),
                warn_at,
                {"missing": missing, "records": len(records)},
                blocking=status == "fail",
            )
        )
    return out


def check_duplicates(records: list[dict], key: Callable[[dict], str]) -> DQResult:
    """The same business key appearing twice in ONE batch usually means paging overlap or a source bug."""
    counts = Counter(key(r) for r in records)
    dupes = {k: c for k, c in counts.items() if c > 1}
    n_extra = sum(c - 1 for c in dupes.values())
    rate = n_extra / (len(records) or 1)
    status = "warn" if dupes else "pass"
    return DQResult(
        "duplicates",
        status,
        round(rate, 4),
        0.0,
        {"duplicate_keys": len(dupes), "extra_rows": n_extra, "examples": list(dupes)[:5]},
    )


def check_schema_drift(records: list[dict], expected: set[str], required: list[str]) -> DQResult:
    """Compare the fields the source sent with the contract the adapter was written against.

    - new fields      -> warn (harmless, but someone should look: maybe useful data)
    - missing fields  -> warn, or FAIL+blocking if a required field is gone
    """
    seen: set[str] = set()
    for r in records:
        seen.update(r.keys())
    new = sorted(seen - expected)
    missing = sorted(expected - seen) if records else []
    missing_required = [f for f in required if f in missing]
    if missing_required:
        status, blocking = "fail", True
    elif new or missing:
        status, blocking = "warn", False
    else:
        status, blocking = "pass", False
    return DQResult(
        "schema_drift",
        status,
        float(len(new) + len(missing)),
        0.0,
        {"new_fields": new, "missing_fields": missing, "missing_required": missing_required},
        blocking=blocking,
    )


def check_volume(n_now: int, n_prev: int | None, drop_warn: float = 0.8, drop_fail: float = 0.5) -> DQResult:
    """Full snapshots only. A sharp drop vs the previous successful fetch usually means a truncated
    download or an error page parsed as data. Loading it would mark most parties as delisted, so a
    big drop (or an empty snapshot) FAILS and blocks the load; a smaller drop warns."""
    if n_now == 0:
        return DQResult("volume", "fail", 0.0, drop_fail, {"now": 0, "previous": n_prev}, blocking=True)
    if not n_prev:
        return DQResult("volume", "pass", float(n_now), None, {"previous": n_prev})
    ratio = n_now / n_prev
    status = "fail" if ratio < drop_fail else "warn" if ratio < drop_warn else "pass"
    return DQResult(
        "volume", status, round(ratio, 3), drop_fail, {"now": n_now, "previous": n_prev}, blocking=status == "fail"
    )


def run_checks(
    records: list[dict],
    *,
    required: list[str],
    expected: set[str],
    key: Callable[[dict], str],
    prev_count: int | None,
    volume_check: bool,
) -> list[DQResult]:
    results = check_nulls(records, required)
    results.append(check_duplicates(records, key))
    results.append(check_schema_drift(records, expected, required))
    if volume_check:
        results.append(check_volume(len(records), prev_count))
    return results
