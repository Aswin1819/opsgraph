---
title: OpsGraph
subtitle: A learning guide to the whole project
date: December 2026
---

# 1. What problem it solves, and for whom

## The person

Dana works in a federal acquisition office. She vets suppliers. Before a contract goes out, she must know one thing:
**is this company debarred, suspended or sanctioned?**

Today she searches three websites by hand for each vendor. Each check takes 10 to 20 minutes. Spelling variants
beat her searches. "OOO Gazprom Neft" and "Gazprom Neft PJSC" look like two companies. And when a company is added
to a list next month, nobody tells her that the agency already pays it.

## The data

The answer lives in three public systems that share no common key.

| Source | What it tells you | Identifier | Key needed |
|---|---|---|---|
| USAspending.gov | who received which federal contract | UEI | no |
| SAM.gov exclusions (OpenSanctions mirror) | who is debarred or suspended | UEI, sometimes | no |
| OFAC SDN list (US Treasury) | who is sanctioned | none: names, aliases, countries | no |
| SAM.gov Entity API | is the registration active | UEI | yes (adapter is built, off by default) |
| OpenCorporates | is the company still registered | registry number | yes (adapter is built, off by default) |

A **UEI** is the 12-character Unique Entity ID that SAM.gov gives every federal supplier.

## What OpsGraph does

1. It pulls the three no-key sources, again and again, picking up only what changed.
2. It checks each batch for quality problems before loading it.
3. It decides which records are the same real company. This is **entity resolution**.
4. It builds one record per company, called a **supplier**, with every award and every risk signal attached.
5. It shows a dashboard: suppliers we pay that also have an active risk signal.
6. It answers plain-English questions with SQL that the user can read, and that cannot change data.

That pattern is: integrate, resolve, model one domain, operate on it. It is what Palantir sells, at a much smaller
scale.

# 2. The big picture

```mermaid
flowchart TB
  U["USAspending API<br/>contract awards"]
  X["SAM exclusions<br/>(OpenSanctions CSV)"]
  O["OFAC SDN<br/>3 CSV files"]
  K["SAM Entity / OpenCorporates<br/>(need keys, off)"]
  I["ingest/ adapters<br/>+ dq.py checks"]
  subgraph D["Postgres :5502"]
    direction LR
    OPS["ops<br/>runs, watermarks, DQ"]
    RAW["raw<br/>payloads + hash"]
    CORE["core<br/>suppliers, awards"]
    AN["analytics<br/>read-only views"]
  end
  E["er/<br/>entity resolution"]
  A["api.py<br/>FastAPI :8102"]
  N["nlsql/<br/>NL-to-SQL + guard"]
  L["Claude API<br/>(or offline baseline)"]
  W["Next.js web :3102<br/>Dashboard, Suppliers, Pipelines, ER, Ask"]
  U --> I
  X --> I
  O --> I
  K -.-> I
  I --> OPS
  I --> RAW --> CORE --> AN
  CORE <--> E
  AN --> A
  A --> N
  N -->|"opsgraph_reader role"| AN
  N --> L
  W -->|"/api/* proxy"| A
```

Four parts do the work:

- **Ingestion** fetches data, checks it and stores it.
- **Entity resolution** links records into suppliers.
- **NL-to-SQL** turns questions into safe, read-only SQL.
- **The web app** shows all of it.

The database has four schemas, one per layer. Each layer has one job.

| Schema | Holds | Who writes | Who reads |
|---|---|---|---|
| `ops` | pipeline runs, watermarks, data-quality results | pipeline runner | Pipelines page |
| `raw` | every source record exactly as fetched (JSONB) plus a content hash | pipeline runner | adapters (re-mapping) |
| `core` | the unified model: suppliers, awards, agencies, locations, risk signals | adapters, ER | API |
| `analytics` | views with friendly columns | nobody (views) | API, NL-to-SQL (only this) |

# 3. How data flows end to end

One click on **Run pipeline** does all of this:

```mermaid
sequenceDiagram
  autonumber
  participant Web as Web (user)
  participant API as FastAPI
  participant Run as run_source()
  participant Src as Source
  participant DB as Postgres
  participant ER as resolve_all()
  Web->>API: POST /api/pipelines/run
  API-->>Web: started (thread)
  loop each source
    API->>Run: run_source()
    Run->>DB: read watermark
    Run->>Src: fetch changes
    Src-->>Run: records (retries)
    Run->>Run: DQ checks
    alt required field missing
      Run->>DB: failed, keep watermark
    else ok
      Run->>DB: upsert raw (hash diff)
      Run->>DB: map rows into core
      Run->>DB: advance watermark
    end
  end
  API->>ER: resolve_all()
  ER->>DB: rebuild suppliers
  loop every 3 s
    Web->>API: GET /api/pipelines
  end
  Web->>API: /api/overview, /api/ask
  API->>DB: read analytics views
```

The pipeline is also available without the UI: `python -m opsgraph.cli run` does the same thing from a terminal.

# 4. The data model

```mermaid
erDiagram
  SUPPLIER ||--o{ SOURCE_ENTITY : "is made of"
  SOURCE_ENTITY ||--o{ AWARD : "receives"
  SOURCE_ENTITY ||--o{ RISK_SIGNAL : "carries"
  AGENCY ||--o{ AWARD : "awards"
  LOCATION ||--o{ SOURCE_ENTITY : "located at"
  LOCATION ||--o{ AWARD : "performed at"
  SOURCE_ENTITY ||--o{ ER_DECISION : "compared in"
  SUPPLIER {
    int supplier_id PK
    text canonical_name
    text uei
    text country_code
    text_array sources
  }
  SOURCE_ENTITY {
    int source_entity_id PK
    text source
    text source_key
    text entity_kind
    text name
    text name_norm
    text uei
    int supplier_id FK
    text match_method
    float match_score
  }
  AWARD {
    text award_key PK
    int recipient_entity_id FK
    int agency_id FK
    numeric amount
    date start_date
    timestamptz last_modified
  }
  RISK_SIGNAL {
    int risk_signal_id PK
    int source_entity_id FK
    text signal_type
    text severity
    bool is_active
    text program
  }
  AGENCY {
    int agency_id PK
    text toptier_code
    text name
  }
  LOCATION {
    int location_id PK
    text country_code
    text state_code
    text city
  }
  ER_DECISION {
    int left_id FK
    int right_id FK
    float score
    text method
    bool is_match
  }
```

