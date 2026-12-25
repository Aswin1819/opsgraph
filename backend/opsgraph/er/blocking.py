"""Blocking: decide which pairs are worth comparing at all.

26,000 entities -> 338 million possible pairs. Comparing all of them is too slow,
and almost all are obvious non-matches. Blocking puts records into buckets by
cheap keys and only compares records that share a bucket.

Keys used here (a record gets several):
  - each of its 2 rarest name tokens  ("acme rocket welding" -> "rocket", "welding")
  - the first 4 letters of its normalised name, plus its country
Very common tokens ("international", "trading") make huge useless buckets, so
tokens that appear in more than MAX_TOKEN_DF records are never used as keys.

The price of blocking is recall: a true pair that shares no key is never
compared. evals/report.md measures that ("blocking recall").
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import cached_property
from itertools import combinations

from .normalize import normalize_name, tokens

MAX_TOKEN_DF = 400
MAX_BLOCK = 300  # buckets bigger than this are skipped (and counted)
STOPWORDS = {"and", "of", "for", "the", "de", "la", "le", "del", "da", "do", "in", "a"}


@dataclass
class Rec:
    """The view of a source_entity that matching needs."""

    id: int
    source: str
    name: str
    aliases: list[str] = field(default_factory=list)
    uei: str | None = None
    country: str | None = None
    state: str | None = None

    @cached_property
    def names_norm(self) -> list[str]:
        out = []
        for n in [self.name, *self.aliases[:10]]:
            nn = normalize_name(n)
            if nn and nn not in out:
                out.append(nn)
        return out


def blocking_keys(rec: Rec, df: Counter) -> set[str]:
    keys: set[str] = set()
    for nn in rec.names_norm:
        toks = [t for t in tokens(nn) if t not in STOPWORDS and len(t) > 1]
        usable = [t for t in toks if df[t] <= MAX_TOKEN_DF]
        for t in sorted(usable, key=lambda t: (df[t], t))[:2]:
            keys.add(f"t:{t}")
        compact = nn.replace(" ", "")
        if len(compact) >= 4:
            keys.add(f"p:{compact[:4]}:{rec.country or '?'}")
    return keys


def token_df(recs: Iterable[Rec]) -> Counter:
    df: Counter = Counter()
    for r in recs:
        seen = set()
        for nn in r.names_norm:
            seen.update(tokens(nn))
        df.update(seen)
    return df


def candidate_pairs(recs: list[Rec], cross_source_only: bool = True) -> tuple[set[tuple[int, int]], dict]:
    """Return candidate (id_a, id_b) pairs with id_a < id_b, plus blocking stats.

    cross_source_only: each source is already de-duplicated internally (USAspending
    by UEI, OpenSanctions and OFAC by their own IDs), so we only link ACROSS sources.
    """
    df = token_df(recs)
    buckets: dict[str, list[Rec]] = defaultdict(list)
    for r in recs:
        for k in blocking_keys(r, df):
            buckets[k].append(r)
    pairs: set[tuple[int, int]] = set()
    skipped = 0
    for members in buckets.values():
        if len(members) > MAX_BLOCK:
            skipped += 1
            continue
        for a, b in combinations(members, 2):
            if cross_source_only and a.source == b.source:
                continue
            pairs.add((a.id, b.id) if a.id < b.id else (b.id, a.id))
    stats = {
        "records": len(recs),
        "buckets": len(buckets),
        "oversized_buckets_skipped": skipped,
        "candidate_pairs": len(pairs),
        "all_pairs": len(recs) * (len(recs) - 1) // 2,
    }
    return pairs, stats
