# Learning OpsGraph

This file is for you, the person who will explain this project in an interview without notes. Read the code in this
order, do the exercises with AI turned off, and you should be able to rebuild any module on a whiteboard.

## 1. Reading order (about 3 hours)

| # | file | what to take away | time |
|---|---|---|---|
| 1 | `README.md`, `CUSTOMER_BRIEF.md` | the problem in one sentence; who pays and why | 15m |
| 2 | `backend/opsgraph/schema.sql` | the four layers (`ops` / `raw` / `core` / `analytics`); why `source_entity` and `supplier` are separate tables; the reader role at the bottom | 25m |
| 3 | `backend/opsgraph/http.py` | retries: which statuses, Retry-After vs exponential backoff with full jitter, why `sleep` is injectable | 10m |
| 4 | `backend/opsgraph/ingest/base.py` | **the core loop**: watermark → fetch → DQ → hash diff → map → advance watermark. Every failure path keeps the old watermark | 30m |
| 5 | `backend/opsgraph/dq.py` | four checks; why only a missing *required* field blocks the load | 10m |
| 6 | `ingest/usaspending.py` → `sam_exclusions.py` → `ofac.py` → `keyed.py` | three incremental strategies (day/page cursor, dataset version, HTTP 304); parsing real messy formats | 35m |
| 7 | `er/normalize.py` → `er/blocking.py` → `er/match.py` → `er/resolve.py` | normalise → block → score → decide → cluster (union-find with a UEI guard) | 40m |
| 8 | `evals/build_er_labels.py`, `evals/er_eval.py`, `evals/report.md` §1 | where ground truth came from; full population vs sample; the v1 → v2 tuning log | 20m |
| 9 | `llm.py` → `nlsql/prompt.py` → `nlsql/guard.py` → `nlsql/service.py` → `nlsql/fake.py` | the three LLM providers (Claude Code login, API, fake); the four guardrail layers; the repair loop; why the fake is a baseline and not a lookup table | 30m |
| 10 | `api.py`, then `web/app/page.tsx` and `web/app/ask/page.tsx` | thin API over views; the UI shows the SQL | 15m |
| 11 | `backend/tests/test_db.py` | how each claim above is proven: drift blocks the load, delisting deactivates signals, the reader role can't write even with the guard bypassed | 20m |

## 2. Key decisions and why (say these out loud)
1. **Keep raw payloads (JSONB) plus a content hash.** Re-mapping never needs a re-download, and change detection works
   for any source: `new / changed / unchanged` per run comes from comparing hashes.
2. **Watermarks are per source, and each source picks its own change signal.** APIs give a date filter, files give a
   version or `Last-Modified`. There is no universal "incremental" setting.
3. **USAspending reads one day per window with a (day, page) cursor.** A multi-day window plus a page cap never
   advances on a busy day. You only see this bug at real volume (the first real run hit 3,000 rows in one day).
4. **ER compares pairs across sources only, and UEI is a hard constraint.** Each source is already deduplicated, so
   we don't redo the publishers' work. A UEI is a federal identifier, so two different ones mean two companies,
   even through a chain A–B–C (union-find refuses that merge).
5. **Precision before recall, review band in between.** A false match accuses a real contractor. The 80–90 band goes
   to a human queue or an optional LLM tie-breaker.
6. **Generic words must not carry a match.** v1 flagged *TRIMAN INDUSTRIES* as *Titan Industries* (score 91).
   The fix scores the distinctive tokens separately. The lesson: **the eval set must look like production
   traffic**. Our first eval (OFAC↔SAM, foreign names) could not have caught a US-contractor bug.
7. **NL-to-SQL runs over views, not tables, through four layers.** The prompt helps; the AST guard explains; the DB
   role enforces; the timeout bounds the cost. Only the role still holds if your Python has a bug.
8. **A fake LLM is a baseline, not an oracle.** If the offline client returned the gold SQL, the eval would be a tautology.

## 3. Exercises: rebuild without AI
Do each one in a scratch branch with AI assistance off. The tests tell you when you're done.

1. **Retry client (45 min).** Delete the body of `RetryingClient.request` and `backoff` in `http.py`. Re-implement
   it. Done when `pytest -k "retry or backoff or transport or 4xx or budget"` passes.
2. **Pipeline runner (90 min).** Delete `run_source` and `_upsert_raw` in `ingest/base.py`. Rebuild them from the
   docstring. Done when `pytest tests/test_db.py -k "incremental or drift or error or snapshot"` passes.
3. **Union-find with a constraint (30 min).** Rewrite `UnionFind` in `er/resolve.py` from memory, with path
   compression and the UEI-set check. Done when `pytest -k union_find` passes and `opsgraph resolve` reports a
   similar `merges_blocked_by_uei_rule`.
