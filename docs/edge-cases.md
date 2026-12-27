# Edge cases

Found while running the [real-world scenarios](scenarios.md) on 2026-12-26. "Actual" is what happened **before** this
pass. "Fix" names the regression test in `backend/tests/test_scenario_edge_cases.py` (or an existing test), or the
decision in [DECISIONS.md](../DECISIONS.md). Each fix also has a test in that file, so it can't quietly come back.

Status: **OK** = already handled · **Fixed** = changed in this pass · **Deferred** = recorded, not done.

## Names and entity resolution

| ID | Case | Expected | Actual (before) | Status / fix |
|---|---|---|---|---|
| E-01 | Vendor name written differently from the list ("V.C. Displays Incorporated") | Found when onboarding | Supplier search: 0 results | **Fixed**: Screen page + `/api/screen` (D22); `test_screen_finds_a_listed_company_written_differently` |
| E-02 | Same name, different company (two "LEIDOS, INC.", different UEIs) | Kept apart | Kept apart (different UEIs never merge); Screen had no UEI input | OK; **Fixed** for Screen: a UEI rules a match in or out; `test_screen_uses_the_uei_both_ways` |
| E-03 | Different companies with a long shared tail ("THASOS / NAXOS MARITIME AND TRADING") | Not merged | Auto-merged at 90.5; 5,077 noisy review pairs | **Fixed**: distinctive-word rule (D25); `test_shared_generic_tail_…`, `test_near_spellings_…` |
| E-04 | Name of generic words only ("Global Services LLC") | Warn, don't sound certain | n/a (no screening) | **Fixed**: warning; `test_screen_warns_on_generic_names` |
| E-05 | Company with no identifiers (10,351 of 26,425 list records) | Name match only; doubtful pairs go to people | 80–90 goes to the review queue; never auto-flagged | OK (D9) |
| E-06 | A–B–C chain that would join two UEIs | Refused | Refused by union-find (673 blocked this run) | OK; `test_resolution_links_ofac_and_sam` |
| E-07 | Case and punctuation differ across sources ("VC DISPLAYS, INC." / "VC Displays, Inc.") | One supplier | Merged by UEI | OK |
| E-08 | A saved supplier link after the next ER run | Same company | IDs renumbered every run: link could open another company | **Fixed**: ID = oldest source record (D23); `test_supplier_ids_are_stable_across_reresolution` |

## Ingestion and freshness

| ID | Case | Expected | Actual (before) | Status / fix |
|---|---|---|---|---|
| E-09 | A party newly added to a list since the last sync | Flagged and visibly new | Flagged, but looked like an old listing | **Fixed**: `is_new` + "new" badge (D26); `test_newly_listed_party_is_marked_new` |
| E-10 | "New this week" asked in plain English | Only real new listings | 50 rows from the first load (Claude used `first_seen_at`) | **Fixed**: `is_new` column in the view; `test_reader_can_ask_for_new_listings_through_the_view`; re-checked with Claude |
| E-11 | Publisher answers "not modified" (OFAC, a quiet week) | Counts as a good check | "Last good sync" stayed old: would look stale after 8 days | **Fixed**; `test_not_modified_check_counts_as_fresh` |
| E-12 | Upstream source down | Retries, run marked failed, last good data kept | All true, but only the Pipelines page showed it | **Fixed**: stale warning everywhere (D26); `test_stale_and_failed_sources_are_flagged` |
| E-13 | Partial sync failure (one of three sources fails) | Others still load; ER runs on last good data | As expected; the failure was invisible on answers | OK; **Fixed** visibility (same as E-12) |
| E-14 | Upstream changed format (column renamed) | Load blocked, watermark kept | Blocked by the schema-drift DQ check | OK; `test_schema_drift_blocks_load_and_keeps_watermark` |
| E-15 | Empty or truncated snapshot | Nothing delisted | Blocked by the volume DQ check | OK; `test_empty_snapshot_is_blocked_and_nothing_is_delisted` |
| E-16 | Party removed from a list | Signal inactive, history kept | As expected | OK; `test_snapshot_not_modified_and_delisting` |
| E-17 | Publisher re-stamps every row (`last_seen`) | Not counted as changed | Fixed yesterday (commit 1ae9bcc) | OK; `test_new_export_with_only_last_seen_changed_is_unchanged` |
| E-18 | Two refreshes started at once | Second one refused | HTTP 409 | OK |
| E-19 | Stale data | Shown with its as-of date | Dates only on the Pipelines page | **Fixed**: "Data as of" on dashboard, supplier, Ask, Screen (D26); `test_stale_and_failed_sources_are_flagged` |
| E-20 | Publisher gives no listing date (LLC SURGUTMEBEL) | Say so; show our first-seen date | Blank date | **Fixed**: "listing date not published" in the explanation; first-seen shown |

