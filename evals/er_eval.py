"""Entity-resolution evaluation.

Two views, both written to evals/results/er.json:

A. Labelled sample (evals/data/er_labels.csv, 600 pairs, offline, runs in CI)
   Pairwise precision / recall / F1 of `score_pair` + `decide`, swept across
   thresholds. UEIs are hidden from the matcher so it must decide on names and
   locations (otherwise the UEI-labelled negatives would be trivially right).

B. Full population (needs the synced + resolved database)
   Every OFAC entity vs every SAM-exclusion organisation, compared with the
   9k+ OpenSanctions links: cluster-level precision / recall, and blocking recall
   (share of true pairs that blocking even let us compare).

Usage: python evals/er_eval.py [--offline] [--llm]
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "backend"))

from opsgraph.config import get_settings  # noqa: E402
from opsgraph.er.blocking import Rec, candidate_pairs  # noqa: E402
from opsgraph.er.match import decide, score_pair  # noqa: E402

RESULTS = ROOT / "results"


def prf(tp: int, fp: int, fn: int) -> dict:
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return {"precision": round(p, 4), "recall": round(r, 4), "f1": round(f, 4), "tp": tp, "fp": fp, "fn": fn}


def load_labels(fname: str = "er_labels.csv", hide_uei: bool = True) -> list[tuple[Rec, Rec, bool, str]]:
    out = []
    with (ROOT / "data" / fname).open(encoding="utf-8") as f:
        for i, row in enumerate(csv.DictReader(f)):
            recs = []
            for side, rid in (("a", 2 * i), ("b", 2 * i + 1)):
                recs.append(
                    Rec(
                        rid,
                        row[f"{side}_source"],
                        row[f"{side}_name"],
                        [x for x in row[f"{side}_aliases"].split("|") if x],
                        None if hide_uei else (row[f"{side}_uei"] or None),
                        row[f"{side}_country"] or None,
                        row[f"{side}_state"] or None,
                    )
                )
            out.append((recs[0], recs[1], row["is_match"] == "1", row["label_source"]))
    return out


def eval_sample(use_llm: bool, fname: str = "er_labels.csv", hide_uei: bool = True) -> dict:
    s = get_settings()
    labels = load_labels(fname, hide_uei)
    scored = [(score_pair(a, b), truth, a, b) for a, b, truth, _ in labels]
    sweep = []
    for t in range(70, 101, 2):
        tp = sum(1 for ps, y, *_ in scored if ps.score >= t and y)
        fp = sum(1 for ps, y, *_ in scored if ps.score >= t and not y)
        fn = sum(1 for ps, y, *_ in scored if ps.score < t and y)
        sweep.append({"threshold": t, **prf(tp, fp, fn)})

    def run(llm) -> tuple[dict, list[dict]]:
        tp = fp = fn = 0
        errors = []
        for ps, y, a, b in scored:
            v = decide(ps, s.er_match_threshold, s.er_review_floor)
            if v == "review":
                if llm is not None:
                    from opsgraph.er.tiebreak import llm_same_entity

                    v = "match" if llm_same_entity(llm, a, b)[0] else "no_match"
                else:
                    v = "no_match"
            pred = v == "match"
            tp += pred and y
            fp += pred and not y
            fn += (not pred) and y
            if pred != y:
                errors.append(
                    {
                        "truth": y,
                        "score": round(ps.score, 1),
                        "a": a.name,
                        "b": b.name,
                        "a_country": a.country,
                        "b_country": b.country,
                        "reason": ps.reason,
                    }
                )
        return prf(tp, fp, fn), errors

    configured, errors = run(None)
    out = {
        "n_pairs": len(labels),
        "n_positive": sum(1 for *_, y, _ in labels if y),
        "threshold": s.er_match_threshold,
        "review_floor": s.er_review_floor,
        "rules_only": configured,
        "sweep": sweep,
        "errors_sample": errors[:40],
    }
    if use_llm:
        from opsgraph.er.tiebreak import fake_tiebreak_handler
        from opsgraph.llm import get_llm

        llm = get_llm(s, fake_handler=fake_tiebreak_handler, purpose="bulk")
        t0 = time.time()
        with_llm, _ = run(llm)
        out["with_llm_tiebreak"] = {**with_llm, "model": llm.model, "seconds": round(time.time() - t0, 1)}
    return out


def eval_population() -> dict:
    from opsgraph.db import connect
    from opsgraph.er.resolve import load_records

    links = {
        r["ent_num"]: r["canonical_id"] for r in csv.DictReader((ROOT / "data" / "ofac_to_opensanctions.csv").open())
    }
    with connect() as conn:
        rows = conn.execute("""SELECT source_entity_id, source, source_key, supplier_id FROM core.source_entity
                               WHERE source IN ('ofac_sdn','sam_exclusions')""").fetchall()
        recs = [r for r in load_records(conn) if r.source in ("ofac_sdn", "sam_exclusions")]
    key = {r["source_entity_id"]: r["source_key"] for r in rows}
    sam_by_key = {r["source_key"]: r["source_entity_id"] for r in rows if r["source"] == "sam_exclusions"}
    ofac = [r for r in rows if r["source"] == "ofac_sdn"]
    gold = {
        (o["source_entity_id"], sam_by_key[links[o["source_key"]]])
        for o in ofac
        if links.get(o["source_key"]) in sam_by_key
    }
    # predicted cross-list pairs = OFAC and SAM records that ER put in the same supplier
    by_sup: dict[int, dict[str, list[int]]] = {}
    for r in rows:
        by_sup.setdefault(r["supplier_id"], {"ofac_sdn": [], "sam_exclusions": []})[r["source"]].append(
            r["source_entity_id"]
        )
    pred = {(o, s_) for g in by_sup.values() for o in g["ofac_sdn"] for s_ in g["sam_exclusions"]}
    tp = len(pred & gold)
    pairs, _ = candidate_pairs(recs)
    cand = {(a, b) if key[a].isdigit() else (b, a) for a, b in pairs}
    blocked_in = len(gold & cand)
    return {
        "ofac_entities": len(ofac),
        "sam_organisations": len(sam_by_key),
        "gold_links": len(gold),
        "predicted_links": len(pred),
        **prf(tp, len(pred) - tp, len(gold) - tp),
        "blocking_recall": round(blocked_in / len(gold), 4) if gold else None,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true", help="labelled sample only (no database)")
    ap.add_argument("--llm", action="store_true", help="also evaluate with the LLM tie-breaker")
    ap.add_argument("--min-precision", type=float, default=0.0, help="CI gate on the labelled sample")
    ap.add_argument("--min-recall", type=float, default=0.0, help="CI gate on the labelled sample")
    a = ap.parse_args()
    RESULTS.mkdir(exist_ok=True)
    out = {
        "sample": eval_sample(a.llm),
        # Second set: US award recipients vs the lists. Few positives by nature (a debarred
        # firm rarely holds a fresh award), so what it measures is FALSE FLAGS: fp below.
        "us_awardees": eval_sample(a.llm, "er_labels_us_awardees.csv"),
        # Same pairs, UEIs visible: what production does (the different-UEI rule applies).
        "us_awardees_with_uei": eval_sample(False, "er_labels_us_awardees.csv", hide_uei=False),
    }
    if not a.offline:
        out["population"] = eval_population()
    (RESULTS / "er.json").write_text(json.dumps(out, indent=2))
    print(json.dumps({k: (v.get("rules_only") if "rules_only" in v else v) for k, v in out.items()}, indent=2))
    m = out["sample"]["rules_only"]
    if m["precision"] < a.min_precision or m["recall"] < a.min_recall:
        print(
            f"GATE FAILED: precision {m['precision']} / recall {m['recall']} below {a.min_precision} / {a.min_recall}"
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
