# Decisions

Each decision a user would normally make, scored and decided so work could continue. Format: options → pick → why.
Scores are 1–5 (higher is better) on the criteria that mattered for that decision.

## D1. Where SAM exclusions come from without a key
| option | no key | official | licence | freshness | total |
|---|---|---|---|---|---|
| SAM.gov exclusions API / extract | 1 (needs api.data.gov key) | 5 | 5 | 5 | 16 |
| **OpenSanctions mirror `us_sam_exclusions`** | 5 | 3 (republished daily) | 3 (CC BY-NC) | 4 | **15** |
| Skip exclusions | 5 | — | 5 | — | low value |

**Pick:** OpenSanctions mirror for the default run, and the official API when `SAM_API_KEY` is set (adapter
`ingest/keyed.py` covers SAM *entity* data; an official exclusions adapter is a short follow-up with the same shape).
**Why:** the task needs ≥2 live sources without keys. The mirror also carries OpenSanctions' canonical IDs,
which gave us independent ER ground truth (D6). **Risk:** CC BY-NC means non-commercial use only. A paid
deployment needs the official extract or an OpenSanctions licence. This is listed in CUSTOMER_BRIEF.md risks.

## D2. Third no-key source
**Pick:** OFAC SDN (US Treasury CSV files). No key, official, changes weekly, and it overlaps heavily with SAM
exclusions (9.2k shared entities). That overlap is what makes entity resolution measurable.
Rejected: trade.gov Consolidated Screening List (needs a subscription key now); SEC EDGAR (its User-Agent must
carry a contact email, and we don't send personal details to outside services).

## D3. Postgres without Docker on Windows
Docker is not installed on this machine. Options: SQLite fallback (5 portability, 1 fidelity: no roles, no
read-only transactions, so it would test none of the guardrails); a manual Postgres install (needs admin and
user action); **`pgserver` wheel** (real Postgres 16 binaries from pip). **Pick: pgserver.** `scripts/local_pg.py`
runs it on port 5502 with the same credentials as docker-compose, and the tests use it for throwaway servers.
*Later:* Docker was installed afterwards and the compose path now passes end to end (build, health checks, a full
ingestion and entity-resolution run, API and web checks). pgserver stays the path the tests use.

## D4. Incremental sync strategy per source
| source | change signal | watermark |
|---|---|---|
| USAspending | `last_modified_date` filter, ONE day per window, paged | `{"date", "page"}` of the next page to read |
| SAM exclusions (mirror) | dataset `updated_at` in index.json | version string; same version → skip the 28 MB download |
| OFAC SDN | HTTP `Last-Modified` | header value, sent back as `If-Modified-Since` (304 → skip) |
| all | row content hash in `raw.record` | new / changed / unchanged counted per run |

Why single-day windows for USAspending: one busy day has tens of thousands of modified contracts. A multi-day
window with a page cap would re-read the same first pages forever and never advance. Within a day we sort by
amount, largest first: order doesn't affect completeness, and if the page budget runs out we hold the most
material awards. On resume we re-read one page to cover rows that shifted (tested).
Snapshot sources also handle **delisting**: a record missing from a new snapshot keeps its history, but its
signals become inactive.

## D5. Data-quality failures: block or warn?
**Pick:** warn for nulls, duplicates, new fields and volume drops. **Block** the load (watermark unchanged, run marked
failed) only when a *required* field disappears from the source schema. A silent schema change is the one
failure that corrupts downstream data without anyone noticing. The others are visible in the UI and recoverable.

## D6. ER ground truth
Hand-labelling at scale was not possible. **Pick:** (a) OpenSanctions' curated cross-list links (OFAC entry → canonical
entity → SAM record): 9,234 true pairs over the full population plus a 600-pair frozen sample for CI;
(b) UEI equality for USAspending↔SAM pairs where both sides carry a UEI (the matcher never sees the UEI);
(c) 256 hand-reviewed US-awardee look-alike pairs, added after a false-flag bug (see evals/report.md tuning log).
**Caveat:** OpenSanctions also links partly by name, so (a) is not fully independent. It also misses some links,
so a few of our "false positives" are real matches. The report says this explicitly.

