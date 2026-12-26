"""Pairwise scoring: how likely is it that two records are the same organisation?

Pure functions, no database: easy to unit-test and to evaluate offline against
evals/er_labels.csv.

score = best name similarity across all name/alias combinations (0-100),
        where similarity needs both the full name AND its distinctive tokens to agree
        + location adjustments
Hard rule: two different UEIs are never the same entity (UEI is a federal ID).
"""

from __future__ import annotations

from dataclasses import dataclass

from rapidfuzz import fuzz

from .blocking import Rec
from .normalize import tokens


@dataclass
class PairScore:
    score: float
    name_score: float
    reason: str
    hard_no: bool = False


# Words that describe WHAT a company does, not WHICH company it is. In v1 they dominated
# the string similarity: "titan industries" ~ "triman industries" scored 91 and a US
# contractor was flagged as debarred. Now the distinctive remainder must also agree.
GENERIC_TOKENS = {
    "industries",
    "industry",
    "industrial",
    "construction",
    "services",
    "service",
    "solutions",
    "technology",
    "systems",
    "international",
    "global",
    "trading",
    "trade",
    "consulting",
    "consultants",
    "management",
    "enterprises",
    "enterprise",
    "associates",
    "engineering",
    "logistics",
    "supply",
    "supplies",
    "products",
    "partners",
    "healthcare",
    "health",
    "medical",
    "group",
    "contractors",
    "contracting",
    "builders",
    "electric",
    "electrical",
    "mechanical",
    "manufacturing",
    "development",
    "investment",
    "investments",
    "energy",
    "resources",
    "company",
    "limited",
    "liability",
    "joint",
    "stock",
    "open",
    "closed",
    "public",
    "private",
    "corporation",
    "national",
    "american",
    "america",
    "us",
    "usa",
    "united",
    "states",
    "general",
    "commercial",
    "business",
    "network",
    "networks",
    "digital",
    "data",
    "software",
    "security",
    "defense",
    "federal",
    "government",
}


def _core(name_norm: str) -> str:
    return " ".join(t for t in name_norm.split() if t not in GENERIC_TOKENS)


def name_similarity(a: str, b: str) -> float:
    """Similarity of two normalised names, 0-100.

    full: 0.7 * token_sort_ratio + 0.3 * token_set_ratio
      token_sort_ratio: order-insensitive edit similarity ("acme rocket" ~ "rocket acme").
      token_set_ratio:  100 if one name's tokens are a subset of the other's. Too generous
                        alone ("acme" vs "acme rocket welding" = 100), so it only gets 30%.
    core: token_sort_ratio on the distinctive tokens only (GENERIC_TOKENS removed).
    Result: the average of full and core, so both the whole name and its distinctive
    part must agree. If one name is all-generic and the other is not, core = 0.
    """
    if not a or not b:
        return 0.0
    if a == b:
        return 100.0
    full = 0.7 * fuzz.token_sort_ratio(a, b) + 0.3 * fuzz.token_set_ratio(a, b)
    ca, cb = _core(a), _core(b)
    if not ca and not cb:
        core = full  # both all-generic ("global services"): nothing else to go on
    elif not ca or not cb:
        core = 0.0  # "healthcare services" vs "amg healthcare services"
    else:
        core = fuzz.token_sort_ratio(ca, cb)
    return 0.5 * full + 0.5 * core


DISTINCTIVE_CLASH_PENALTY = 10
_FILLER = {"and", "of", "for", "the", "de", "la", "le", "del", "da", "do", "in", "a", "ve", "i", "z", "s"}


def distinctive_clash(a: str, b: str) -> tuple[str, str] | None:
    """The words each name has that the other lacks. If BOTH names have such a word and no pair of them
    is a near-spelling (ratio >= 70, so 'rocket'/'rockets' and typos pass), the names point at two
    different companies that share a generic tail. Returns the clashing pair, or None.
    A name that is a subset of the other ('acme' vs 'acme rocket') is not a clash."""
    ta, tb = set(tokens(a)), set(tokens(b))
    only_a = sorted(t for t in ta - tb if t not in GENERIC_TOKENS and t not in _FILLER)
    only_b = sorted(t for t in tb - ta if t not in GENERIC_TOKENS and t not in _FILLER)
    if not only_a or not only_b:
        return None
    if any(fuzz.ratio(x, y) >= 70 for x in only_a for y in only_b):
        return None
    return only_a[0], only_b[0]


def score_pair(a: Rec, b: Rec) -> PairScore:
    if a.uei and b.uei:
        if a.uei == b.uei:
            return PairScore(100.0, 100.0, "same UEI")
        return PairScore(0.0, 0.0, "different UEIs", hard_no=True)

    best, best_pair = 0.0, ("", "")
    for na in a.names_norm:
        for nb in b.names_norm:
            s = name_similarity(na, nb)
            if s > best:
                best, best_pair = s, (na, nb)
    score = best
    notes = [f"name {best:.0f} ('{best_pair[0]}' ~ '{best_pair[1]}')"]
    clash = distinctive_clash(*best_pair)
    if clash:
        # "thasos maritime and trading" ~ "naxos maritime and trading" scored 90 and was auto-merged:
        # a long shared tail hid the one word that names the company.
        score -= DISTINCTIVE_CLASH_PENALTY
        notes.append(f"different distinctive words '{clash[0]}' vs '{clash[1]}' -{DISTINCTIVE_CLASH_PENALTY}")

    if a.country and b.country:
        if a.country == b.country:
            score += 2
            notes.append("same country +2")
        else:
            # Was -12 in v1. Sanctioned entities list several countries and we keep one, so a
            # mismatch is weak evidence: -12 pushed identical names below the threshold
            # (see evals/report.md, "tuning log").
            # Exception: a USAspending recipient's country comes from its SAM registration
            # (authoritative), so there a mismatch is strong evidence of different companies.
            penalty = 20 if "usaspending" in (a.source, b.source) else 8
            score -= penalty
            notes.append(f"country {a.country}!={b.country} -{penalty}")
    if a.state and b.state and a.country in (None, "US") and b.country in (None, "US"):
        if a.state == b.state:
            score += 3
            notes.append("same state +3")
        else:
            score -= 8
            notes.append(f"state {a.state}!={b.state} -8")
    # One-word names ("apex", "delta") collide all the time: demand more evidence.
    if min(len(tokens(best_pair[0])), len(tokens(best_pair[1]))) <= 1 and best < 100:
        score -= 5
        notes.append("single-token name -5")
    return PairScore(max(0.0, min(100.0, score)), best, "; ".join(notes))


def decide(score: PairScore, match_at: float, review_floor: float) -> str:
    """'match' | 'review' (ambiguous: LLM tie-break or human) | 'no_match'."""
    if score.hard_no:
        return "no_match"
    if score.score >= match_at:
        return "match"
    if score.score >= review_floor:
        return "review"
    return "no_match"