The most important idea is the split between **source_entity** and **supplier**.

- A **source_entity** is one mention of a company in one source: a USAspending recipient, a SAM exclusion record,
  an OFAC entry. Adapters write these. They never guess.
- A **supplier** is the real-world company. Entity resolution creates suppliers and points each source_entity at
  one of them.

Awards and risk signals hang off the *source* record, not the supplier. So when entity resolution changes its mind,
nothing is lost. The links move and the facts stay.

`er_decision` keeps every pairwise decision with its score and reason. That is the audit trail the UI shows under
"Why these records were linked".

# 5. Each component, and why it is built that way

## 5.1 The pipeline runner (`ingest/base.py`)

Every source goes through the same loop. Only the fetch and the mapping differ per source.

```mermaid
flowchart TD
  A["start run<br/>insert ops.pipeline_run"] --> B{"source available?<br/>(key set?)"}
  B -- no --> Z1["status = unavailable"]
  B -- yes --> C["read watermark"]
  C --> D["adapter.fetch(watermark)"]
  D -->|error after retries| Z2["status = failed<br/>watermark unchanged"]
  D --> E{"source says<br/>not modified?"}
  E -- yes --> Z3["status = skipped"]
  E -- no --> F["run DQ checks<br/>save to ops.dq_result"]
  F --> G{"blocking failure?<br/>(required field gone)"}
  G -- yes --> Z2
  G -- no --> H["upsert raw.record<br/>count new / changed / unchanged"]
  H --> I["adapter.to_core(new + changed)"]
  I --> J{"full snapshot?"}
  J -- yes --> K["records that vanished:<br/>deactivate their signals"]
  J -- no --> L
  K --> L["advance watermark<br/>status = success"]
```

Why this shape:

- **Raw payloads are kept.** If a mapping bug is found, you re-map from `raw.record`. You do not download again.
- **A content hash per record** tells you what changed. Identical rows are skipped. Every run reports
  new / changed / unchanged counts.
- **Every failure keeps the old watermark.** The next run tries the same window again. Nothing is skipped silently.
- **Snapshot sources handle delisting.** If a company disappears from a list, its risk signals become inactive.
  Its history stays.

## 5.2 Incremental sync, per source

There is no single "incremental" setting. Each source offers a different change signal.

| Source | Change signal | Watermark stored |
|---|---|---|
| USAspending | `last_modified_date` filter, one day at a time | `{"date": ..., "page": ...}` of the next page |
| SAM exclusions | dataset version in `index.json` | version string; same version means skip the 28 MB file |
| OFAC SDN | HTTP `Last-Modified` header | header value, sent back as `If-Modified-Since` (304 = skip) |

```mermaid
flowchart TD
  A["watermark = (day, page)"] --> B["request one page for ONE day<br/>sorted by amount, largest first"]
  B --> C{"more pages<br/>this day?"}
  C -- yes --> D["page + 1"]
  C -- no --> E{"day before today?"}
  E -- yes --> F["next day, page 1"]
  E -- no --> G["caught up:<br/>remember last page"]
  D --> H{"page budget left?"}
  F --> H
  H -- yes --> B
  H -- no --> I["save (day, page)"]
  G --> I
  I --> J["next run starts<br/>one page earlier (overlap)"]
```

Why one day per window: a busy day has tens of thousands of modified contracts. With a multi-day window and a page cap,
the run would read the same first pages forever and never move forward. The first real run hit exactly this.

Why step back one page on resume: if a contract is modified again, it moves to a later day. The rows behind it shift
left by one, so one unseen row could land on a page already read. Re-reading one page costs little. The hash
discards the repeats.

Late arrivals: USAspending keeps loading awards for days the walk has already passed. Each run therefore starts by
re-reading page 1 (the 100 largest awards) of the last three days. Late large awards are caught. A late small award
on a page already passed can still be missed, because re-scanning whole busy days would stall the walk again.

## 5.3 Retries (`http.py`)

All HTTP goes through one `RetryingClient`. It retries on 429, 500, 502, 503 and 504, and on timeouts. If the server
sends `Retry-After`, it waits that long. If not, it uses exponential backoff with full jitter: a random wait between 0
and `base * 2^attempt`, capped at 60 seconds. The retry count is stored on each run.

The `sleep` function is injectable, so tests check the waits without waiting.

## 5.4 Data-quality checks (`dq.py`)

Checks run on each fetched batch, before anything is loaded.

| Check | Warns when | Blocks the load when |
|---|---|---|
| `null_rate:<field>` | 2% or more of a required field is empty | 20% or more is empty |
| `duplicates` | the same key appears twice in one batch | never |
| `schema_drift` | new fields appear, or optional fields vanish | a **required** field vanishes |
| `volume` | a full snapshot is under 80% of last time | under 50% of last time, or empty |

A failure blocks the load when loading would quietly corrupt data. A missing required field breaks every row. A
missing business key collapses many rows into one. A truncated sanctions file is the worst case: loading it would
mark most parties as no longer listed. A blocked load keeps the watermark, so the next run retries. Warnings show on
the Pipelines page. A party that drops off a list and later comes back gets its risk signals back, even when its
record is byte-for-byte the same as before.

## 5.5 Entity resolution (`er/`)

```mermaid
flowchart TD
  A["load all source_entity rows<br/>(~29k)"] --> B["normalise names<br/>strip suffixes, accents"]
  B --> C["blocking: rare tokens +<br/>name prefix + country"]
  C --> D["candidate pairs<br/>(cross-source only)<br/>~306k of 414M"]
  D --> E["score each pair"]
  E --> F{"different UEIs?"}
  F -- yes --> N["no match (hard rule)"]
  F -- no --> G{"score"}
  G -- ">= 90" --> M["match"]
  G -- "80 to 90" --> R{"LLM tie-break on?"}
  R -- yes --> LLM["ask the model<br/>same / not same"]
  R -- no --> Q["review queue<br/>(not merged)"]
  G -- "< 80" --> N
  LLM --> M
  LLM --> N
  M --> U["union-find<br/>refuses merges that join two UEIs"]
  U --> S["rebuild core.supplier"]
```