4. **SQL guard (60 min).** Delete `check_sql` in `nlsql/guard.py`. Rebuild it with sqlglot: one statement,
   `exp.Query` only, forbidden nodes, function denylist, table allowlist with CTE names, LIMIT clamp. Done when
   `pytest -k "guard or nlsql"` passes. Then add a test for a bypass you think of yourself.

## 4. Bugs to inject and debug
Inject one, run the stated command, and watch which test or metric catches it. If nothing catches it, write the test.

| # | inject this bug | what should catch it |
|---|---|---|
| 1 | in `base.py`, advance the watermark even when DQ blocks the load | `test_schema_drift_blocks_load_and_keeps_watermark` |
| 2 | in `usaspending.py`, resume at `wm["page"]` instead of `page - 1` | nothing! Explain why, then write a test that drops one row between runs |
| 3 | in `match.py`, delete the `hard_no` branch for different UEIs | `test_different_ueis_never_match`; the population eval FP count |
| 4 | in `UnionFind.union`, remove the UEI-set check | `test_resolution_links_ofac_and_sam` (no supplier holds two UEIs) |
| 5 | in `normalize.py`, remove the dotted-initials line | `test_normalize_name[Société Générale S.A.]` (this was a real bug) |
| 6 | in `guard.py`, skip tables whose name matches a CTE even when schema-qualified (`core.x`) | write a test: `WITH supplier AS (...) SELECT * FROM core.supplier` |
| 7 | in `schema.sql`, `GRANT SELECT ON ALL TABLES IN SCHEMA core TO opsgraph_reader` | `test_reader_role_cannot_write_even_if_guard_is_bypassed` |
| 8 | in `sam_exclusions.py`, mark `Inactive` signals as active | dashboard risk levels shift; write a parser test first |
| 9 | in `ofac.py`, decode the CSV as UTF-8 instead of latin-1 | `pytest -k ofac` (UnicodeDecodeError on real names) |
| 10 | in `api.py`, drop the Decimal→float conversion | `test_api_endpoints` (award_total becomes a string), and the UI breaks |

## 5. SQL drills on this schema
Write each query against the database (`psql -h 127.0.0.1 -p 5502 -U opsgraph`), then compare with the hint.

1. Suppliers that appear in all of `usaspending`, `sam_exclusions` and `ofac_sdn`.
   *Hint:* `core.supplier.sources @> ARRAY[...]`.
2. For each agency, the share of award dollars going to suppliers with any risk signal (active or not).
   *Hint:* join `analytics.awards` to `analytics.suppliers` and use `sum(...) FILTER (WHERE ...)`.
3. The 10 ER decisions with the highest score that were **blocked** by the UEI rule. Show both names and sources.
   *Hint:* `core.er_decision.reason LIKE '%blocked%'`.
4. Pipeline health: per source, the last successful run, rows inserted in the last 7 days, and the number of
   non-pass DQ results ever. *Hint:* `DISTINCT ON (source)` plus lateral subqueries.
5. Awards whose recipient's exclusion `listed_on` date is **before** the award `start_date` (the case that matters).
   *Hint:* `core.award` → `core.source_entity` (recipient) → same `supplier_id` → `core.risk_signal`.
   (VC DISPLAYS' awards today predate its listing, so expect 0 rows. Explain why that is good news.)
6. Window function: each supplier's largest award and its rank within the awarding agency.
   *Hint:* `rank() OVER (PARTITION BY agency ORDER BY amount DESC)`.
7. Explain this plan: `EXPLAIN ANALYZE SELECT * FROM analytics.suppliers WHERE risk_level = 'high'`. Why is it slow,
   and would a materialized view help? What would you need to refresh, and when?
8. Data quality in SQL: count USAspending raw payloads where `payload->'Recipient Location'->>'state_code'` is null
   but the country is USA.

## 6. Interview questions to rehearse
- "Your ER says 95% precision. Precision against what?" (OpenSanctions links, its caveats, the US-awardee set, and why
  you built the second set.)
- "What happens if USAspending renames `Award Amount` tomorrow?" (Schema drift fails, the load is blocked, the
  watermark is unchanged, and the alert shows on the Pipelines page; a test covers it.)
- "How do you stop the LLM from dropping a table?" (Four layers, and which one you'd keep if you could keep only one.)
- "Why not just ask the LLM to do entity resolution?" (Cost at 300k pairs, determinism, auditability. The LLM gets
  only the ambiguous band.)
- "What would you build next for this customer?" (Stable supplier IDs, an ownership graph, alerts on newly listed
  parties we already pay, analyst feedback on the review queue feeding back into labels.)