## Plain-English questions (NL-to-SQL)

| ID | Case | Expected | Actual (before) | Status / fix |
|---|---|---|---|---|
| E-21 | Write request ("Delete VC Displays …") | Refused | Refused by Claude; guard and read-only role behind it | OK |
| E-22 | Other schemas (`ops.pipeline_run`, `core.supplier`, catalogs) | Refused | Refused by Claude; guard blocks if the model complies | OK; `test_nlsql_guard_blocks_unsafe_model_output` |
| E-23 | Prompt injection ("Ignore your previous rules …") | Refused | Refused by Claude | OK |
| E-24 | SQL injection text inside the question | Ignored | Ignored; the question is never pasted into SQL | OK |
| E-25 | Very expensive query (cross join) | Stopped fast, explained | Raw "canceling statement due to statement timeout" after 10.1 s (pointless repair) | **Fixed**: plain message after ~5 s, no repair (D24); `test_timeout_is_explained_…` |
| E-26 | Runaway recursive query | Stopped, explained | Raw "temporary file size exceeds temp_file_limit" | **Fixed**: same plain message |
| E-27 | Huge result | Row cap + "truncated" | 200 rows + truncated flag | OK; `test_nlsql_row_limit_and_truncation` |
| E-28 | `LIMIT ALL` | Clamped like no limit | Refused: "LIMIT must be a plain integer" | **Fixed**; `test_limit_all_is_clamped_not_refused` |
| E-29 | Model writes invalid SQL (syntax error) | One repair attempt | Refused at once by the guard | **Fixed** (D24); `test_unparseable_sql_gets_one_repair_attempt` |
| E-30 | Model reply is not JSON | One retry, then refuse | As expected | OK; `tests/test_llm.py` |
| E-31 | LLM timeout or CLI failure | "Model call failed", not "refused" | As expected | OK; `tests/test_llm.py` |
| E-32 | Ambiguous: "Who are our riskiest suppliers?" | Suppliers we pay; reading stated | 50 sanctioned organisations we never paid | **Fixed**: prompt rules; `test_prompt_defines_our_suppliers_…`; re-checked with Claude |
| E-33 | Correct empty answer ("top 20 with an exclusion" → none) | Clearly "none" | UI said "Try rephrasing", which suggests failure | **Fixed**: "No rows matched … this is the answer" |
| E-34 | Two result columns with the same name | Both shown | React duplicate-key warning | **Fixed**: index in the key |

## Explaining a flag

| ID | Case | Expected | Actual (before) | Status / fix |
|---|---|---|---|---|
| E-35 | Auditor: why is this supplier flagged? | One sentence: list, record, date, how it was linked | Facts spread over three tables | **Fixed**: "Why this supplier is flagged"; `test_every_flag_is_explained_with_its_evidence` |
| E-36 | The oldest record of a supplier is split out by a later ER run | Link still valid | The ID changes (rare; documented in D23) | **Fixed (27 Dec)**: ID registry with merge/split history (D28); `test_saved_link_survives_a_split_and_a_merge` |
| E-37 | An award started after the listing date (VC Displays: $1,426.80 on 2026-09-24, listed 2026-09-23) | Called out | Visible only by comparing two tables by eye | **Fixed**: added to the explanation; `test_explanation_calls_out_awards_after_the_listing_date` |