## D7. ER: full rebuild vs incremental
**Pick:** full rebuild of `core.supplier` on every run (about 60 s for 28k records). It is always consistent and
easy to reason about. **Cost:** `supplier_id` values change between runs, so saved links go stale. Fix when needed:
derive a stable ID from the cluster's best key (UEI, else the lowest source key).

## D8. ER cross-source only
**Pick:** compare pairs across sources only. Each source is already deduplicated inside itself (USAspending by UEI,
OpenSanctions and OFAC by their own IDs). This cuts the candidate pairs and avoids re-deciding what the
publishers already decided. Two hard rules on top: different UEIs never match, and union-find refuses a merge that
would put two UEIs in one cluster (A–B–C chains). That second rule blocked about 1.3k transitive merges.

## D9. Threshold 90, review band 80–90
On the labelled sample, recall stays at 100% down to threshold 70 and precision climbs until 98 (report §1b).
90 is where precision is ≥ 97% with no recall loss. The 80–90 band goes to the LLM tie-breaker when
`ER_USE_LLM_TIEBREAK=true`, otherwise to the review queue on the ER page. Precision-first, because a false
match tells an analyst that a real US contractor is debarred.

## D10. NL-to-SQL guardrails: why four layers
The prompt (the model refuses) → a sqlglot AST check (one SELECT; allowlisted `analytics.*` views; denylisted
functions such as `pg_sleep` and `current_setting`; no `INTO` or `FOR UPDATE`; LIMIT clamped) → the
`opsgraph_reader` role (SELECT on analytics only) → a read-only session with a 5 s timeout. Only the guard
gives a precise message, and only the role still holds if the guard has a bug. A test checks the role directly
by bypassing the guard.
The model sees **views**, not core tables: friendlier columns, joins already done, and the internal schema can
change without breaking prompts. A test checks that the prompt's schema description matches the views.

## D11. Offline LLM client = keyword baseline, not a lookup table
A fake that returns gold SQL for known questions would score 100% and mean nothing. A dozen regex templates
make an honest baseline (18.5%) and still exercise the full path. For "delete…" questions the fake
deliberately emits unsafe SQL, so the guard (not the model) must stop it.

## D12. Evals framework: promptfoo (not Langfuse)
| | runs offline in CI | no account/server | viewer | fits pytest-style gates |
|---|---|---|---|---|
| **promptfoo** | 5 | 5 | 4 | 4 |
| Langfuse | 2 (needs a server or cloud keys) | 2 | 5 | 3 |
**Pick:** promptfoo with a Python provider that calls the real `NLSQLService` (guard and role included), so it
measures the system rather than the bare model. A small Python runner (`evals/nlsql_eval.py`) uses the same
YAML cases and scoring for the CI gate and the report. promptfoo agreed with it (13/35 on the baseline).

## D13. Frontend data fetching
Client components with `fetch`, and Next rewrites `/api/*` → FastAPI. There is no CORS and no server-side data
layer to explain. The trade-off: `API_URL` is fixed at build time (it's documented, and docker-compose passes it
as a build arg).

## D14. CI gating
Every push: pytest; ER sample P/R ≥ 0.90; zero unsafe NL executions. NL **accuracy** is gated (≥ 0.80) only in the
weekly/manual `live-eval` job, and only when the `ANTHROPIC_API_KEY` secret exists. Gating on the baseline's
accuracy would only measure the regexes.

