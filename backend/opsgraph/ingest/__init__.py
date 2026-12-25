"""Source adapters. `all_sources()` is the registry `opsgraph sync` iterates over."""

from __future__ import annotations

import psycopg

from .base import Source
from .keyed import OpenCorporates, SamEntity
from .ofac import OfacSdn
from .sam_exclusions import SamExclusions
from .usaspending import USAspendingAwards


def all_sources(conn: psycopg.Connection | None = None) -> list[Source]:
    # Order matters: enrichment sources look up recipients that USAspending created.
    return [USAspendingAwards(), SamExclusions(), OfacSdn(), SamEntity(conn), OpenCorporates(conn)]