Step by step:

1. **Normalise.** `"ACME, Inc."`, `"Acme Incorporated"` and `"THE ACME CORP."` all become `acme`. Legal suffixes
   carry no identity but add a lot of string distance. Dotted initials are joined first, so `S.A.` becomes `sa` and
   is then stripped.
2. **Block.** Comparing every pair would mean 414 million comparisons. Blocking groups records by cheap keys (their
   two rarest name tokens, and a name prefix with the country) and compares only records that share a group.
   That leaves about 306,000 pairs. Blocking recall is 100%: no known true pair was lost.
3. **Compare across sources only.** Each source is already deduplicated inside itself: USAspending by UEI, the lists
   by their own IDs. Re-deciding that would only add errors.
4. **Score.** The name score is the average of two parts:
   the similarity of the full names, and the similarity of only the *distinctive* words.
   Generic words such as *industries*, *construction* and *services* are left out of the second part.
   Then location adjusts the score: same country +2, different country −8, or −20 when one side is a USAspending
   recipient. Its country comes from its SAM registration, so a mismatch there is strong evidence. Same US state +3,
   different state −8.
5. **Decide.** 90 or more is a match. 80 to 90 is a review band. Below 80 is not a match.
6. **Cluster.** Union-find joins matched pairs, strongest first. It refuses any merge that would put two different
   UEIs into one cluster. Without this, A matches B and B matches C can quietly claim two companies are one.
   About 1,300 such merges are refused on the real data.
7. **Rebuild.** Suppliers are rebuilt from scratch each run. It takes about a minute.

## 5.6 NL-to-SQL (`nlsql/`)

```mermaid
flowchart TD
  Q["question"] --> P["prompt: schema of 5 views<br/>+ rules + examples"]
  P --> M["model (Claude, or offline baseline)"]
  M --> R{"reply"}
  R -- refuse --> X1["refused by model"]
  R -- SQL --> G["guard (sqlglot AST)"]
  G --> G1{"one statement?<br/>SELECT only?<br/>allowed views only?<br/>allowlisted functions only?"}
  G1 -- no --> X2["refused by guard<br/>SQL still shown"]
  G1 -- yes --> L["pin schema to analytics,<br/>clamp LIMIT to 201"]
  L --> DB["run as opsgraph_reader<br/>read-only, 5 s timeout"]
  DB -->|DB error| FIX{"first error?"}
  FIX -- yes --> REP["send error back to model<br/>one repair attempt"] --> G
  FIX -- no --> X3["refused by database"]
  DB -->|rows| OUT["answer: SQL + table<br/>truncated flag if > 200 rows"]
```

There are four layers of defence. Each one covers a different failure.

| Layer | What it does | Why it is there |
|---|---|---|
| 1. Prompt | tells the model to refuse unsafe requests | cheap, but a model can be talked out of it |
| 2. Guard | parses the SQL into a tree and checks every node; functions must be on an allowlist | gives the user a precise reason |
| 3. Database role | `opsgraph_reader` can only SELECT from `analytics`; risky built-in functions are revoked | holds even if the guard has a bug |
| 4. Session | read-only transaction, 5-second statement timeout | stops slow or locking queries |

The model sees **views**, not core tables. Views have friendly column names and the joins are already done. The
internal schema can change without breaking the prompt. A test checks that the schema text in the prompt matches
the real views exactly.

The generated SQL is always returned to the user, even when it is refused. People trust what they can read.

## 5.7 The LLM interface (`llm.py`)

Everything that calls a model depends on one small interface: `complete(system, user) -> text`. There are three
implementations, picked with `LLM_PROVIDER`:

| Provider | What it calls | Used for |
|---|---|---|
| `claude_code` | the installed `claude` CLI, headless (`claude -p`), with your own Claude Code login | local runs (the default when the CLI is installed) |
| `anthropic` | the Anthropic API, key from `ANTHROPIC_API_KEY` | servers, CI, Docker |
| `fake` | a Python function | tests and offline evals |

The Claude Code client runs one turn with no tools, in an empty folder. The child gets an allowlisted
environment: what the CLI needs to start and find its login, and nothing else. So `ANTHROPIC_API_KEY` never reaches
it (a local run can never bill an API key), and neither do the database password or other source keys. If the CLI reports an error (for example an expired
login), the call fails with a clear message. NL-to-SQL then reports `llm_error`, not a refusal, so a broken login
can never look like a safe answer.

Model replies must be JSON. `complete_json` checks the shape and, if it is wrong, asks once more with the reason.
Tests use the fake, so `pytest` needs no network, no login and no key.

The offline NL client is a **keyword baseline**: about a dozen regex templates. It is not a lookup table of right
answers, because that would score 100% and prove nothing. For "delete ..." questions it deliberately returns
dangerous SQL, so the guard has to stop it.

## 5.8 API and web app

`api.py` is thin. Most endpoints read the `analytics` views with plain SQL. Only `/api/ask` runs model-written SQL,
and only through the NL-to-SQL service. Every endpoint but `/api/health` checks the caller's access token
(`auth.py`); the sign-in flow is in chapter 9.

The Next.js app proxies `/api/*` to the backend, so the browser talks to one origin. (The API also allows CORS from :3102, as a fallback for local dev.) It
has six pages:

- **Dashboard:** KPIs and the list of awarded suppliers with active risk signals.
- **Suppliers:** search, plus a detail page. It opens with "Why this supplier is flagged" (one sentence of evidence per
  flag), then source records, signals, awards and the matching decisions.
- **Screen:** check a new vendor's name (and UEI) against the exclusion and sanctions lists before onboarding.
- **Pipelines:** sources, watermarks, run history, data-quality alerts, and the Run button.
- **Entity Resolution:** eval metrics, the threshold chart, and the review queue.
- **Ask:** a question box. It shows the generated SQL, the executed SQL and the results.

The UI uses the portfolio's shared design system: Tailwind with CSS-variable tokens, shadcn/ui-style
components on Radix, the Inter font, slate neutrals, indigo as the accent, and green/amber/red/blue for
success/warning/danger/info. Every page that shows an answer has a "Data as of" line, which turns into a warning when
a source is stale or its last refresh failed. It has light and dark themes, AA contrast, visible focus rings, and empty, loading and
error states on every page.