## D15. Local LLM = the user's Claude Code login, not an API key
For local testing the user wants to spend their Claude subscription, not a metered API key.
| | no key needed | same code path as prod | offline tests | effort |
|---|---|---|---|---|
| **`claude -p` subprocess** | 5 | 4 (same prompts, same guard) | 5 (runner is injectable) | 5 (no new dependency) |
| `claude-agent-sdk` package | 5 | 4 | 4 | 3 (new dependency, async API) |
| API key only | 1 | 5 | 5 | 5 |
**Pick:** a `ClaudeCodeClient` that runs `claude -p --output-format json --max-turns 1 --tools ""` with the prompt
on stdin, in an empty temp dir, with no MCP servers or user settings. The child env drops `CLAUDECODE` (nested-launch
guard) and `ANTHROPIC_API_KEY` (so it can never bill a key); `CLAUDE_CODE_OAUTH_TOKEN` passes through. `--bare` is
NOT used: it ignores the OAuth login. `is_error: true` raises `LLMError`; NL-to-SQL reports it as `llm_error`, never
as a model refusal, so a dead login cannot pass for a safe refusal. Structured replies are validated and retried once
on invalid JSON (`complete_json`). Default model `opus`; `sonnet` for the ER tie-breaker's many small calls. Real eval
runs are capped at 50 calls and record tokens, not dollars. `LLM_PROVIDER=auto` picks Claude Code when the CLI is on
PATH, so Docker and CI (no CLI) fall back to the API key or the fake. The API-key path stays for later.

## D16. SQL guard: allowlist functions, don't denylist them
An independent review found the prefix denylist (`pg_`, `set_config`, ...) let through functions that run SQL passed
as a string (`ts_stat`, `ts_rewrite`), read any table by name (`table_to_xml`, `schema_to_xml`), or build huge values
(`repeat`). Postgres has thousands of functions, so a denylist can't be complete.
| | blocks unknown risky functions | false refusals | effort |
|---|---|---|---|
| **allowlist of ~90 analytics functions** | 5 | 4 (54/54 gold + Claude queries still pass) | 4 |
| bigger denylist | 2 | 5 | 5 |
| rely on DB grants only | 3 (catalog still readable) | 5 | 5 |
**Pick:** the allowlist, plus: `LATERAL` only around a subquery, at least one real analytics table (no CTE-only
queries), bare session keywords (`user`, `current_user`) refused, and tokenizer errors are refusals rather than 500s.
At the DB layer: `EXECUTE` on the SQL-string and table-to-XML functions is revoked from `PUBLIC`, `TEMP` is revoked,
and the reader role gets `search_path = analytics`, `temp_file_limit` and `idle_in_transaction_session_timeout`.
The reader's password now comes from `READER_DATABASE_URL`, not a constant. Every bypass from the review is a test.

## D17. Data-quality failures that would destroy state now block the load
A truncated sanctions download used to pass DQ (volume only warned), mark every party as delisted, and, because a
re-listed record had the same hash, never re-activate them. Now: an empty full snapshot, or one below 50% of the
previous count, **fails and blocks**; a 20%+ null rate on a required field blocks; and a re-appearing record always
goes back through `to_core`, so its risk signals come back. Real history had no DQ alerts, so nothing real is blocked.

## D18. USAspending late arrivals: re-check the top of recent days
USAspending loads awards for days the walk has already passed. A full re-scan of busy days would stall the walk
(the reason for one-day windows, D4). **Pick:** each run first re-reads page 1 (the 100 largest awards) of the last
`USASPENDING_LOOKBACK_DAYS` (3) days, then continues the walk with the remaining page budget. Late large awards are
caught; a late small award on a page already passed can still be missed. That trade-off is stated, not hidden.

## D19. Web design system
All the portfolio projects share one look: Tailwind v4 with CSS-variable tokens (shadcn/ui conventions), Radix
primitives, Inter (self-hosted via `@fontsource-variable`, so builds work offline and in Docker), slate neutrals,
green/amber/red/blue for success/warning/danger/info, and **indigo** as this project's accent. Light and dark
themes, AA contrast checked for every text/badge pair. TypeScript is pinned to 6.0 because `eslint-config-next`'s
TypeScript rules don't support TS 7 yet; moving back is a one-line change once they do.

