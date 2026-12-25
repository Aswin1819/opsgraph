# Customer brief: OpsGraph (one page)

**Persona.** Dana, a supplier-risk analyst in a federal agency's acquisition office (or at a prime contractor vetting
subcontractors). She has 40 open procurements and checks each vendor by hand on SAM.gov and the Treasury
sanctions search. Each check takes 10–20 minutes. Name variants defeat her searches ("OOO Gazprom Neft" vs
"Gazprom Neft PJSC"), and she has no way to re-check last quarter's vendors when the lists change.

**Pain, in her words.** *"I search three websites per vendor and still can't be sure I didn't miss a spelling. When a
company is added to a list next month, nobody tells me we already pay them."*

**What we ship.**
1. One supplier record per real company, linked across USAspending awards, SAM exclusions and the OFAC SDN list,
   with the evidence for each link (score, method, reason).
2. A watch-list view: suppliers we pay that carry an active debarment or sanction, refreshed on every incremental sync.
3. Plain-English questions ("which awarded vendors in Virginia have exclusions?") answered with visible, read-only SQL.
4. Pipeline health she can trust: last sync, rows changed, and data-quality alerts when a source changes shape.

**Success metric (pilot, 4 weeks).**
- Primary: **time to clear a vendor** falls from ~15 min to < 2 min (measure on 50 real vendor checks, before/after).
- Guardrail: **zero false "debarred" flags reach an action** without analyst confirmation. Track the flag→confirmed
  rate, and expect precision ≥ 90% on awardee flags.
- Coverage: **recall ≥ 95%** on known list↔list links (today 98.9% vs OpenSanctions' curated links), and
  every newly listed party that we already pay is surfaced within one sync.

**Scope cuts (deliberate).**
- Organisations only. Excluded individuals (~89k) need different matching (dates of birth, addresses) and more privacy care.
- No ownership graph (parent/subsidiary or beneficial owner). OpenCorporates or SAM hierarchy data would come next.
- USAspending is loaded incrementally from recent modifications, not 20 years of history.
- No case management, alerting by email, or user accounts. The dashboard and review queue are read-only.
- SAM Entity and OpenCorporates adapters ship, but they are off without keys and tested only against hand-built fixtures.

**Risks and mitigations.**
| risk | mitigation |
|---|---|
| False match accuses a real contractor (v1 did: *Titan* vs *TRIMAN Industries*) | precision-first threshold; different-UEI hard rule; generic-word-aware scoring; flags are leads with evidence shown, never automatic actions |
| Missed match (a transliteration we don't normalise) | review queue for the 80–90 score band; optional LLM tie-breaker; weekly recall eval vs curated links |
| Licence: the OpenSanctions mirror is CC BY-NC | the production deployment switches to the official SAM extract (`SAM_API_KEY`) or buys an OpenSanctions licence |
| Source schema changes silently | schema-drift check blocks the load and keeps the watermark; alert on the Pipelines page |
| NL-to-SQL writes or leaks data | four layers: model refusal, AST allowlist, read-only role on views only, statement timeout. Tested with the guard bypassed |
| LLM answers wrongly but confidently | SQL is always shown; eval set with gold answers is gated in CI once a key is configured |

**Next conversation with Dana.** Bring 20 vendors she cleared last month, run them through, and compare answers and minutes spent.
