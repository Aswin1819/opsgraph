"""Name and place normalisation shared by ingestion and entity resolution.

"ACME, Inc." / "Acme Incorporated" / "THE ACME CORP." should all become
"acme". The legal-form suffix carries almost no identity signal but a lot of
string distance, so we strip it before fuzzy matching.
"""

from __future__ import annotations

import re
import unicodedata

import pycountry

# Legal forms and filler words that do not identify a company.
LEGAL_SUFFIXES = {
    "inc",
    "incorporated",
    "corp",
    "corporation",
    "co",
    "company",
    "llc",
    "l l c",
    "ltd",
    "limited",
    "lp",
    "llp",
    "plc",
    "pllc",
    "pc",
    "pa",
    "gmbh",
    "ag",
    "sa",
    "sas",
    "srl",
    "bv",
    "nv",
    "oy",
    "ab",
    "pte",
    "pty",
    "jsc",
    "ojsc",
    "pjsc",
    "cjsc",
    "ooo",
    "zao",
    "oao",
    "fze",
    "fzco",
    "fzc",
    "sarl",
    "de cv",
    "sa de cv",
    "spa",
    "kft",
    "doo",
    "as",
    "asa",
    "kg",
    "group",
    "holdings",
    "holding",
    "the",
    "dba",
    "co ltd",
}
# Multi-word suffixes must be stripped before single words.
_SUFFIX_RE = re.compile(
    r"\b(" + "|".join(sorted((re.escape(s) for s in LEGAL_SUFFIXES), key=len, reverse=True)) + r")\b"
)
_ABBREV = {
    "intl": "international",
    "svcs": "services",
    "svc": "services",
    "mfg": "manufacturing",
    "tech": "technology",
    "technologies": "technology",
    "sys": "systems",
    "natl": "national",
    "assoc": "associates",
    "bros": "brothers",
    "ctr": "center",
    "mgmt": "management",
    "&": "and",
}


def strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def normalize_name(name: str | None) -> str:
    """Lowercase, strip accents/punctuation/legal suffixes, expand abbreviations."""
    if not name:
        return ""
    s = strip_accents(name).lower()
    s = s.replace("&", " and ")
    s = re.sub(r"(?<=\S)\s+d/?b/?a\b.*$", "", s)  # drop a "d/b/a TRADE NAME" tail (not a leading "DBA")
    # dotted initials -> one token: "s.a." -> "sa", "l.l.c." -> "llc", "u.s." -> "us"
    s = re.sub(r"\b((?:[a-z]\.){2,})", lambda m: m.group(1).replace(".", ""), s)
    s = re.sub(r"[.,'`\"()/\\]", " ", s)
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = " ".join(_ABBREV.get(tok, tok) for tok in s.split())
    stripped = re.sub(r"\s+", " ", _SUFFIX_RE.sub(" ", s)).strip()
    return stripped or s  # never normalise a name to empty


def tokens(name_norm: str) -> list[str]:
    return [t for t in name_norm.split() if t]


_COUNTRY_CACHE: dict[str, str | None] = {}
_COUNTRY_ALIASES = {
    "usa": "US",
    "united states": "US",
    "u s": "US",
    "uk": "GB",
    "russia": "RU",
    "iran": "IR",
    "syria": "SY",
    "north korea": "KP",
    "korea north": "KP",
    "korea south": "KR",
    "south korea": "KR",
    "burma": "MM",
    "venezuela": "VE",
    "bolivia": "BO",
    "turkey": "TR",
    "turkiye": "TR",
    "vietnam": "VN",
    "laos": "LA",
    "congo democratic republic of the": "CD",
    "west bank": "PS",
    "gaza": "PS",
    "taiwan": "TW",
    "moldova": "MD",
    "tanzania": "TZ",
    "region crimea": "UA",
}


def country_to_iso2(value: str | None) -> str | None:
    """'USA', 'us', 'United Kingdom', 'Iran' -> ISO 3166-1 alpha-2, or None."""
    if not value or value.strip() in {"", "-0-"}:
        return None
    key = value.strip().lower()
    if key in _COUNTRY_CACHE:
        return _COUNTRY_CACHE[key]
    result: str | None = _COUNTRY_ALIASES.get(re.sub(r"[^a-z ]", " ", key).strip().replace("  ", " "))
    if result is None:
        try:
            if len(key) == 2:
                result = pycountry.countries.get(alpha_2=key.upper()).alpha_2  # type: ignore[union-attr]
            elif len(key) == 3:
                result = pycountry.countries.get(alpha_3=key.upper()).alpha_2  # type: ignore[union-attr]
            else:
                result = pycountry.countries.lookup(value.strip()).alpha_2
        except (LookupError, AttributeError):
            result = None
    _COUNTRY_CACHE[key] = result
    return result


UEI_RE = re.compile(r"^[A-HJ-NP-Z0-9]{12}$")  # SAM UEI: 12 chars, no letters I or O


def looks_like_uei(value: str) -> bool:
    return bool(UEI_RE.match(value)) and not value.isdigit()