## D20. Deployment exposure
The API has no authentication (it's a single-analyst demo). Compose therefore publishes every port on `127.0.0.1`
only (the Postgres image's user is a superuser), the API image runs as a non-root user, `/api/ask` runs at most two
questions at once (429 otherwise), and the Anthropic client has a 60 s timeout. A shared deployment would need auth
on `/api/ask` and `/api/pipelines/run` first; that is listed as the first production gap.
*Update (D27): sign-in is now built. Every endpoint except `/api/health` needs an OIDC access token.*

## D21. Design-plugin audit: keep the shared system, adopt its rules
The UI was audited with the `ui-ux-pro-max` skills (UX rules, `design-system`, `ui-styling`).

| Option | Pros | Cons | Score |
|---|---|---|---|
| Adopt the skill's generated look (glassmorphism, Fira Sans/Code, green accent) | its own "analytics dashboard" match | breaks the portfolio's shared system; blur hurts contrast in dense tables | 2/5 |
| **Keep the shared system (slate, Inter, indigo, semantic colours) and apply the skill's rules** | consistent across projects; fixes real issues | the token file stays two layers (semantic + Tailwind mapping), not three | **5/5** |

Applied from its rules:
- **Tap tooltips:** help tooltips now also open on tap. Radix tooltips are hover/focus only.
- **Target size:** the (i) target is now 24 px, the WCAG 2.2 minimum.
- **Reduced motion:** there is now a global `prefers-reduced-motion` rule.
- **Pointer cursor:** clickable elements get a pointer cursor.

Already met:
- AA contrast on every token pair.
- Visible focus rings.
- Bar charts sorted descending with direct value labels.
- The line chart tells series apart by line style as well as colour, with a legend and an `aria-label`.
- Tables scroll inside their card on mobile.

The token validator's only hits are the two `theme-color` meta values in `layout.tsx`, which must be literal colours.

## D22. Onboarding screen: a new endpoint, not a smarter search box
The scenario pass found that the Suppliers search is a plain text match: "vc displays inc" finds nothing, though
"VC DISPLAYS, INC." is on the SAM exclusions list. A buyer onboarding a vendor types the name the vendor wrote.

| Option | Pros | Cons | Score |
|---|---|---|---|
| Make the Suppliers search fuzzy | one box | slower for every search; mixes "find a known supplier" with "is this vendor listed?"; no place for scores or reasons | 2/5 |
| **`POST /api/screen` + a Screen page, reusing ER's normaliser and scorer** | same rules as entity resolution, so screening and the dashboard agree; shows score, reason, list date; a UEI rules matches in or out | one more page | **5/5** |
| Send names to the LLM | handles odd spellings | slow, costs money, not reproducible for an auditor | 1/5 |

The verdict counts only **active** listings. "Clear" always comes with the list dates ("clear as of …"). Names made only of
generic words ("Global Services LLC") get a warning, because hundreds of unrelated companies look alike.

## D23. Stable supplier IDs
D7 noted that a full ER rebuild renumbers suppliers, so a saved link (`/suppliers/123`) could later open a different
company. An auditor saving evidence is exactly that case.

| Option | Pros | Cons | Score |
|---|---|---|---|
| Keep serial IDs | nothing to do | a saved link can silently show another company | 1/5 |
| ID from a hash of the UEI or best key | stable | most list records have no UEI; a hash ID is long and ugly in URLs | 3/5 |
| **ID = the cluster's oldest source record ID** | source record IDs never change and new records get higher ones, so the ID survives re-runs and new matches; a 3-line change | changes only if that oldest record is split out of the cluster | **5/5** |
| A persistent supplier mapping table | survives every case | needs merge/split bookkeeping; too much for now | 3/5 |
*Update (D28): the mapping table is now built on top of this rule, for the cases it did not cover.*

## D24. Expensive questions: explain the limit, don't ask the model to repair it
A question like "every award joined with every supplier" hits the 5 s statement timeout (or the temp-file limit).
Before, the raw Postgres error went back to the model for a repair, which usually ran the same heavy query again:
10 s and an extra model call for nothing.

| Option | Pros | Cons | Score |
|---|---|---|---|
| Repair on timeout (old) | the model might narrow the query | doubles the wait and cost; rarely helps | 2/5 |
| **Stop and explain in plain English, with a hint to narrow the question** | one clear answer in about 5 s | the user rephrases themselves | **5/5** |
| Raise the timeout | more questions finish | one user can tie up the database | 1/5 |

A SQL **syntax** error is the opposite case: it is a model mistake the model can fix, so it now gets the same single
repair attempt as a database error.

## D25. Entity resolution: the one distinctive word must agree
Real data showed auto-merges like "THASOS MARITIME AND TRADING" = "NAXOS MARITIME AND TRADING" (score 90.5), and 5,000
review-queue pairs like three Polish "… SPOLKA Z OGRANICZONA ODPOWIEDZIALNOSCIA" companies vs one US awardee. A long
shared tail (a legal form or a trade) outweighed the one word that names the company.

| Option | Pros | Cons | Score |
|---|---|---|---|
| Add more generic words (maritime, spolka, sirketi, …) | simple | endless list in every language | 2/5 |
| Hard cap below the review floor | removes them all | a real company with a typo could be missed entirely | 2/5 |
| **−10 when both names have a distinctive word the other lacks and none of them is a near-spelling (ratio ≥ 70)** | language-free; typos and plurals pass; a strong pair drops to human review, not to nothing | one more rule to explain | **5/5** |

Measured (evals/results/er.json): labelled sample precision 0.971 → 0.980 at recall 1.0; full OFAC×SAM population
precision 0.954 → 0.955 and recall 0.989 → 0.990; review queue 5,077 → 1,951 pairs.

## D26. Freshness: when is data "stale", and what is "new"?
- **Stale:** the last good sync is more than **8 days** old (weekly refresh plus a day of grace), or the **last run
  failed** (the user is looking at the previous good copy). A "not modified" answer from the publisher counts as a
  good sync: OFAC often publishes nothing for a week, and that is not staleness.
- **Shown everywhere an answer appears:** dashboard, supplier page, Ask and Screen. A stale source turns the line into a
  warning. Hiding it on a "healthy" day would teach people to ignore it.
- **New:** a list entry first seen in the last **7 days**, after that source's first load. On a fresh install every row
  is recent, but none of them is news. `listed_on` is the publisher's date and is often empty, so OpsGraph uses its own
  `first_seen_at`.

| Option for "new" | Pros | Cons | Score |
|---|---|---|---|
| Publisher's `listed_on` | the legal date | empty for many entries; can be months before we saw it | 2/5 |
| **OpsGraph's first-seen time, after the first load** | always present; answers "what changed since last week?" | it is our date, not the publisher's (both are shown) | **5/5** |

## D27. Sign-in: OIDC with Keycloak, roles from the token, and no public pages
The API had no authentication (D20). Asking a question costs model calls, screening shows which vendors a customer is
considering, and running the pipelines loads data, so these needed a known, allowed user before OpsGraph could be
shared.

**How:** the same pattern as ClaimPilot and InvoiceFlow+. Keycloak 26 runs in docker compose and imports
`deploy/keycloak/realm-opsgraph.json` (fake demo users, passwords `<name>-dev-pw`). The web app signs in with
Authorization Code + PKCE (a browser cannot keep a client secret). The API checks each access token: the signature
against the provider's published keys (JWKS), the issuer, the audience `opsgraph-api` and the expiry. The user and
their roles come only from the token, and there is no setting that turns the check off. Tests sign their own tokens
with a throwaway key, so `pytest` needs no Docker. `backend/devidp` is a small Keycloak-compatible provider for
machines without Docker; it is for local development only.

| Option | Pros | Cons | Score |
|---|---|---|---|
| API key in a header | 10 lines | shared secret, no person behind an action, no roles | 1/5 |
| Basic auth or the app's own user table | simple | OpsGraph would store passwords; customers use their own identity provider | 2/5 |
| **OIDC (Keycloak locally; Okta or Entra ID at a customer)** | standard; no passwords in OpsGraph; roles and sign-out come from the customer's directory | one more container (capped at 1 GB) | **5/5** |

**Roles** (an account may hold several; it gets the union): `analyst` browses, asks and screens; `data_engineer`
browses and runs the pipelines; `admin` does everything. Asks, screens and pipeline runs are written to
`ops.audit_event` under the user's name from the token. The NL reader role cannot read that table.

**Should the read-only pages stay public?**

| Option | Pros | Cons | Score |
|---|---|---|---|
| Browse pages public, actions signed in | easy demo; today's data is all public | a customer's deployment shows *which* suppliers they pay and the analysts' review queue; pipeline pages show internal errors; two rules to explain | 2/5 |
| **Everything signed in (except the health check)** | one rule; ready for customer data; every view has a person behind it | one sign-in click for the demo | **5/5** |
| Signed in, plus a separate public read-only demo mode | both | a switch that turns security off is exactly what reviewers flag | 1/5 |

## D28. Supplier IDs that survive merges and splits
D23 made IDs stable across re-runs, except when a later run splits out a supplier's oldest record. Now
`core.supplier_registry` keeps every supplier ID ever handed out, and `core.supplier_lineage` records each merge and
split. ER still rebuilds the clusters from scratch (simple and always consistent); only the ID assignment remembers.

**Rule** (`assign_ids`, a pure function with unit tests):
1. A cluster keeps the old ID that holds the most of its records (ties: the lower ID). Each old ID goes to one cluster.
2. A cluster with no old ID gets its oldest record's ID if that number was never used, otherwise the next free number.
3. An old ID that no cluster kept is **retired, never reused**. If all its records went to one supplier it is
   `merged` and redirects there. If they went to several, it is `split` and redirects to the one with the most records.
4. A saved link to a retired ID opens the supplier it redirects to, with a "You opened an old link" notice. Chains
   (A merged into B, B into C) are followed; a loop stops after 20 hops and says so.

| Option | Pros | Cons | Score |
|---|---|---|---|
| Keep D23 only | nothing to do | a rare split still sends a saved audit link to the wrong page | 2/5 |
| Incremental ER that edits clusters in place | IDs never move | much harder to keep correct; a full rebuild is what keeps ER consistent | 2/5 |
| **Full rebuild + a registry with merge/split history** | links always open the right company or say where it went; history is shown on the page | two tables and a 60-line function | **5/5** |

On the real data (20,243 suppliers) the first run with the registry changed no supplier's ID; it only seeded the registry.

## D29. Screening very generic names, and SAM registrations
**Generic names:** Screen still compares at most 5,000 list records (it must answer in about a second). Narrowing is
now in the API and the page: a **country** limits the comparison to list records in that country or with no country
(so nothing is ruled out just because a record has no country), and a **CAGE code**, like a UEI, is an exact identifier
match against the identifiers SAM exclusion records publish (343 of the 16,293 organisations carry one). If a name shares words with more
than 5,000 records and nothing matched, the verdict is **"incomplete"**, never "clear", and the message names the
narrowing fields not yet used. On the real lists the most generic names tried stay under the cap (for example
"Trading Company": 1,140 records; with country Iran, 44).

| Option | Pros | Cons | Score |
|---|---|---|---|
| Raise the cap | fewer warnings | slower, and still a cap | 2/5 |
| **Keep the cap; narrow by country/UEI/CAGE; "incomplete" instead of "clear"** | fast; never claims clear when it did not look everywhere | the user must add a field | **5/5** |

**SAM registrations:** checking whether a vendor's SAM.gov registration is active needs the user's own SAM.gov API key
(`SAM_API_KEY`). With the key and a UEI, Screen looks the registration up live. Without it, the result says
"Registration status not checked" and screening carries on. No key is included or requested here.
