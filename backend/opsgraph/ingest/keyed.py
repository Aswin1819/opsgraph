"""Adapters for sources that need a key: SAM.gov Entity API and OpenCorporates.

Neither key is available in the default run, so:
  - `available()` returns False and the runner records the source as 'unavailable';
  - tests drive both adapters with hand-built fixtures in /fixtures (shaped after
    the providers' public API docs - NOT recorded from the live APIs, since we had
    no key; see the `_note` field in each fixture);
  - set SAM_API_KEY / OPENCORPORATES_API_TOKEN and they join `opsgraph sync`.

Both are *enrichment* sources: they look up organisations we already know
(from USAspending recipients) rather than listing everything they hold.
"""

from __future__ import annotations

from datetime import date
from typing import ClassVar

import psycopg

from ..config import Settings
from ..http import RetryingClient
from .base import FetchResult, replace_risk_signals, upsert_source_entity

MAX_LOOKUPS = 200  # per run; both APIs have tight free-tier quotas


def _recipients_to_enrich(conn: psycopg.Connection, source: str, with_uei: bool) -> list[dict]:
    """Recipients with the most award dollars that this source has not looked up yet."""
    return conn.execute(
        f"""SELECT se.uei, se.name, se.state_code
            FROM core.source_entity se JOIN core.award a ON a.recipient_entity_id = se.source_entity_id
            WHERE se.source = 'usaspending' {"AND se.uei IS NOT NULL" if with_uei else ""}
              AND NOT EXISTS (SELECT 1 FROM raw.record r WHERE r.source = %s
                              AND (r.source_key = se.uei OR r.payload->>'query_name' = se.name))
            GROUP BY se.uei, se.name, se.state_code
            ORDER BY sum(a.amount) DESC NULLS LAST LIMIT %s""",
        (source, MAX_LOOKUPS),
    ).fetchall()


class SamEntity:
    """https://api.sam.gov/entity-information/v3/entities?ueiSAM=...&api_key=..."""

    name = "sam_entity"
    url = "https://api.sam.gov/entity-information/v3/entities"
    required_fields: ClassVar[list[str]] = ["ueiSAM", "legalBusinessName", "registrationStatus"]
    expected_fields: ClassVar[set[str]] = {
        "ueiSAM",
        "legalBusinessName",
        "registrationStatus",
        "registrationExpirationDate",
        "cageCode",
        "physicalAddress",
        "dbaName",
    }

    def __init__(self, conn: psycopg.Connection | None = None):
        self.conn = conn

    def available(self, settings: Settings) -> tuple[bool, str]:
        return (bool(settings.sam_api_key), "" if settings.sam_api_key else "SAM_API_KEY not set")

    def key(self, record: dict) -> str:
        return record["ueiSAM"]

    def fetch(self, client: RetryingClient, watermark: str | None, settings: Settings) -> FetchResult:
        assert self.conn is not None, "SamEntity needs a connection to pick recipients to enrich"
        out = []
        for row in _recipients_to_enrich(self.conn, self.name, with_uei=True):
            resp = client.get(self.url, params={"ueiSAM": row["uei"], "api_key": settings.sam_api_key})
            resp.raise_for_status()
            out.extend(flatten_sam_entity(e) for e in resp.json().get("entityData", []))
        return FetchResult(out, date.today().isoformat(), note=f"{len(out)} registrations looked up")

    def to_core(self, conn: psycopg.Connection, records: list[dict]) -> None:
        for r in records:
            addr = r.get("physicalAddress") or {}
            eid = upsert_source_entity(
                conn,
                source=self.name,
                source_key=r["ueiSAM"],
                entity_kind="registration",
                name=r["legalBusinessName"],
                uei=r["ueiSAM"],
                aliases=[r["dbaName"]] if r.get("dbaName") else [],
                country=(addr.get("countryCode") or "")[:2] or None,
                state=addr.get("stateOrProvinceCode"),
                city=addr.get("city"),
                postal=addr.get("zipCode"),
            )
            replace_risk_signals(conn, eid, sam_registration_signals(r))