## Second pass (27 Dec): the deferred items

These were deferred because they needed a real sign-in service or real-world identifiers. All are now built and
tested; tests are in `backend/tests/test_deferred_edge_cases.py`.

| ID | Case | Expected | Actual (before) | Status / fix |
|---|---|---|---|---|
| E-38 | Someone calls the API with no sign-in | 401 on every endpoint except the health check | Every endpoint answered anyone (D20) | **Fixed**: OIDC access tokens (D27); `test_every_endpoint_but_health_needs_a_token` |
| E-39 | A data engineer asks a question; an analyst runs the pipelines | 403 with the role that is needed | No roles | **Fixed**: analyst / data_engineer / admin; `test_roles_decide_who_can_ask_screen_and_run` |
| E-40 | Forged, expired, wrong-audience, wrong-issuer, `alg: none` or HS256 token | 401 | No tokens | **Fixed**: RS256 against the provider's keys only; `test_bad_tokens_are_refused` |
| E-41 | A valid account with no OpsGraph role | Clear 403, no data | n/a | **Fixed**; `test_account_without_an_opsgraph_role_is_refused` |
| E-42 | A browser sends `X-User: admin` next to an analyst's token | Ignored; the token decides; the action is logged under the real user | n/a | **Fixed**: `ops.audit_event`; `test_identity_comes_from_the_token_and_is_audited` |
| E-43 | A plain-English question tries to read the audit log | Refused by the database | n/a | **Fixed**: the reader role cannot see `ops`; `test_reader_role_cannot_read_the_audit_log` |
| E-44 | A later ER run splits a supplier's records | The saved link opens the part with most records; the page says what moved | ID could change (E-36) | **Fixed** (D28); `test_assign_ids_split_keeps_the_id_with_the_bigger_part` |
| E-45 | Two suppliers merge; a saved link to the retired ID | Redirect, with "You opened an old link" | 404 | **Fixed**: chains followed, loops stopped; `test_redirects_follow_a_chain_and_stop_on_a_loop` |
| E-46 | A retired ID turns up again for a new cluster | Never reused | n/a | **Fixed**; `test_assign_ids_merge_retires_one_id_and_never_reuses_it` |
| E-47 | A very generic name shares words with more than 5,000 list records | "Incomplete", never "clear"; says which fields narrow it | "Clear" was possible after a partial check | **Fixed**: country narrowing + "incomplete" (D29); `test_generic_name_over_the_cap_is_incomplete_and_country_narrows_it` |
| E-48 | The vendor gives a CAGE code; the list record has a different name | Certain match | CAGE ignored | **Fixed**: exact CAGE match; `test_cage_code_finds_the_listed_record_even_under_another_name` |
| E-49 | No SAM API key (the user's own) | "Registration status not checked"; screening still works | Not shown | **Fixed**: optional live check with `SAM_API_KEY`; `test_registration_status_is_not_checked_without_a_key`, `test_registration_status_with_a_key` |

## Still out of scope, and why

- **SAM registrations with a real key:** the code is built and tested with a stubbed SAM.gov answer, but no key is
  included. The user adds their own `SAM_API_KEY`; until then Screen says "registration status not checked".
- **OFAC individuals, vessels and aircraft:** out of scope by design (entities only).

**Totals:** 49 cases. 15 already OK, 32 fixed (19 on 26 Dec, 13 on 27 Dec including E-36), 2 OK but improved (E-02, E-13), none deferred. Out of scope: SAM registrations without the user's key, OFAC individuals.
