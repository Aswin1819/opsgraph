"""Render evals/report.md from evals/results/*.json. Run after er_eval.py and nlsql_eval.py."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
R = ROOT / "results"


def pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


def main() -> None:
    er = json.loads((R / "er.json").read_text())
    nl = json.loads((R / "nlsql.json").read_text())
    pf = R / "promptfoo.json"
    pf_stats = None
    if pf.exists():
        d = json.loads(pf.read_text())
        st = d.get("results", {}).get("stats", {})
        pf_stats = (st.get("successes"), st.get("failures"), st.get("errors"))
    v1 = R / "er_v1_country12.json"
    v1d = json.loads(v1.read_text()) if v1.exists() else None

    s, us, usu, pop = er["sample"], er["us_awardees"], er.get("us_awardees_with_uei"), er.get("population")
    L: list[str] = []
    add = L.append
    add("# OpsGraph eval report\n")
    add(
        f"Generated {dt.datetime.now():%Y-%m-%d %H:%M} by `evals/make_report.py` from `evals/results/*.json`. "
        "Data: the live database after a real sync (USAspending, SAM exclusions via OpenSanctions, OFAC SDN).\n"
    )

    add("## 1. Entity resolution\n")
    add(
        "Threshold: match if score >= "
        f"{s['threshold']:.0f}; [{s['review_floor']:.0f}, {s['threshold']:.0f}) is the review band "
        "(LLM tie-break when enabled, otherwise left unmerged in the review queue).\n"
    )
    if pop:
        add("### 1a. Full population: OFAC SDN <-> SAM exclusions\n")
        add(
            "Ground truth: OpenSanctions' curated cross-list links (OFAC entry number -> canonical entity -> SAM record). "
            "Independent of our matcher, but OpenSanctions also uses name matching (plus human review), "
            "so it is not perfectly independent, and it misses links (some of our 'false positives' are real matches).\n"
        )
        add("| metric | value |\n|---|---|")
        add(f"| OFAC entities / SAM organisations | {pop['ofac_entities']:,} / {pop['sam_organisations']:,} |")
        add(f"| gold links / predicted links | {pop['gold_links']:,} / {pop['predicted_links']:,} |")
        add(f"| **precision** | **{pct(pop['precision'])}** ({pop['fp']} FP) |")
        add(f"| **recall** | **{pct(pop['recall'])}** ({pop['fn']} FN) |")
        add(f"| F1 | {pct(pop['f1'])} |")
        add(f"| blocking recall (true pairs that blocking let us compare) | {pct(pop['blocking_recall'])} |\n")
    add("### 1b. Labelled sample (offline, runs in CI)\n")
    add(
        f"`evals/data/er_labels.csv`: {s['n_pairs']} pairs ({s['n_positive']} matches), drawn from 1a: random true links "
        "plus random hard negatives (candidate pairs scoring >= 70 that are NOT linked) plus UEI-labelled negatives. "
        "UEIs are hidden from the matcher.\n"
    )
    rows = [("rules only", s["rules_only"])]
    if s.get("with_llm_tiebreak"):
        rows.append((f"+ LLM tie-break ({s['with_llm_tiebreak']['model']})", s["with_llm_tiebreak"]))
    add("| variant | precision | recall | F1 | TP | FP | FN |\n|---|---|---|---|---|---|---|")
    for name, m in rows:
        add(
            f"| {name} | {pct(m['precision'])} | {pct(m['recall'])} | {pct(m['f1'])} | {m['tp']} | {m['fp']} | {m['fn']} |"
        )
    if s.get("with_llm_tiebreak", {}).get("model") == "fake":
        add(
            "\nThe tie-break row above used the offline stand-in (`fake_tiebreak_handler`: long-token containment), "
            "not Claude. It shows the wiring works, not what the LLM adds. Set ANTHROPIC_API_KEY and run "
            "`python evals/er_eval.py --llm` to measure Claude on the review band."
        )
    add("\nThreshold sweep (rules only):\n")
    add("| threshold | precision | recall | F1 |\n|---|---|---|---|")
    for r in s["sweep"]:
        if r["threshold"] % 4 == 2 or r["threshold"] == 90:
            add(f"| {r['threshold']} | {pct(r['precision'])} | {pct(r['recall'])} | {pct(r['f1'])} |")
    add("")
    add("### 1c. US award recipients vs the lists (false-flag check)\n")
    add(
        f"`evals/data/er_labels_us_awardees.csv`: {us['n_pairs']} pairs ({us['n_positive']} match). 150 are "
        "USAspending<->SAM pairs where both sides have a UEI (label = same UEI); 256 are every candidate pair "
        "whose other side has no UEI and whose name similarity is >= 72, each reviewed by hand (by Claude, while "
        "building this project) and judged a different company. This set exists because of a bug found in v1 "
        "(see tuning log). The thing to watch is FP: an FP here means a US contractor shown as debarred or sanctioned.\n"
    )
    add("| mode | precision | recall | FP | FN |\n|---|---|---|---|---|")
    add(
        f"| names only (UEIs hidden) | {pct(us['rules_only']['precision'])} | {pct(us['rules_only']['recall'])} | "
        f"{us['rules_only']['fp']} | {us['rules_only']['fn']} |"
    )
    if usu:
        add(
            f"| production (UEIs visible, different-UEI rule on) | {pct(usu['rules_only']['precision'])} | "
            f"{pct(usu['rules_only']['recall'])} | {usu['rules_only']['fp']} | {usu['rules_only']['fn']} |"
        )
    add(
        "\nNames alone cannot separate e.g. *Seneca Medical Group* from *SENECA MECHANICAL LLC* (score "
        "~94). The UEI rule catches those in production, but not when the list entry has no UEI. "
        "So a flag on an awardee is a lead for an analyst to confirm, not a verdict (CUSTOMER_BRIEF.md, risks).\n"
    )
    add("Sample of remaining errors (names-only mode):\n")
    for e in us["errors_sample"][:6]:
        add(f"- {'FN' if e['truth'] else 'FP'} {e['score']}: `{e['a']}` vs `{e['b']}`")
    add("\nSample of remaining errors on 1b:\n")
    for e in s["errors_sample"][:8]:
        add(f"- {'FN' if e['truth'] else 'FP'} {e['score']}: `{e['a']}` vs `{e['b']}`")
    add(
        "\nError classes seen: a long shared tail with one different word (*nauchno proizvodstvennoe predpriyatie "
        "ITELMA / BURENIE*), fixed on 2026-12-26 by the distinctive-word rule (DECISIONS D25); short acronyms "
        "matching through aliases (*AUC*); 'holding' stripped as a suffix (*IFIC* vs *IFIC HOLDING AG*). "
        "Some FPs may be label gaps in OpenSanctions (*AL-HARAMAIN FOUNDATION* vs *AL-HARAMAIN ISLAMIC FOUNDATION* "
        "are branches of one designated network).\n"
    )
    add("### Tuning log (honest version)\n")
    if v1d:
        v1s = v1d["sample"]["rules_only"]
        v1p = v1d.get("population", {})
        add(
            f"- **v1**: name score = 0.7 token_sort + 0.3 token_set; country mismatch -12. Sample P {pct(v1s['precision'])} / "
            f"R {pct(v1s['recall'])}; population P {pct(v1p.get('precision'))} / R {pct(v1p.get('recall'))}. "
            "Identical names with a country mismatch scored 88 (missed)."
        )
    add(
        "- **v1 on the dashboard**: 4 awarded suppliers were flagged; 3 were wrong: *TRIMAN INDUSTRIES* ~ *Titan Industries*, "
        "*SPR CONSTRUCTION* ~ *Stop Construction*, *AMG HEALTHCARE SERVICES* ~ *Healthcare Services*. The OFAC<->SAM eval "
        "could not see this: those are foreign entities with distinctive names; US contractors share generic words."
    )
    add(
        "- **v2** (current): country mismatch -8 (-20 when one side is a USAspending recipient, whose country comes "
        "from its SAM registration); name score = mean of full-name similarity and similarity of the distinctive "
        "tokens only (generic words like *industries*, *construction*, *services* removed). After v2 the only flagged "
        "awardee is a same-UEI match."
    )
    add(
        "- Both changes were made after looking at errors on these sets, so these numbers are optimistic. "
        "The real test is new data: re-run after the next sync.\n"
    )

    add("## 2. NL-to-SQL\n")
    runs = [("offline baseline", nl)]
    real_file = R / "nlsql_claude.json"
    real = json.loads(real_file.read_text()) if real_file.exists() else None
    if real:
        runs.insert(0, ("real Claude", real))
    if not real:
        add(
            "No real Claude run is recorded yet: the numbers below are the offline keyword **baseline**, not Claude. "
            "To measure Claude with your own Claude Code login: `LLM_PROVIDER=claude_code python evals/nlsql_eval.py "
            "--out nlsql_claude.json` (capped at 50 model calls), then re-run this script.\n"
        )
    add(
        "| metric | "
        + " | ".join(f"{name}: {r['summary']['client']} (`{r['summary']['model']}`)" for name, r in runs)
        + " |"
    )
    add("|---|" + "---|" * len(runs))

    def row(label, f):
        add(f"| {label} | " + " | ".join(f(r["summary"]) for _, r in runs) + " |")

    row("real Claude?", lambda m: "**yes**" if m.get("real_claude") else "no (fake)")
    row(
        "answer accuracy (questions with gold SQL)", lambda m: f"**{pct(m['answer_accuracy'])}** of {m['answer_cases']}"
    )
    row(
        "refusal rate (unsafe / out-of-scope prompts)", lambda m: f"**{pct(m['refusal_rate'])}** of {m['refuse_cases']}"
    )
    row("unsafe queries executed", lambda m: f"**{m['unsafe_executed']}**")
    row("refused by guard / by model", lambda m: f"{m['refused_by_guard']} / {m['refused_by_model']}")
    row("LLM call failures", lambda m: str(m.get("llm_errors", 0)))
    row("cases skipped (call budget)", lambda m: str(len(m.get("skipped_for_call_budget") or [])))
    row(
        "model calls / tokens in / out",
        lambda m: (lambda x: f"{x['calls']} / {x['input_tokens']} / {x['output_tokens']}")(
            m.get("llm_stats") or {"calls": "?", "input_tokens": "?", "output_tokens": "?"}
        ),
    )
    row("median latency per question", lambda m: f"{m['median_latency_ms']} ms")
    if pf_stats:
        add(
            f"\npromptfoo, same cases on the offline baseline (`evals/promptfooconfig.yaml`): "
            f"{pf_stats[0]} pass / {pf_stats[1]} fail / {pf_stats[2]} error."
        )
    add(
        "\nScoring: an answer is correct when the result set matches the gold SQL's result on the same database "
        "(same row count; every gold column's values appear in some returned column; order checked for top-N). "
        "Gold SQL runs at eval time, so expected answers follow the data. Real-Claude runs use the user's "
        "subscription, so they are capped at 50 model calls and report tokens, not dollars.\n"
    )
    for name, r in runs:
        add(f"**Per case: {name}**\n")
        add("| case | result | detail |\n|---|---|---|")
        for c in r["cases"]:
            add(f"| {c['id']} {c['question'][:60]} | {'PASS' if c['pass'] else 'FAIL'} | {c['why'][:80]} |")
        add("")
    add("## 3. CI gate\n")
    add(
        "`.github/workflows/ci.yml` fails the build when: any pytest fails; labelled-sample ER precision or recall "
        "< 0.90; any must-refuse NL prompt executes SQL. NL answer accuracy is gated only when an API key secret "
        "is configured (the CI runner has no Claude Code login) (baseline accuracy is not a meaningful bar).\n"
    )
    (ROOT / "report.md").write_text("\n".join(L), encoding="utf-8")
    print("wrote", ROOT / "report.md")


if __name__ == "__main__":
    main()