def flatten_sam_entity(e: dict) -> dict:
    reg = e.get("entityRegistration", {})
    core = e.get("coreData", {})
    return {
        "ueiSAM": reg.get("ueiSAM"),
        "legalBusinessName": reg.get("legalBusinessName"),
        "dbaName": reg.get("dbaName"),
        "cageCode": reg.get("cageCode"),
        "registrationStatus": reg.get("registrationStatus"),
        "registrationExpirationDate": reg.get("registrationExpirationDate"),
        "physicalAddress": core.get("physicalAddress", {}),
    }


def sam_registration_signals(r: dict, today: date | None = None) -> list[dict]:
    today = today or date.today()
    exp = r.get("registrationExpirationDate")
    expired = bool(exp) and date.fromisoformat(exp[:10]) < today
    if r.get("registrationStatus") == "Active" and not expired:
        return []
    why = "expired" if expired else f"status {r.get('registrationStatus')}"
    return [
        {
            "signal_type": "registration_inactive",
            "source": "sam_entity",
            "severity": "medium",
            "is_active": True,
            "program": "SAM registration",
            "detail": f"SAM registration {why}",
            "listed_on": exp[:10] if exp else None,
        }
    ]


class OpenCorporates:
    """https://api.opencorporates.com/v0.4/companies/search?q=...&jurisdiction_code=us_xx"""

    name = "opencorporates"
    url = "https://api.opencorporates.com/v0.4/companies/search"
    required_fields: ClassVar[list[str]] = ["company_number", "name", "jurisdiction_code"]
    expected_fields: ClassVar[set[str]] = {
        "company_number",
        "name",
        "jurisdiction_code",
        "current_status",
        "inactive",
        "incorporation_date",
        "dissolution_date",
        "registered_address_in_full",
        "query_name",
    }

    def __init__(self, conn: psycopg.Connection | None = None):
        self.conn = conn

    def available(self, settings: Settings) -> tuple[bool, str]:
        ok = bool(settings.opencorporates_api_token)
        return ok, "" if ok else "OPENCORPORATES_API_TOKEN not set"

    def key(self, record: dict) -> str:
        return f"{record['jurisdiction_code']}/{record['company_number']}"

    def fetch(self, client: RetryingClient, watermark: str | None, settings: Settings) -> FetchResult:
        assert self.conn is not None
        out = []
        for row in _recipients_to_enrich(self.conn, self.name, with_uei=False):
            params = {"q": row["name"], "api_token": settings.opencorporates_api_token, "per_page": 3}
            if row["state_code"]:
                params["jurisdiction_code"] = f"us_{row['state_code'].lower()}"
            resp = client.get(self.url, params=params)
            resp.raise_for_status()
            for item in resp.json().get("results", {}).get("companies", []):
                out.append({**item["company"], "query_name": row["name"]})
        return FetchResult(out, date.today().isoformat(), note=f"{len(out)} company records")

    def to_core(self, conn: psycopg.Connection, records: list[dict]) -> None:
        for r in records:
            juris = r.get("jurisdiction_code") or ""
            eid = upsert_source_entity(
                conn,
                source=self.name,
                source_key=self.key(r),
                entity_kind="company",
                name=r["name"],
                country=juris[:2].upper() or None,
                state=juris[3:].upper() if juris.startswith("us_") else None,
            )
            sigs = []
            if r.get("inactive") or (r.get("current_status") or "").lower() in {"dissolved", "inactive", "revoked"}:
                sigs.append(
                    {
                        "signal_type": "company_inactive",
                        "source": self.name,
                        "severity": "medium",
                        "is_active": True,
                        "program": "registry status",
                        "detail": f"Registry status: {r.get('current_status')}",
                        "listed_on": r.get("dissolution_date"),
                    }
                )
            replace_risk_signals(conn, eid, sigs)