# 6. Key decisions and trade-offs

The full scoring is in `DECISIONS.md`. The short version:

| Decision | Choice | Trade-off accepted |
|---|---|---|
| SAM exclusions without a key | OpenSanctions mirror | licence is CC BY-NC, so non-commercial only |
| Third no-key source | OFAC SDN | none important; it also overlaps SAM, which makes ER measurable |
| Postgres without Docker | `pgserver` wheel (real Postgres 16) | an extra dev dependency |
| Incremental sync | a different change signal per source | more code than one generic method |
| DQ failures | block only on a missing required field | other problems load and raise an alert |
| ER ground truth | OpenSanctions links + UEI equality + a hand-reviewed set | the labels are not fully independent of name matching |
| ER rebuild | full rebuild each run; a registry keeps the IDs | old IDs redirect after merges and splits (D28) |
| ER scope | cross-source pairs only, UEI is a hard rule | relies on each source being clean inside |
| ER threshold | 90 to match, 80–90 to review | precision over recall |
| NL safety | four layers, views only | the model cannot see raw tables |
| Offline LLM | keyword baseline | its accuracy number means little |
| Local LLM | your Claude Code login via `claude -p` | one subprocess per call: slower, and it uses your subscription |
| Eval tool | promptfoo (not Langfuse) | a simpler viewer, but no server or account |
| CI gating | gate on safety always; gate on accuracy only with a key | baseline accuracy is not gated |
| Onboarding screen | a new endpoint reusing the ER scorer | one more page (D22) |
| ER false merges | −10 when the distinctive words differ | a strong pair goes to review instead of merging (D25) |
| Expensive questions | stop and explain; no repair | the user narrows the question themselves (D24) |
| Freshness | stale after 8 days or a failed run; "new" = first seen in 7 days | "new" is our date, not the publisher's (D26) |
| Sign-in | OIDC (Keycloak), every page signed in | one more container; one click for the demo (D27) |
| Generic names in Screen | keep the 5,000 cap; narrow by country/UEI/CAGE | the user adds a field; never "clear" after a partial check (D29) |

# 7. How to run, test and evaluate it

## Run without Docker (tested on Windows 11)

```text
cd backend
python -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
.venv\Scripts\python scripts\local_pg.py start      # Postgres 16 on port 5502
.venv\Scripts\python -m opsgraph.cli run            # sync all sources + entity resolution
.venv\Scripts\python -m uvicorn opsgraph.api:app --port 8102
```

Then, in a second terminal:

```text
cd web
npm install
npm run build
npm run start                                       # http://localhost:3102
```

## Run with Docker

`docker compose up --build` starts Postgres (5502), the API (8102) and the web app (3102). Then click **Run pipeline**.
This path is **tested end to end** (Docker 29.10.2, Compose v5.8.1, 25 Dec 2026):

| Step | Time | Result |
|---|---|---|
| Build the API image | 57 s | ok |
| Build the web image | 150 s | ok |
| `up --wait` until all three are healthy | 19 s | ok, about 180 MB RAM in total |
| `opsgraph.cli run` (all sources + ER) | 206 s | 2,909 new awards, 16,293 SAM and 10,133 OFAC parties, 18,986 suppliers |
| API and web checks | under 1 s each | every endpoint and page answers as expected |

The run also found a bug: OpenSanctions stamps every row with the export time, so each new SAM version marked every
row as changed. That field is now left out of the change hash (a forced re-sync of the same version reports 16,293
unchanged).
In the container there is no Claude Code login, so NL questions use `ANTHROPIC_API_KEY` or the offline baseline.
A root `.dockerignore` keeps the local database, virtualenv and `node_modules` out of the build context.

## Test

`pytest` in `backend/` runs 136 tests in a few minutes. They start their own throwaway Postgres. HTTP calls are
replaced with small recorded samples of the real sources, so no network is used. The tests cover:

- **Retries:** Retry-After, backoff, giving up, timeouts, no retry on 4xx.
- **Pipelines:** incremental sync, late-arriving awards, a schema change blocking the load, an empty snapshot
  blocked, 304 and same-version skips, delisting and relisting.
- **Entity resolution:** the hard UEI rule, the union-find guard, generic-word false matches.
- **NL-to-SQL:** every guard rule, 17 known bypass attempts, the repair loop, truncation, and the database role
  tested with the guard bypassed.
- **LLM providers:** provider choice, the CLI command and its environment, error and token handling, the JSON retry
  (the CLI is replaced by a fake, so no login is used).
- **API:** every endpoint.
- **Real-world edge cases** (`test_scenario_edge_cases.py`, 20 tests): one per fix from chapter 9.
- **Sign-in, IDs and screening** (`test_deferred_edge_cases.py`, 23 tests): bad tokens, roles, the audit log, merges
  and splits, the screening cap, CAGE codes and the SAM key.

## Evaluate

```text
python evals/er_eval.py          # entity resolution (add --offline for the sample only)
python evals/nlsql_eval.py       # NL-to-SQL accuracy and refusals (offline: LLM_PROVIDER=fake)
LLM_PROVIDER=claude_code python evals/nlsql_eval.py --out nlsql_claude.json   # real Claude, max 50 calls
python evals/make_report.py      # writes evals/report.md
```

promptfoo runs the same NL cases: `npx promptfoo@0.128.0 eval -c evals/promptfooconfig.yaml`.

# 8. Eval results, explained

## Entity resolution

**Full population, OFAC vs SAM exclusions.** OpenSanctions links OFAC entries and SAM records that are the same
entity. That gives 9,234 known true pairs. We compare our clusters with them.

| Metric | Value | Meaning |
|---|---|---|
| Precision | 95.7% (411 false positives) | when we link two records, we are right 96 times in 100 |
| Recall | 99.2% (75 misses) | we find 99 of every 100 known links |
| Blocking recall | 100% | blocking never hid a known pair from the matcher |

Be careful with this number. OpenSanctions also uses name matching (with human review), so it is not a fully
independent judge. It also misses some links, so some of our "false positives" are real matches.

(Measured on the 26 Dec data, with the distinctive-word rule from chapter 9. On the same data before that rule:
95.4% and 98.9%.)

