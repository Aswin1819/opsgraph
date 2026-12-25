"""OFAC Specially Designated Nationals (SDN) list, US Treasury, no key.

Three CSVs joined on ent_num: sdn.csv (names, programs), add.csv (addresses),
alt.csv (aliases). Headerless and quirky: "-0-" means null, and fields are not
consistently quoted. Entities only (SDN_Type "-0-"); individuals, vessels and
aircraft are out of scope.

Incremental strategy: conditional GET. We keep the file's Last-Modified header
as the watermark and send If-Modified-Since; an unchanged list costs one 304.
"""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from typing import ClassVar

import psycopg

from ..config import Settings
from ..er.normalize import country_to_iso2
from ..http import RetryingClient
from .base import FetchResult, replace_risk_signals, upsert_source_entity

BASE = "https://sanctionslistservice.ofac.treas.gov/api/publicationpreview/exports/"
SDN_COLS = [
    "ent_num",
    "name",
    "sdn_type",
    "program",
    "title",
    "call_sign",
    "vess_type",
    "tonnage",
    "grt",
    "vess_flag",
    "vess_owner",
    "remarks",
]
ADD_COLS = ["ent_num", "add_num", "address", "city_state_zip", "country", "add_remarks"]
ALT_COLS = ["ent_num", "alt_num", "alt_type", "alt_name", "alt_remarks"]


def _clean(v: str | None) -> str | None:
    if v is None:
        return None
    v = v.strip()
    return None if v in {"", "-0-"} else v


def _read(text: str, cols: list[str]) -> list[dict]:
    rows = []
    for raw in csv.reader(io.StringIO(text)):
        if len(raw) < 2:
            continue  # trailing blank / EOF marker lines
        rows.append({c: _clean(raw[i]) if i < len(raw) else None for i, c in enumerate(cols)})
    return rows


class OfacSdn:
    name = "ofac_sdn"
    required_fields: ClassVar[list[str]] = ["ent_num", "name", "program"]
    expected_fields: ClassVar[set[str]] = {
        "ent_num",
        "name",
        "sdn_type",
        "program",
        "remarks",
        "countries",
        "aliases",
        "cities",
    }

    def available(self, settings: Settings) -> tuple[bool, str]:
        return True, ""

    def key(self, record: dict) -> str:
        return str(record["ent_num"])

    def fetch(self, client: RetryingClient, watermark: str | None, settings: Settings) -> FetchResult:
        headers = {"If-Modified-Since": watermark} if watermark else {}
        sdn = client.get(BASE + "sdn.csv", headers=headers)
        if sdn.status_code == 304:
            return FetchResult([], watermark, not_modified=True, note=f"SDN list unchanged since {watermark}")
        sdn.raise_for_status()
        add = client.get(BASE + "add.csv")
        alt = client.get(BASE + "alt.csv")
        add.raise_for_status()
        alt.raise_for_status()
        records = build_records(
            sdn.content.decode("latin-1"), add.content.decode("latin-1"), alt.content.decode("latin-1")
        )
        return FetchResult(
            records,
            sdn.headers.get("Last-Modified") or watermark,
            full_snapshot=True,
            note=f"{len(records)} SDN entities",
        )

    def to_core(self, conn: psycopg.Connection, records: list[dict]) -> None:
        for r in records:
            countries = [c for c in (country_to_iso2(x) for x in r["countries"]) if c]
            eid = upsert_source_entity(
                conn,
                source=self.name,
                source_key=self.key(r),
                entity_kind="sanctioned_party",
                name=r["name"],
                aliases=r["aliases"],
                country=countries[0] if countries else None,
                city=r["cities"][0] if r["cities"] else None,
            )
            programs = [p.strip(" []") for p in (r["program"] or "").split("] [") if p.strip(" []")]
            replace_risk_signals(
                conn,
                eid,
                [
                    {
                        "signal_type": "sanction",
                        "source": self.name,
                        "severity": "high",
                        "is_active": True,
                        "program": p,
                        "detail": f"OFAC SDN program {p}",
                    }
                    for p in programs
                ]
                or [
                    {
                        "signal_type": "sanction",
                        "source": self.name,
                        "severity": "high",
                        "is_active": True,
                        "program": "SDN",
                        "detail": "OFAC SDN",
                    }
                ],
            )


def build_records(sdn_text: str, add_text: str, alt_text: str) -> list[dict]:
    """Pure function (unit-tested): join the three files into one dict per entity."""
    addrs: dict[str, list[dict]] = defaultdict(list)
    for a in _read(add_text, ADD_COLS):
        addrs[a["ent_num"]].append(a)
    alts: dict[str, list[str]] = defaultdict(list)
    for a in _read(alt_text, ALT_COLS):
        if a["alt_name"]:
            alts[a["ent_num"]].append(a["alt_name"])
    out = []
    for s in _read(sdn_text, SDN_COLS):
        if s["sdn_type"] is not None:  # None == "-0-" == entity; skip individual/vessel/aircraft
            continue
        ent = s["ent_num"]
        out.append(
            {
                "ent_num": ent,
                "name": s["name"],
                "sdn_type": "entity",
                "program": s["program"],
                "remarks": s["remarks"],
                "countries": sorted({a["country"] for a in addrs.get(ent, []) if a["country"]}),
                "cities": [a["city_state_zip"] for a in addrs.get(ent, []) if a["city_state_zip"]][:3],
                "aliases": alts.get(ent, []),
            }
        )
    return out
