"""SAM.gov exclusions (debarred / suspended parties), no key needed.

SAM.gov's own exclusions API and extract need an api.data.gov key. OpenSanctions
republishes the full SAM exclusions list daily as a CSV with no key
(dataset `us_sam_exclusions`, CC BY-NC 4.0 - fine for a non-commercial demo,
NOT for a paid product without a licence). When SAM_API_KEY is set, switch to
the official extract; see DECISIONS.md.

Incremental strategy: the dataset index.json carries a version timestamp. Same
version as our watermark -> skip the 28 MB download entirely. New version ->
download, and the raw layer's content hash tells us which rows really changed.
Organisations only: individuals are out of scope (see CUSTOMER_BRIEF scope cuts).
"""

from __future__ import annotations

import csv
import io
import re
from typing import ClassVar

import psycopg

from ..config import Settings
from ..er.normalize import country_to_iso2, looks_like_uei
from ..http import RetryingClient
from .base import FetchResult, replace_risk_signals, upsert_source_entity

INDEX_URL = "https://data.opensanctions.org/datasets/latest/us_sam_exclusions/index.json"
CSV_URL = "https://data.opensanctions.org/datasets/latest/us_sam_exclusions/targets.simple.csv"
ORG_SCHEMAS = {"Company", "LegalEntity", "Organization"}
# "1417 LARSON STREET, BLOOMER, WI 54724" -> city BLOOMER, state WI, zip 54724 (US addresses only)
_US_ADDR = re.compile(r"(?:^|,)\s*(?P<city>[^,]+),\s*(?P<state>[A-Z]{2})\s+(?P<zip>\d{5})(?:-\d{4})?\s*$")
# Seen in the wild: "NonProcurement - Active", "Reciprocal - Active - 2016-09-02",
#                   "Reciprocal - Active - 2013-09-19 - 2034-03-18"  (start - end)
_SANCTION = re.compile(
    r"^(?P<program>[A-Za-z ]+?) - (?P<status>[A-Za-z ]+?)"
    r"(?: - (?P<start>\d{4}-\d{2}-\d{2}))?(?: - (?P<end>\d{4}-\d{2}-\d{2}))?$"
)


class SamExclusions:
    name = "sam_exclusions"
    required_fields: ClassVar[list[str]] = ["id", "name", "schema"]
    expected_fields: ClassVar[set[str]] = {
        "id",
        "schema",
        "name",
        "aliases",
        "birth_date",
        "countries",
        "addresses",
        "identifiers",
        "sanctions",
        "phones",
        "emails",
        "program_ids",
        "dataset",
        "first_seen",
        "last_seen",
        "last_change",
    }

    # OpenSanctions stamps every row with the export time; hashing it would mark every row changed on every version.
    volatile_fields: ClassVar[frozenset[str]] = frozenset({"last_seen"})

    def available(self, settings: Settings) -> tuple[bool, str]:
        return True, ""

    def key(self, record: dict) -> str:
        return record["id"]

    def fetch(self, client: RetryingClient, watermark: str | None, settings: Settings) -> FetchResult:
        index = client.get(INDEX_URL)
        index.raise_for_status()
        version = index.json().get("updated_at")
        if watermark and version == watermark:
            return FetchResult([], watermark, not_modified=True, note=f"dataset version {version} unchanged")
        resp = client.get(CSV_URL)
        resp.raise_for_status()
        rows = list(csv.DictReader(io.StringIO(resp.content.decode("utf-8-sig"))))
        orgs = [r for r in rows if r.get("schema") in ORG_SCHEMAS]
        return FetchResult(
            orgs,
            version,
            full_snapshot=True,
            note=f"version {version}: {len(orgs)} organisations of {len(rows)} listed parties",
        )

    def to_core(self, conn: psycopg.Connection, records: list[dict]) -> None:
        for r in records:
            parsed = parse_record(r)
            eid = upsert_source_entity(
                conn, source=self.name, source_key=r["id"], entity_kind="excluded_party", **parsed["entity"]
            )
            replace_risk_signals(conn, eid, parsed["signals"])


def parse_record(r: dict) -> dict:
    """Pure function (unit-tested): one CSV row -> entity fields + risk signals."""
    ids = [i.strip() for i in (r.get("identifiers") or "").split(";") if i.strip()]
    ueis = [i for i in ids if looks_like_uei(i)]
    addr = (r.get("addresses") or "").split(";")[0].strip()
    m = _US_ADDR.search(addr) if (r.get("countries") or "").startswith("us") else None
    countries = [c for c in (r.get("countries") or "").split(";") if c]
    entity = {
        "name": r["name"],
        "aliases": [a.strip() for a in (r.get("aliases") or "").split(";") if a.strip()],
        "uei": ueis[0] if ueis else None,
        "country": country_to_iso2(countries[0]) if countries else None,
        "state": m.group("state") if m else None,
        "city": m.group("city").strip() if m else None,
        "postal": m.group("zip") if m else None,
    }
    signals = []
    for s in (r.get("sanctions") or "").split(";"):
        sm = _SANCTION.match(s.strip())
        if not sm:
            continue
        active = sm.group("status") == "Active"
        end = f", until {sm.group('end')}" if sm.group("end") else ""
        signals.append(
            {
                "signal_type": "exclusion",
                "source": "sam_exclusions",
                "severity": "high" if active else "low",
                "is_active": active,
                "program": sm.group("program"),
                "listed_on": sm.group("start"),
                "detail": f"SAM exclusion ({sm.group('program')}, {sm.group('status')}{end})",
            }
        )
    if not signals:
        # ~60% of organisations (mostly foreign, export-control related) are listed with no
        # program/status detail. Being on the list is still the signal; severity medium.
        signals.append(
            {
                "signal_type": "exclusion",
                "source": "sam_exclusions",
                "severity": "medium",
                "is_active": True,
                "program": "unspecified",
                "detail": "Listed in SAM exclusions (no program/status published)",
            }
        )
    return {"entity": entity, "signals": signals}