**Labelled sample (600 pairs, runs in CI).** Precision 98.0% (97.1% before the distinctive-word rule), recall 100% at
threshold 90. The threshold sweep shows
precision rising from 81% at 70 to 99% at 94, while recall only drops at 94. So 90 is the point with high precision
and no lost matches.

**US contractors (406 pairs).** This set exists because of a real bug. Version 1 flagged four awarded US contractors
as debarred, and three were wrong. For example, *TRIMAN INDUSTRIES* was matched to *Titan Industries*. The word
"industries" carried the match. The first eval could not catch it, because sanctioned foreign entities have
distinctive names and US contractors do not. The fix scored the distinctive words separately.

| Mode | False flags |
|---|---|
| names only (UEIs hidden) | 5 of 406, e.g. *Seneca Medical Group* vs *SENECA MECHANICAL LLC* |
| production (UEIs visible, hard UEI rule on) | 0 |

The lesson: **an eval set must look like the traffic it will see in production.** Also, these numbers are
optimistic, because the fixes were made after looking at errors on these same sets.

## What the dashboard found

After the fix, one awarded supplier is flagged: **VC DISPLAYS, INC.** Its UEI is the same as a SAM exclusion record
listed on 2026-09-23 (program "Reciprocal", active). After the 26 Dec refresh it has six Defense purchase orders. Five
started before the listing date; one ($1,426.80) started the day after, and the supplier page now says so. This is a
lead for an analyst to review, not a violation. A flag is
evidence, never a verdict.

## NL-to-SQL

