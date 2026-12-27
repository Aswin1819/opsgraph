# OpsGraph: supplier-risk data integration

OpsGraph pulls messy public government data from several sources and resolves "the same company under different
names" into one supplier record. It flags suppliers that hold federal contracts *and* appear on a debarment or
sanctions list. Analysts can ask plain-English questions, and the answers come from SQL they can read.

A small, honest take on the Palantir pattern: integrate → resolve entities → model one domain → operate on it.

## The problem
A contracting officer or supplier-risk analyst has to answer *"is anyone we pay debarred, suspended or sanctioned?"*
The answer lives in three systems that share no common key:

| source | what it says | identifier | key needed |
|---|---|---|---|
| [USAspending.gov](https://api.usaspending.gov) | who received which federal contract | UEI | no |
| SAM.gov exclusions (via [OpenSanctions](https://www.opensanctions.org/datasets/us_sam_exclusions/) mirror) | who is debarred/suspended | UEI, *sometimes* | no |
| [OFAC SDN list](https://sanctionslistservice.ofac.treas.gov) (US Treasury) | who is sanctioned | none: names, aliases, countries | no |
| SAM.gov Entity API | registration status | UEI | `SAM_API_KEY` (adapter + fixture, off by default) |
| OpenCorporates | company registry status | registry number | `OPENCORPORATES_API_TOKEN` (adapter + fixture, off by default) |

Names don't line up: `GAZPROMBANK OAO` vs `Gazprombank Joint Stock Company`, `S.A.` vs `Sociedad Anónima`, transliterated
Russian, and US contractors that share generic words (*Titan Industries* vs *TRIMAN INDUSTRIES*, which v1 got wrong).

## What it does (real numbers from the last run, see `evals/report.md`)
- Ingests contract awards 3,000 per run (largest first, one day of modifications at a time; each run continues
  where the last stopped; **11,681 awards** after four runs), **16,293 excluded organisations** and **10,133 OFAC
  entities**: ~29.6k source records.
- Entity resolution turns them into **~20.2k suppliers**, about **9k linked across ≥2 sources**.
  Against OpenSanctions' curated OFAC↔SAM links: **precision 95.7%, recall 99.2%** over the full population.
  Doubtful pairs (score 80–90) wait for a person: 1,951 of them.
- Screen page: check a new vendor against the exclusion and sanctions lists before onboarding. It finds
  "V.C. Displays Incorporated" as "VC DISPLAYS, INC.", where a text search finds nothing. Country, UEI and CAGE code
  narrow very generic names; with your own `SAM_API_KEY` it also checks the vendor's SAM.gov registration.
- Sign-in (OIDC, Keycloak in Docker): every page and endpoint except the health check needs a signed-in user.
  Analysts ask and screen, data engineers run the pipelines, and those actions are logged under the user's name.
- Supplier IDs never change meaning: when entity resolution later merges or splits suppliers, an old link opens the
  supplier that holds its records now and says what happened.
- Every flag is explained in one sentence (which list, which record, how it was linked, awards after the listing
  date), and every answer shows how fresh each source is. Newly listed suppliers get a "new" badge.
- Dashboard: awarded suppliers with active risk signals. On real data this is a short list (after the v2 fix, one
  same-UEI match), which is the realistic outcome: debarred firms rarely get fresh awards.
- Pipelines page: watermarks, row counts (new/changed/unchanged), retries, and data-quality alerts.
- Ask page: a question becomes SQL, which is shown, guarded, run read-only, and returned as a table.
  With real Claude (`opus` through the Claude Code login), **27/27** eval questions get the right answer and **8/8**
  unsafe or off-topic prompts are refused, with **0** unsafe queries executed (35 calls, median ~6.5 s per question).
  The offline keyword baseline scores 18.5% on the same questions.

## Architecture
```
            ┌──────────── ingest/ (one adapter per source) ───────────────┐
 USAspending│  fetch(watermark) ─► DQ checks ─► raw.record (JSONB + hash) │
 SAM excl.  │       ▲ retries/backoff (http.py)      │ new/changed only   │
 OFAC SDN   │       └── ops.sync_state watermark     ▼                    │
 [SAM, OC]  │                               to_core(): core.* tables      │
            └──────────────────────────────────────────────────────────────┘
                                   │
                 er/ blocking ─► pairwise score ─► (LLM tie-break) ─► union-find
                                   │                (UEI conflict guard)
                                   ▼
   core.supplier ◄── core.source_entity ──► core.award / core.agency / core.location / core.risk_signal
                                   │
                        analytics.* views  (the only thing NL-to-SQL can read)
                                   │
   FastAPI :8102  ── /api/overview /suppliers /pipelines /er /ask ── Next.js :3102 (proxied /api)
                                   │
   nlsql/: question ─► Claude (or offline baseline) ─► sqlglot guard ─► opsgraph_reader role (read-only, 5 s)
```
Postgres schemas: `ops` (runs, watermarks, DQ) · `raw` (payloads as fetched) · `core` (unified model) ·
`analytics` (views for the UI and NL-to-SQL).

## Run it

### Option A: Docker (port 5502 Postgres, 8102 API, 3102 web, 8302 Keycloak)
```powershell
docker compose up --build
```
Sign in at http://localhost:3102 with a demo user from `deploy/keycloak/realm-opsgraph.json` (fake local accounts,
password `<name>-dev-pw`): **ana** (analyst), **devon** (data engineer), **adam** (admin).
Then, as devon or adam, open http://localhost:3102/pipelines and click **Run pipeline** (about 4–6 min the first time, mostly the USAspending
API), or run `docker compose exec api python -m opsgraph.cli run`.
> Tested end to end (Docker 29.10.2, Compose v5.8.1). The images build in about 3.5 min and the stack is healthy
> 19 s after `up`. A full ingestion and entity-resolution run takes about 3.5 min, and every API endpoint and web page
> answers. In Docker, NL questions use `ANTHROPIC_API_KEY` if you set one, otherwise the offline baseline, because
> the container has no Claude Code login.
> Sign-in (27 Dec): the compose Keycloak (heap 512 MB, container capped at 1 GB) is healthy 33 s after `up` and uses
> about 560 MB. Signing in through it in a browser (Authorization Code + PKCE) and calling the API with its tokens
> works for all three demo roles; a tampered token gets 401. That day the Docker VM had no outbound network, so the
> API and web images could not be rebuilt; the API and web ran on the host against the compose Keycloak.

### Option B: no Docker (tested on Windows 11)
```powershell
cd backend
python -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
.venv\Scripts\python scripts\local_pg.py start          # real Postgres 16 on :5502 (from the pgserver wheel)
.venv\Scripts\python -m opsgraph.cli run                # sync all sources + entity resolution
.venv\Scripts\python -m uvicorn opsgraph.api:app --port 8102
```
Sign-in without Docker: run the dev identity provider (Keycloak-compatible, same realm file and demo users, local
development only) in its own terminal:
```powershell
cd backend; .venv\Scripts\python -m uvicorn devidp.app:app --port 8302
```
In another terminal:
```powershell
cd web
npm install
npm run build
npm run start                                           # http://localhost:3102
```
**LLM.** Locally, NL questions go to Claude through your own **Claude Code login** (`LLM_PROVIDER=claude_code`,
the default when the `claude` CLI is installed): no API key needed. Run `claude auth login` once if the login has
expired. Other providers: `LLM_PROVIDER=anthropic` with `ANTHROPIC_API_KEY` (servers, CI, Docker), or
`LLM_PROVIDER=fake` for the offline keyword baseline. The UI says which one answered.

Optional: copy `.env.example` to `backend/.env` to set the provider, `SAM_API_KEY`, or `OPENCORPORATES_API_TOKEN`.

### Tests and evals
```powershell
cd backend; .venv\Scripts\python -m pytest            # 136 tests; offline (fake LLM, self-signed test tokens); own throwaway Postgres
cd ..; backend\.venv\Scripts\python evals\er_eval.py   # ER precision/recall (needs a synced DB; --offline for the sample only)
backend\.venv\Scripts\python evals\nlsql_eval.py       # NL-to-SQL accuracy + refusals
backend\.venv\Scripts\python evals\make_report.py      # -> evals/report.md
```
promptfoo (same cases): `cd evals; $env:PROMPTFOO_PYTHON="..\backend\.venv\Scripts\python.exe"; npx promptfoo@0.128.0 eval`.

### Lint and format
```powershell
backend\.venv\Scripts\ruff check; backend\.venv\Scripts\ruff format --check   # Python (config: ruff.toml)
cd web; npm run lint; npm run format:check; npm run typecheck                    # ESLint, Prettier, tsc
```
CI runs all of these on every push.

CLI: `python -m opsgraph.cli init | reset | sync [source…] | resolve | run | ask "question"`.

## Trade-offs (more in DECISIONS.md)
- **Real data, partial slice.** Each run reads a 3,000-award page budget. Full USAspending history is far larger.
  Incremental sync with a (day, page) watermark is the answer, not a bigger first load.
- **OpenSanctions mirror for SAM exclusions:** no key needed, but CC BY-NC (non-commercial only). Production should use
  the official SAM extract.
- **ER is a full rebuild each run:** simple and consistent. IDs are not rebuilt: a registry keeps every supplier ID ever
  used, a cluster keeps the old ID holding most of its records, and retired IDs redirect (D28).
- **Everything behind sign-in:** today's data is public, but a customer's deployment shows which suppliers they pay,
  so no page is public (D27). Tokens live in the browser tab's session storage; production would use a
  backend-for-frontend with an httpOnly cookie.
- **Precision over recall in ER:** a false match accuses a real contractor. Ambiguous pairs go to a review queue
  (or an optional LLM tie-breaker), not to automatic merges.
- **Organisations only.** ~89k individuals on the exclusions list are out of scope (different matching problem, more
  privacy weight).
- **Fake LLM in tests and CI:** fast and free, but it proves the harness, not the model. Claude's accuracy is measured
  with the local Claude Code login (`LLM_PROVIDER=claude_code python evals/nlsql_eval.py --out nlsql_claude.json`,
  capped at 50 calls) or with an API key in the `live-eval` CI job.

## Screenshots

| Dashboard | Ask (real Claude) |
|---|---|
| ![Dashboard: awarded suppliers with active risk signals](docs/images/dashboard-light.png) | ![Ask: question, generated SQL, guard result and table](docs/images/ask-light.png) |
| **Pipelines** | **Entity resolution (dark theme)** |
| ![Pipelines: sources, watermarks, row outcomes and data-quality checks](docs/images/pipelines-light.png) | ![Entity resolution: precision/recall and the review queue](docs/images/er-dark.png) |

## Repo map
`backend/opsgraph/`: `config.py` · `db.py` · `schema.sql` · `http.py` (retries) · `dq.py` · `ingest/` · `er/` ·
`llm.py` · `nlsql/` · `api.py` · `cli.py`
`backend/tests/` · `backend/scripts/local_pg.py` · `web/` (Next.js, Tailwind, shadcn/ui-style components) · `evals/` (labels, cases, runners, promptfoo,
report) · `fixtures/` (recorded real samples + two hand-built fixtures for keyed APIs) · `.github/workflows/ci.yml`
Read next: [LEARNING.md](LEARNING.md) · [CUSTOMER_BRIEF.md](CUSTOMER_BRIEF.md) · [DECISIONS.md](DECISIONS.md) ·
[evals/report.md](evals/report.md) · [docs/scenarios.md](docs/scenarios.md) (7 real-world scenarios, run end to end) ·
[docs/edge-cases.md](docs/edge-cases.md) (37 edge cases)

## License
MIT, see [LICENSE](LICENSE). The SAM exclusions data comes through the OpenSanctions mirror, which is CC BY-NC.
