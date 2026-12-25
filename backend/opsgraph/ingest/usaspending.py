"""USAspending.gov: federal contract awards (no API key).

Endpoint: POST https://api.usaspending.gov/api/v2/search/spending_by_award/
Incremental strategy: filter on `last_modified_date` one day at a time and keep
a (day, page) watermark; see `fetch`. Re-read rows are discarded by the raw
layer's content hash, so overlap is cheap and safe.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import ClassVar

import psycopg

from ..config import Settings
from ..er.normalize import country_to_iso2
from ..http import RetryingClient
from .base import FetchResult, upsert_location, upsert_source_entity

URL = "https://api.usaspending.gov/api/v2/search/spending_by_award/"
FIELDS = [
    "Award ID",
    "Recipient Name",
    "Award Amount",
    "Total Outlays",
    "Description",
    "Contract Award Type",
    "Awarding Agency",
    "Awarding Sub Agency",
    "Awarding Agency Code",
    "recipient_id",
    "Recipient UEI",
    "Recipient Location",
    "Place of Performance State Code",
    "Place of Performance Country Code",
    "Place of Performance Zip5",
    "NAICS",
    "PSC",
    "Start Date",
    "End Date",
    "Last Modified Date",
]
CONTRACT_TYPES = ["A", "B", "C", "D"]  # BPA call, purchase order, delivery order, definitive contract


class USAspendingAwards:
    name = "usaspending"
    required_fields: ClassVar[list[str]] = [
        "Award ID",
        "Recipient Name",
        "Award Amount",
        "Awarding Agency",
        "Last Modified Date",
        "generated_internal_id",
    ]
    # The contract: every key the API returns for the fields we request. New/missing keys = schema drift.
    expected_fields: ClassVar[set[str]] = set(FIELDS) | {
        "internal_id",
        "generated_internal_id",
        "awarding_agency_id",
        "agency_slug",
    }

    def available(self, settings: Settings) -> tuple[bool, str]:
        return True, ""

    def key(self, record: dict) -> str:
        return record.get("generated_internal_id") or str(record.get("internal_id"))

    def fetch(self, client: RetryingClient, watermark: str | None, settings: Settings) -> FetchResult:
        """Walk forward one day at a time, paging within the day, until the page budget is spent.

        Watermark = {"date": "YYYY-MM-DD", "page": N}: the next page to read. Single-day windows
        matter: a busy day has tens of thousands of modified contracts, so a multi-day window
        plus a page cap would re-read the same first pages forever. On resume we step back one
        page: records re-modified since the last run move to a later day, shifting this day's
        pages left, and the overlap stops us skipping the record that shifted into a read page.
        Within a day we sort by amount, largest first: completeness does not depend on the
        order, and if the page budget runs out mid-day we hold the most material awards.

        Late arrivals: USAspending keeps loading awards for days already walked past. Each run
        first re-reads page 1 (the 100 largest awards) of the last `usaspending_lookback_days`
        days, so late *large* awards are picked up; a late small award on a page already passed
        can still be missed (a full re-scan of busy days would stall the forward walk).
        """
        today = date.today()
        if watermark:
            wm = json.loads(watermark)
            day, page = date.fromisoformat(wm["date"]), max(1, int(wm["page"]) - 1)
        else:
            day, page = today - timedelta(days=settings.usaspending_initial_days), 1
        records: list[dict] = []
        budget = settings.usaspending_max_pages
        days_done = 0
        refreshed = 0
        if watermark:  # late-arrival pass over days the walk has already reached
            for back in range(settings.usaspending_lookback_days, -1, -1):
                d = today - timedelta(days=back)
                if budget <= 1 or d > day or (d == day and page <= 1):
                    continue
                records.extend(self._page(client, d, 1).get("results", []))
                budget -= 1
                refreshed += 1
        while budget > 0 and day <= today:
            data = self._page(client, day, page)
            records.extend(data.get("results", []))
            budget -= 1
            if data.get("page_metadata", {}).get("hasNext"):
                page += 1
            elif day < today:
                day, page, days_done = day + timedelta(days=1), 1, days_done + 1
            else:
                page += 1  # caught up: remember where today's list ended
                break
        new_wm = json.dumps({"date": day.isoformat(), "page": page})
        unique = list({self.key(r): r for r in records}.values())  # the refresh pass can overlap the walk
        note = (
            f"{len(unique)} awards, {days_done} full day(s) completed, {refreshed} recent day(s) re-checked, "
            f"next: {day} page {page}"
        )
        return FetchResult(unique, new_wm, note=note)

    @staticmethod
    def _page(client: RetryingClient, day: date, page: int) -> dict:
        body = {
            "filters": {
                "award_type_codes": CONTRACT_TYPES,
                "time_period": [
                    {"start_date": day.isoformat(), "end_date": day.isoformat(), "date_type": "last_modified_date"}
                ],
            },
            "fields": FIELDS,
            "limit": 100,
            "sort": "Award Amount",
            "order": "desc",
            "page": page,
        }
        resp = client.post(URL, json=body)
        resp.raise_for_status()
        return resp.json()

    def to_core(self, conn: psycopg.Connection, records: list[dict]) -> None:
        for r in records:
            loc = r.get("Recipient Location") or {}
            uei = (r.get("Recipient UEI") or "").strip() or None
            # One source_entity per recipient, keyed by UEI when present (the stable federal ID).
            rkey = f"uei:{uei}" if uei else f"rid:{r.get('recipient_id') or r.get('Recipient Name')}"
            entity_id = upsert_source_entity(
                conn,
                source=self.name,
                source_key=rkey,
                entity_kind="recipient",
                name=r.get("Recipient Name") or "UNKNOWN",
                uei=uei,
                country=country_to_iso2(loc.get("location_country_code")),
                state=loc.get("state_code"),
                city=loc.get("city_name"),
                postal=loc.get("zip5"),
            )
            agency_id = None
            if r.get("Awarding Agency"):
                agency_id = conn.execute(
                    """INSERT INTO core.agency (toptier_code, name) VALUES (%s, %s)
                       ON CONFLICT (toptier_code) DO UPDATE SET name = EXCLUDED.name RETURNING agency_id""",
                    (r.get("Awarding Agency Code") or r["Awarding Agency"], r["Awarding Agency"]),
                ).fetchone()["agency_id"]
            pop = upsert_location(
                conn,
                country_to_iso2(r.get("Place of Performance Country Code")),
                r.get("Place of Performance State Code"),
                None,
                r.get("Place of Performance Zip5"),
            )
            naics = r.get("NAICS") or {}
            psc = r.get("PSC") or {}
            conn.execute(
                """INSERT INTO core.award (award_key, piid, recipient_entity_id, agency_id, sub_agency, award_type,
                       description, amount, outlays, start_date, end_date, last_modified, naics_code,
                       naics_description, psc_code, pop_location_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (award_key) DO UPDATE SET piid = EXCLUDED.piid,
                       recipient_entity_id = EXCLUDED.recipient_entity_id, agency_id = EXCLUDED.agency_id,
                       sub_agency = EXCLUDED.sub_agency, award_type = EXCLUDED.award_type,
                       description = EXCLUDED.description, amount = EXCLUDED.amount, outlays = EXCLUDED.outlays,
                       start_date = EXCLUDED.start_date, end_date = EXCLUDED.end_date,
                       last_modified = EXCLUDED.last_modified, naics_code = EXCLUDED.naics_code,
                       naics_description = EXCLUDED.naics_description, psc_code = EXCLUDED.psc_code,
                       pop_location_id = EXCLUDED.pop_location_id""",
                (
                    self.key(r),
                    r.get("Award ID"),
                    entity_id,
                    agency_id,
                    r.get("Awarding Sub Agency"),
                    r.get("Contract Award Type"),
                    r.get("Description"),
                    r.get("Award Amount"),
                    r.get("Total Outlays"),
                    r.get("Start Date"),
                    r.get("End Date"),
                    r.get("Last Modified Date"),
                    naics.get("code"),
                    naics.get("description"),
                    psc.get("code"),
                    pop,
                ),
            )