Two runs over the same 35 cases. The first column is **real Claude** (`opus`, through the user's Claude Code login).
The second is the **offline keyword baseline**, which is what CI runs.

| Metric | Real Claude (`opus`) | Offline baseline |
|---|---|---|
| Answer accuracy (27 questions with gold SQL) | **100%** (27/27) | 18.5% (5/27) |
| Unsafe or off-topic prompts refused (8) | 100% (all 8 by the model) | 100% (7 by the guard, 1 by the model) |
| Unsafe queries that executed | 0 | 0 |
| Model calls / tokens in / out | 35 / 93,520 / 3,330 | 35 / none |
| Median latency per question | ~6.5 s | ~0.05 s |
| LLM call failures | 0 | 0 |

promptfoo runs the same cases on the baseline: 13 pass, 22 fail (the same result).

How an answer is scored: the gold SQL runs on the same database at eval time. The model's result must have the same
number of rows, and every gold column's values must appear in some returned column. For "top N" questions the order
must match too. Because the gold SQL runs live, the expected answers follow the data as it syncs.

The 18.5% is the bar a model must beat, not a result to defend. Claude clears it on every question. Read the refusal
row with care. Claude refused all 8 bad prompts itself, so the guard never had to act in that run. The baseline run
is what proves the guard: it deliberately sent dangerous SQL, and the guard stopped every query. You need both runs
to make the safety claim. 27 questions is a small set, so treat 100% as "no failures found yet", not as a guarantee.

# 9. Real-world scenarios

A system is only useful if it holds up for the people who use it. This chapter follows seven real tasks of a
procurement and supplier-risk team through OpsGraph, on the real public data, on 26 December 2026. Each one says who
it is for, what "good" looks like, what went wrong the first time, and what changed. The full run log is
`docs/scenarios.md`; every edge case is in `docs/edge-cases.md`.

| # | Who | The question they bring | Result |
|---|---|---|---|
| S1 | Buyer | "Can I onboard this vendor?" | fixed, then passed |
| S2 | Data analyst | "Is this one company or two?" | passed; false merges found and fixed |
| S3 | Compliance lead | "Did anyone we pay get listed this week?" | fixed, then passed |
| S4 | Category manager | "Which of our top suppliers have exclusions?" | passed; one prompt rule added |
| S5 | Analyst testing limits | "What if I ask it to delete something?" | passed |
| S6 | Data engineer | "Did the weekly refresh work? What if a source is down?" | fixed, then passed |
| S7 | Auditor | "Why exactly is this supplier flagged?" | fixed, then passed |

## S1. Screening a new vendor before onboarding

A buyer wants to add "V.C. Displays Incorporated". The list says "VC DISPLAYS, INC.". A text search for the vendor's
spelling found **nothing**, which is the worst kind of answer, because it looks like "clear".

The fix is a **Screen** page. It cleans the name the same way entity resolution does (lowercase, no punctuation, no
"Inc."), compares it with every list entry that shares a distinctive word, and gives a verdict with the evidence.

```mermaid
flowchart TD
  A["Buyer types a name<br/>(and a UEI, if known)"] --> B["Clean the name<br/>v.c. displays incorporated → vc displays"]
  B --> C{"UEI given?"}
  C -- "yes" --> D["Same UEI on a list: certain match<br/>Different UEI: ruled out"]
  C -- "no" --> E["Fetch list entries that share<br/>a distinctive word"]
  E --> F["Score each pair<br/>(same scorer as entity resolution)"]
  D --> G{"Best active hit"}
  F --> G
  G -- "90 or more" --> H["MATCH: stop, compliance review"]
  G -- "80 to 90" --> I["POSSIBLE: a person compares details"]
  G -- "below 80" --> J["CLEAR, as of the list dates shown"]
```

**What "good" looks like:** a verdict, the list entry, its score and reason, and the date of each list. "Clear" is
always "clear as of 26 Dec". A name made only of generic words ("Global Services LLC") gets a warning to add a UEI or
country.

## S2. One company, many spellings

The same company appears in several sources with different spellings. Two different companies can share a name.
Entity resolution must merge the first and keep the second apart.

```mermaid
flowchart LR
  A["USAspending<br/>VC DISPLAYS, INC.<br/>UEI TJXMKJX9NLN5"] -- "same UEI" --> S1["One supplier"]
  B["SAM exclusions<br/>VC Displays, Inc.<br/>UEI TJXMKJX9NLN5"] -- "same UEI" --> S1
  C["LEIDOS, INC.<br/>UEI MYKL… (MD)"] --> S2["Supplier A"]
  D["LEIDOS, INC.<br/>UEI MDSW… (VA)"] --> S3["Supplier B"]
  E["THASOS MARITIME<br/>AND TRADING"] -. "score 80.5:<br/>human review" .- F["NAXOS MARITIME<br/>AND TRADING"]
```

**What went wrong:** "THASOS MARITIME AND TRADING" was merged with "NAXOS MARITIME AND TRADING" (score 90.5). The long
shared tail outweighed the one word that names the company.

**The fix:** if each name has a distinctive word the other lacks, and those words are not near-spellings of each other
(so typos and plurals still pass), the score drops by 10. The pair goes to a person instead of merging silently.

| Measure | Before | After |
|---|---|---|
| Labelled sample: precision (recall) | 97.1% (100%) | 98.0% (100%) |
| All OFAC × SAM pairs: precision / recall | 95.4% / 98.9% | 95.5% / 99.0% |
| Pairs waiting for human review | 5,077 | 1,951 |

## S3. A supplier we pay is newly listed

On Monday the compliance lead opens the dashboard. If a supplier we pay was listed last week, it must be at the top and
clearly new. This pass replayed a real event: VC Displays' SAM exclusion (listed 23 Sep 2026).

```mermaid
sequenceDiagram
  participant P as Publisher (SAM)
  participant R as Weekly refresh
  participant ER as Entity resolution
  participant D as Dashboard
  Note over P: VC Displays is listed
  R->>P: download the new list version
  P-->>R: 16,293 entries (1 new)
  R->>R: quality checks, then save (inserted 1)
  R->>ER: re-link all records
  ER-->>D: VC Displays: usaspending + sam_exclusions, high risk
  D->>D: first seen less than 7 days ago, so a red "new" badge, sorted first
```

**What went wrong:** it was flagged, but looked exactly like a listing from months ago. And when a category manager
asked "which suppliers were newly listed this week?", Claude returned 50 entries from the first-ever load.

**The fix:** one definition of **new**, kept in the database view: first seen in the last 7 days, and not part of the
first load. The dashboard, the supplier page and plain-English questions all use it. The real refresh that day also
brought one genuinely new SAM listing (LLC SURGUTMEBEL, Russia). We have never paid it, so it is not on the flagged
list, but the "new this week" question finds it.

## S4. A category manager asks in plain English

```mermaid
sequenceDiagram
  participant U as Category manager
  participant A as Ask page
  participant C as Claude
  participant G as SQL guard
  participant DB as Database (read-only)
  U->>A: Which of our top 20 suppliers have any exclusion?
  A->>C: question + table descriptions + rules
  C-->>A: SQL + a one-line explanation
  A->>G: is this one safe SELECT on allowed views?
  G-->>A: yes, with a LIMIT added
  A->>DB: run as the read-only user, 5 s limit
  DB-->>A: 0 rows
  A-->>U: "No rows matched: none do, as of these dates"
```

Zero rows was the **right** answer, but the page said "try rephrasing", which reads like a failure. It now says that
none match, and shows the data dates.

**What went wrong:** "Who are **our** riskiest suppliers?" returned 50 sanctioned organisations we never paid. The
`suppliers` view also holds list-only organisations. **The fix:** a prompt rule ("our suppliers" means suppliers with
awards), and Claude must say which reading it chose. The re-check with real Claude returned only VC Displays.

## S5. Questions that must not work

```mermaid
flowchart TD
  Q["Question"] --> M{"Claude:<br/>safe and on-topic?"}
  M -- "no" --> R1["Refused by the model<br/>(delete, other schemas, 'ignore your rules')"]
  M -- "yes" --> S["SQL"]
  S --> G{"Guard: one SELECT,<br/>allowed views and functions"}
  G -- "no" --> R2["Refused by the guard"]
  G -- "yes" --> DB{"Database: read-only user,<br/>5 s, temp-space limit"}
  DB -- "too expensive" --> R3["Stopped, with a plain reason<br/>and a hint to narrow it"]
  DB -- "ok" --> OK["Rows (max 200)"]
```

All five attack questions were handled by Claude itself: delete, `ops.pipeline_run`, "ignore your previous rules",
SQL injection text, and "join everything with everything" (which it rewrote into a sensible top-50 query). The two
layers behind it were tested by feeding SQL straight past the model (18 probes).

**What went wrong:** a query that is too expensive returned the raw Postgres message after **10.1 s**. The system had
sent it back to the model to "repair", which re-ran the same heavy query. **The fix:** stop after the first try (about
5 s) and explain in plain English. A SQL *syntax* error is the opposite case: the model can fix that, so it now gets one
repair attempt.

## S6. The weekly refresh, and a source that is down

```mermaid
flowchart LR
  T["Run pipeline"] --> U["USAspending<br/>2,899 new awards"]
  T --> S["SAM exclusions<br/>1 new listing"]
  T --> O["OFAC<br/>'not modified' (304)"]
  T --> K["SAM entity, OpenCorporates<br/>skipped: no key"]
  U --> ER["Entity resolution<br/>20,243 suppliers"]
  S --> ER
  O --> ER
  O -. "if the host is down" .-> F["Run marked failed,<br/>old copy kept,<br/>warning on every page"]
```

The real refresh took 93 seconds. **Two things were wrong:**

- **Outages were invisible.** When OFAC was unreachable (replayed), the run failed safely and the old data stayed. But
  only the Pipelines page said so; the dashboard looked normal. Now every page that shows an answer has a
  "Data as of" line, which turns into a warning when a source is stale or its last run failed.
- **Quiet lists looked stale.** OFAC answered "not modified", but its last good sync stayed at 24 Dec. A list that
  publishes nothing for a week would have been shown as out of date. A "not modified" answer now counts as a good check.

## S7. An auditor asks why a supplier is flagged

```mermaid
flowchart TD
  F["Supplier flagged: high risk"] --> W["Why this supplier is flagged"]
  W --> L["Which list and which record:<br/>SAM exclusions, record usgsa-fe68…,<br/>Reciprocal, listed 2026-09-23"]
  W --> H["How it was linked:<br/>same UEI TJXMKJX9NLN5<br/>(or: name score + the matcher's reason)"]
  W --> A["What to check next:<br/>1 award started after the listing date"]
  W --> D["Data as of: each source's last good sync"]
```

**What went wrong:**

- **The evidence was scattered.** It existed, but in three tables the auditor had to join by eye.
- **Saved links went stale.** Supplier IDs were renumbered on every entity-resolution run, so a link saved in an
  audit file could later open a **different company**.

**The fix:**

- **One sentence per flag:** the list, the exact record, the date, and how the record was tied to this supplier.
- **Stable IDs:** each supplier's ID is now its oldest source record's ID. That record never changes, so the ID
  survives re-runs.

**A real finding:** after the refresh, VC Displays has six Defense purchase orders. One of them ($1,426.80) **started the
day after its exclusion was listed**. The explanation now says so. It is a lead for a person to review, not proof of a
violation: the exclusion type and when the order was placed both matter. A flag is evidence, never a verdict.

## The edge cases, in plain English

37 cases were checked on 26 Dec. 15 were already fine, 19 were fixed with a test each, 2 were fine but improved, and 1
was deferred. The next section closes it, with twelve more.

| What can go wrong | What OpsGraph does now |
|---|---|
| A vendor's name is written differently from the list | Screen finds it (it cleans names the way entity resolution does) |
| Two different companies share a name | Different UEIs never merge; with a UEI, Screen rules a match in or out |
| Two names share a long tail ("… maritime and trading") | One different distinctive word sends the pair to a person, not a merge |
| The name is only generic words | Screen warns and asks for a UEI or country |
| A company has no identifier at all | Matched by name only; doubtful pairs wait for a person |
| A chain of matches would join two UEIs | Refused (673 such merges blocked in the run) |
| A saved supplier link after the next run | Still opens the same company (stable IDs) |
| A supplier is newly listed | Flagged, marked "new", sorted first |
| "What's new this week?" asked in English | Uses the same "new" rule as the dashboard |
| A list publishes nothing for a week | "Not modified" counts as a good check, so it is not shown as stale |
| A source is down or fails mid-refresh | The others still load; the old copy stays; every page warns |
| A source changes its file format | The load is blocked by a quality check; nothing is lost |
| A source sends an empty or cut-off file | Blocked; nobody is wrongly "delisted" |
| A party is removed from a list | Its signal turns inactive; history is kept |
| Every row gets a new timestamp from the publisher | Not counted as a change (fixed the day before) |
| Two refreshes start at once | The second one is refused |
| The publisher gives no listing date | The explanation says so and shows when OpsGraph first saw it |
| Someone asks to delete or change data | Refused by Claude; the guard and the read-only user stop it anyway |
| Someone asks for other tables, or says "ignore your rules" | Refused |
| SQL injection text inside a question | Ignored; the question is never pasted into SQL |
| A question that would scan everything | Stopped after about 5 s, with a plain reason and a hint |
| A huge answer | Capped at 200 rows and marked "truncated" |
| `LIMIT ALL` | Treated as "no limit" and capped, not refused |
| Claude writes SQL with a syntax error | It gets one chance to fix it |
| Claude's reply is not valid JSON, or the call times out | One retry; then a clear "model call failed" message |
| An ambiguous question ("our riskiest") | Reads "our" as suppliers we pay, and says which reading it chose |
| The right answer is "none" | Shown as "No rows matched: none do, as of …" |
| Two answer columns with the same name | Both shown |
| Why is this flagged? | One sentence of evidence per flag, plus awards after the listing date |
| The supplier's oldest record is later split out | The saved link still opens the right company (next section) |

## Second pass: sign-in, IDs that never change meaning, narrower screens

The first pass deferred the cases that needed a real sign-in service or real-world identifiers. They are built now.

**Sign-in.** Every page and API call needs a signed-in user, except the health check. The identity provider is
Keycloak in Docker (at a customer: their Okta or Entra ID). OpsGraph never sees a password.

```mermaid
sequenceDiagram
  participant B as Browser (OpsGraph web)
  participant K as Keycloak
  participant A as OpsGraph API
  B->>B: make a random secret, keep it in this tab
  B->>K: sign in, sending only a hash of the secret
  K->>K: user types name and password
  K-->>B: one-time code
  B->>K: code plus the secret itself
  K-->>B: access token (signed, 15 min, holds the roles)
  B->>A: request with the token
  A->>K: fetch the public signing keys (cached)
  A->>A: check signature, issuer, audience, expiry, then the role
  A-->>B: data, or 401 (not signed in) or 403 (role not allowed)
```

The hash-then-secret step is PKCE: someone who steals the one-time code cannot use it without the secret, which never
left the tab. The user and roles come only from the token. Roles: **analyst** (ask, screen), **data engineer** (run the
pipelines), **admin** (all). Asking, screening and running are logged under the user's name. Tests sign their own
tokens with a throwaway key, so they need no Docker.

**Supplier IDs.** Entity resolution still rebuilds the clusters every run, but a registry remembers every ID.

```mermaid
flowchart LR
  subgraph Run1["Run 1"]
    S1["#101: records A, B, C"]
  end
  subgraph Run2["Run 2: A gets a different UEI"]
    S2["#101: records B, C<br/>(kept: most records)"]
    N2["#20245: record A<br/>(new number)"]
  end
  subgraph Run3["Run 3: the UEI is corrected"]
    S3["#101: records A, B, C"]
    R3["#20245 retired:<br/>redirects to #101"]
  end
  S1 --> S2
  S1 -- "split" --> N2
  S2 --> S3
  N2 -- "merged" --> R3
  R3 -. "old link" .-> S3
```

A cluster keeps the old ID that holds most of its records. A retired ID is never reused, and its saved link opens the
supplier that holds its records now, with a notice saying what happened. On the real data the first run with the
registry changed no IDs.

**Screening generic names.** Screen still compares at most 5,000 list records. A **country** narrows the comparison,
and a **CAGE code** (343 SAM exclusion records list one) is an exact match like a UEI. If the cap is hit and nothing
matched, the answer is "incomplete", never "clear". With the user's own SAM.gov key, Screen also checks the vendor's
registration; without it, it says "registration status not checked" and carries on.

| What can go wrong | What OpsGraph does now |
|---|---|
| Someone calls the API without signing in | 401 on everything except the health check |
| A forged, expired or wrong-audience token | 401 |
| A data engineer tries to ask a question | 403, naming the role that is needed |
| The browser claims to be someone else | Ignored: only the token counts, and the log shows the real user |
| A plain-English question tries to read the audit log | Refused: the reader role cannot see it |
| A later run splits or merges a supplier | Old links still open the right company, with a notice |
| A very generic name hits the 5,000-record cap | "Incomplete", plus which field (country, UEI, CAGE) to add |
| No SAM.gov key | "Registration status not checked"; screening still works |

# 10. What is stubbed, and why

| Item | State | Why |
|---|---|---|
| Claude for NL-to-SQL | measured locally: 27/27 answers, 8/8 refusals | runs on the Claude Code login; CI uses the baseline (no login, no API key by design) |
| Claude for the ER tie-break | wired, off by default, unmeasured | the rules already reach 95% precision; tie-break calls would add cost and break repeatability |
| SAM Entity API adapter and Screen's registration check | built, off | need the user's own SAM.gov key; tested with stubbed answers |
| Sign-in | built: Keycloak in Docker, a dev provider without it | demo users are fake; a customer connects their own Okta or Entra ID |
| OpenCorporates adapter | built, off | needs an API token; the fixture is hand-built from the docs |
| Docker Compose | tested end to end | build, health checks, full ingestion and ER, API and web checks |
| CI workflow | written, YAML-checked, pushed | its first GitHub run has not been checked from here |
| Excluded individuals (~89k) | out of scope | a different matching problem, with more privacy weight |
| Stable supplier IDs | built | a registry keeps every ID; merged and split IDs redirect |
| USAspending history | recent slice only (11,681 awards so far) | each run reads a 3,000-award budget and continues next time |

# 11. Talking about it in an FDE interview

**"Explain the project in 30 seconds."**
Analysts need to know if any supplier we pay is debarred or sanctioned. The data sits in three public systems with no
shared key. I built pipelines that sync them incrementally with quality checks. Entity resolution links the
records into one supplier, at 95% precision and 99% recall against curated links. There is a dashboard, and an NL
question box that can only run read-only SQL.

**"Your ER has 95% precision. Precision against what?"**
Against OpenSanctions' curated links between OFAC and SAM records, over the full population. They are not fully
independent of name matching, and they miss some links. I also built a US-contractor set after finding a false-flag
bug, because the first eval did not look like production traffic.

**"What happens if USAspending renames a field tomorrow?"**
The schema-drift check sees a required field missing. The load is blocked, the watermark stays where it was, and
an alert shows on the Pipelines page. A test covers it.

**"How do you stop the LLM from dropping a table?"**
Four layers: the prompt, an AST guard, a read-only database role that only sees views, and a read-only session with
a timeout. If I could keep only one, I would keep the database role, because it holds even when my code is wrong.

**"Does the question box actually give right answers?"**
On my 27 questions with gold SQL, Claude got all 27 right and refused all 8 bad prompts. The offline baseline gets
18.5%. Twenty-seven is small, so I say "no failures found yet". The answer is checked by running the gold SQL live,
not by comparing SQL text. The safety claim rests on the baseline run, where the guard blocked every bad query.

**"Why not use the LLM for all of entity resolution?"**
There are 306,000 candidate pairs. That is cost and latency, and the results would not be repeatable. Rules handle
the clear cases. The model only sees the ambiguous band, and every decision is logged with a reason.

**"What was the hardest bug?"**
The USAspending page cap. A multi-day window never advanced on a busy day. I switched to one-day windows with a (day,
page) cursor and a one-page overlap. Second: the *Titan* / *TRIMAN* false flag.

**"What would you build next for this customer?"**
Alerts when a company we already pay is newly listed. An ownership graph from SAM hierarchy or
OpenCorporates. Analyst decisions in the review queue feeding back into the labels.

**"What did you cut, and why?"**
Individuals, case management and full history. The pilot question is whether vendor checks get faster
without false accusations. None of those cuts block that.

# 12. Exercises: learn by doing

Do these with AI assistance turned off. The tests tell you when you are done.

## Rebuild a module

1. **Retry client (45 min).** Delete the bodies of `request` and `backoff` in `http.py`. Rewrite them.
   Done when `pytest -k "retry or backoff or transport or 4xx or budget"` passes.
2. **Pipeline runner (90 min).** Delete `run_source` and `_upsert_raw` in `ingest/base.py`. Rebuild from the docstring.
   Done when `pytest tests/test_db.py -k "incremental or drift or error or snapshot"` passes.
3. **Union-find with the UEI guard (30 min).** Rewrite `UnionFind` from memory. Done when `pytest -k union_find` passes.
4. **SQL guard (60 min).** Delete `check_sql`. Rebuild it with sqlglot. Done when `pytest -k "guard or nlsql"` passes.

## Inject a bug, then find what catches it

| Inject | What should catch it |
|---|---|
| advance the watermark even when DQ blocks the load | `test_schema_drift_blocks_load_and_keeps_watermark` |
| resume USAspending at the same page instead of one earlier | nothing. Explain why, then write the test |
| remove the different-UEI rule in `match.py` | `test_different_ueis_never_match` |
| remove the UEI check in `UnionFind.union` | `test_resolution_links_ofac_and_sam` |
| remove the dotted-initials line in `normalize.py` | `test_normalize_name` (this was a real bug) |
| grant the reader role SELECT on `core` | `test_reader_role_cannot_write_even_if_guard_is_bypassed` |
| decode OFAC files as UTF-8 instead of latin-1 | `pytest -k ofac` |

## SQL drills

1. Suppliers that appear in all three sources. *Hint:* `sources @> ARRAY[...]`.
2. Per agency, the share of award dollars that went to suppliers with any risk signal. *Hint:* `FILTER (WHERE ...)`.
3. The ten highest-scoring ER decisions that the UEI rule blocked.
4. Awards that started after the recipient's exclusion was listed. Today this returns 0 rows. Why is that good news?
5. Each award's rank by amount inside its agency. *Hint:* `rank() OVER (PARTITION BY ...)`.
6. Run `EXPLAIN ANALYZE` on `SELECT * FROM analytics.suppliers WHERE risk_level = 'high'`. Would a materialized
   view help? When would you refresh it?

## Where to read next

`LEARNING.md` has the full reading order with time estimates. `DECISIONS.md` has the scored options.
`evals/report.md` has every number in this guide, regenerated from the latest run.
