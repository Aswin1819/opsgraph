"""Build the entity-resolution ground truth (run once; outputs are committed).

Where do labels come from? Hand-labelling 26k records is not possible, so we use two
independent signals that do NOT come from our matcher:

1. OpenSanctions cross-list links (positives AND negatives, OFAC <-> SAM exclusions).
   OpenSanctions de-duplicates entities across ~300 sanctions lists with an
   automated matcher plus human review. Its OFAC export lists, for every canonical
   entity, the OFAC entry numbers it absorbed ("referents": ofac-12345). Our SAM
   exclusion records are keyed by the same canonical IDs. So:
       OFAC ent_num -> canonical id == SAM record id   =>  same entity.
   Caveat: OpenSanctions' own linking is incomplete, so some "false positives" we
   report may be true matches it missed. evals/report.md quantifies this with a
   hand-checked sample.

2. UEI equality (negatives, USAspending <-> SAM exclusions). Both sides carry a UEI;
   a name-alike pair with different UEIs is a hard negative. The matcher is
   evaluated with UEIs hidden, so it has to tell them apart by name/location alone.

Outputs
  evals/data/ofac_to_opensanctions.csv   ent_num -> canonical id  (full-population eval)
  evals/data/er_labels.csv               stratified sample of labelled pairs (offline/CI eval)

Usage (needs a synced + resolved database):
  python evals/build_er_labels.py
"""

from __future__ import annotations

import csv
import json
import random
import re
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "backend"))

from opsgraph.db import connect  # noqa: E402
from opsgraph.er.blocking import candidate_pairs  # noqa: E402
from opsgraph.er.match import score_pair  # noqa: E402
from opsgraph.er.resolve import load_records  # noqa: E402

FTM_URL = "https://data.opensanctions.org/datasets/latest/us_ofac_sdn/entities.ftm.json"
DATA = ROOT / "data"
random.seed(7)


def download_links() -> dict[str, str]:
    out: dict[str, str] = {}
    with httpx.stream("GET", FTM_URL, timeout=300, follow_redirects=True) as resp:
        resp.raise_for_status()
        for line in resp.iter_lines():
            if not line.strip():
                continue
            e = json.loads(line)
            if e.get("schema") not in {"Organization", "Company", "LegalEntity"}:
                continue
            for ref in [e["id"], *e.get("referents", [])]:
                m = re.fullmatch(r"ofac-(\d+)", ref)
                if m:
                    out[m.group(1)] = e["id"]
    return out


def main() -> None:
    DATA.mkdir(exist_ok=True)
    links_path = DATA / "ofac_to_opensanctions.csv"
    if links_path.exists():
        links = {r["ent_num"]: r["canonical_id"] for r in csv.DictReader(links_path.open())}
    else:
        links = download_links()
        with links_path.open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["ent_num", "canonical_id"])
            w.writerows(sorted(links.items()))
    print(f"{len(links)} OFAC -> OpenSanctions links")

    with connect() as conn:
        keys = {
            r["source_entity_id"]: r["source_key"]
            for r in conn.execute("SELECT source_entity_id, source_key FROM core.source_entity")
        }
        recs = load_records(conn)
    by_id = {r.id: r for r in recs}
    pairs, _ = candidate_pairs(recs)

    def label(a, b) -> tuple[bool | None, str]:
        s = {a.source: a, b.source: b}
        if set(s) == {"ofac_sdn", "sam_exclusions"}:
            return links.get(keys[s["ofac_sdn"].id]) == keys[s["sam_exclusions"].id], "opensanctions"
        if set(s) == {"usaspending", "sam_exclusions"} and a.uei and b.uei:
            return a.uei == b.uei, "uei"
        return None, ""

    # Positives straight from the links (not from our candidates), so blocking misses are included.
    sam_by_key = {keys[r.id]: r for r in recs if r.source == "sam_exclusions"}
    ofac_by_key = {keys[r.id]: r for r in recs if r.source == "ofac_sdn"}
    gold_pos = [(ofac_by_key[e], sam_by_key[c]) for e, c in links.items() if e in ofac_by_key and c in sam_by_key]
    hard_neg, uei_neg = [], []
    for a_id, b_id in pairs:
        a, b = by_id[a_id], by_id[b_id]
        lab, src = label(a, b)
        if lab is False:
            s = score_pair(a if src != "uei" else _no_uei(a), b if src != "uei" else _no_uei(b)).score
            if s >= 70:
                (uei_neg if src == "uei" else hard_neg).append((a, b, s))
    print(
        f"gold positives {len(gold_pos)}, hard negatives (score>=70) {len(hard_neg)} opensanctions, {len(uei_neg)} uei"
    )

    sample = [(a, b, True, "opensanctions") for a, b in random.sample(gold_pos, min(300, len(gold_pos)))]
    sample += [(a, b, False, "opensanctions") for a, b, _ in random.sample(hard_neg, min(250, len(hard_neg)))]
    sample += [(a, b, False, "uei") for a, b, _ in random.sample(uei_neg, min(50, len(uei_neg)))]
    random.shuffle(sample)
    cols = ["name", "aliases", "uei", "country", "state", "source"]
    with (DATA / "er_labels.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([f"a_{c}" for c in cols] + [f"b_{c}" for c in cols] + ["is_match", "label_source"])
        for a, b, lab, src in sample:
            row = []
            for r in (a, b):
                row += [r.name, "|".join(r.aliases[:10]), r.uei or "", r.country or "", r.state or "", r.source]
            w.writerow([*row, int(lab), src])
    print(f"wrote {len(sample)} labelled pairs to {DATA / 'er_labels.csv'}")


def _no_uei(r):
    from dataclasses import replace

    return replace(r, uei=None)


if __name__ == "__main__":
    main()
