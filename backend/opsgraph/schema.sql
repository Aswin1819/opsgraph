-- OpsGraph schema. Four layers, each in its own Postgres schema:
--
--   ops        pipeline bookkeeping: runs, watermarks, data-quality results
--   raw        source records exactly as fetched (JSONB) + a content hash for change detection
--   core       the unified model ("ontology"): suppliers, awards, agencies, locations, risk signals
--   analytics  read-only views. The ONLY thing the NL-to-SQL role can see.
--
-- The file is idempotent: safe to run on every start.

CREATE SCHEMA IF NOT EXISTS ops;
CREATE SCHEMA IF NOT EXISTS raw;
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS analytics;

-- ---------------------------------------------------------------- ops
CREATE TABLE IF NOT EXISTS ops.pipeline_run (
    run_id           BIGSERIAL PRIMARY KEY,
    source           TEXT NOT NULL,
    started_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at      TIMESTAMPTZ,
    status           TEXT NOT NULL DEFAULT 'running',   -- running | success | skipped | failed
    watermark_before TEXT,
    watermark_after  TEXT,
    rows_fetched     INT NOT NULL DEFAULT 0,
    rows_inserted    INT NOT NULL DEFAULT 0,
    rows_updated     INT NOT NULL DEFAULT 0,
    rows_unchanged   INT NOT NULL DEFAULT 0,
    http_retries     INT NOT NULL DEFAULT 0,
    message          TEXT
);

-- One row per source: where the last successful sync stopped.
CREATE TABLE IF NOT EXISTS ops.sync_state (
    source          TEXT PRIMARY KEY,
    watermark       TEXT,
    last_success_at TIMESTAMPTZ,
    last_run_id     BIGINT REFERENCES ops.pipeline_run(run_id)
);

-- Who did what through the API (ask, screen, run pipelines), from the signed-in user's token.
CREATE TABLE IF NOT EXISTS ops.audit_event (
    event_id  BIGSERIAL PRIMARY KEY,
    at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    actor     TEXT NOT NULL,
    roles     TEXT[] NOT NULL DEFAULT '{}',
    action    TEXT NOT NULL,
    detail    JSONB
);

CREATE TABLE IF NOT EXISTS ops.dq_result (
    dq_id      BIGSERIAL PRIMARY KEY,
    run_id     BIGINT REFERENCES ops.pipeline_run(run_id),
    source     TEXT NOT NULL,
    check_name TEXT NOT NULL,          -- e.g. null_rate:recipient_name, duplicates, schema_drift
    status     TEXT NOT NULL,          -- pass | warn | fail
    metric     DOUBLE PRECISION,
    threshold  DOUBLE PRECISION,
    details    JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS dq_result_source_idx ON ops.dq_result (source, created_at DESC);

-- ---------------------------------------------------------------- raw
CREATE TABLE IF NOT EXISTS raw.record (
    source        TEXT NOT NULL,
    source_key    TEXT NOT NULL,
    payload       JSONB NOT NULL,
    content_hash  TEXT NOT NULL,
    first_run_id  BIGINT,
    last_run_id   BIGINT,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    deleted_at    TIMESTAMPTZ,              -- set when a full-snapshot source stops listing the record
    PRIMARY KEY (source, source_key)
);

-- ---------------------------------------------------------------- core
CREATE TABLE IF NOT EXISTS core.agency (
    agency_id     SERIAL PRIMARY KEY,
    toptier_code  TEXT UNIQUE NOT NULL,
    name          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS core.location (
    location_id  SERIAL PRIMARY KEY,
    country_code TEXT,
    state_code   TEXT,
    city         TEXT,
    postal_code  TEXT,
    UNIQUE NULLS NOT DISTINCT (country_code, state_code, city, postal_code)
);

-- A golden record: one real-world organisation, after entity resolution.
CREATE TABLE IF NOT EXISTS core.supplier (
    supplier_id     SERIAL PRIMARY KEY,
    canonical_name  TEXT NOT NULL,
    uei             TEXT,
    country_code    TEXT,
    state_code      TEXT,
    location_id     INT REFERENCES core.location(location_id),
    sources         TEXT[] NOT NULL DEFAULT '{}',
    n_source_records INT NOT NULL DEFAULT 0,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One mention of an organisation in one source (a USAspending recipient,
-- a SAM exclusion record, an OFAC SDN entry...). ER links these to suppliers.
CREATE TABLE IF NOT EXISTS core.source_entity (
    source_entity_id SERIAL PRIMARY KEY,
    source           TEXT NOT NULL,
    source_key       TEXT NOT NULL,
    entity_kind      TEXT NOT NULL,     -- recipient | excluded_party | sanctioned_party | registration | company
    name             TEXT NOT NULL,
    name_norm        TEXT NOT NULL,
    aliases          TEXT[] NOT NULL DEFAULT '{}',
    uei              TEXT,
    country_code     TEXT,
    state_code       TEXT,
    city             TEXT,
    postal_code      TEXT,
    location_id      INT REFERENCES core.location(location_id),
    supplier_id      INT REFERENCES core.supplier(supplier_id) ON DELETE SET NULL,
    match_method     TEXT,              -- seed | uei | fuzzy | llm
    match_score      DOUBLE PRECISION,
    UNIQUE (source, source_key)
);
CREATE INDEX IF NOT EXISTS source_entity_uei_idx ON core.source_entity (uei);
CREATE INDEX IF NOT EXISTS source_entity_supplier_idx ON core.source_entity (supplier_id);

-- Every supplier ID ever handed out, and where an old one points now (DECISIONS.md D28).
-- core.supplier is rebuilt on each ER run; this table is not. An ID is never reused, so a saved
-- link (/suppliers/123) either opens the same company or says where it went.
CREATE TABLE IF NOT EXISTS core.supplier_registry (
    supplier_id     INT PRIMARY KEY,
    status          TEXT NOT NULL DEFAULT 'active',   -- active | merged | split | retired
    redirect_to     INT,                              -- merged/split: the supplier that holds most of its records
    canonical_name  TEXT,                             -- the name when last active
    first_seen_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    changed_at      TIMESTAMPTZ
);

-- What happened to supplier IDs between ER runs, one row per change.
--   merged_into  supplier_id's records all joined other_id; supplier_id is retired
--   split_into   supplier_id's records went to several suppliers, other_id is one of them
--   split_from   supplier_id (kept or new) received records that used to be other_id
--   retired      supplier_id's records are gone from every source
CREATE TABLE IF NOT EXISTS core.supplier_lineage (
    event_id     BIGSERIAL PRIMARY KEY,
    at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    event        TEXT NOT NULL,
    supplier_id  INT NOT NULL,
    other_id     INT,
    n_records    INT
);
CREATE INDEX IF NOT EXISTS supplier_lineage_ids_idx ON core.supplier_lineage (supplier_id, other_id);

CREATE TABLE IF NOT EXISTS core.award (
    award_key          TEXT PRIMARY KEY,          -- USAspending generated_internal_id
    piid               TEXT,
    recipient_entity_id INT REFERENCES core.source_entity(source_entity_id),
    agency_id          INT REFERENCES core.agency(agency_id),
    sub_agency         TEXT,
    award_type         TEXT,
    description        TEXT,
    amount             NUMERIC(18,2),
    outlays            NUMERIC(18,2),
    start_date         DATE,
    end_date           DATE,
    last_modified      TIMESTAMPTZ,
    naics_code         TEXT,
    naics_description  TEXT,
    psc_code           TEXT,
    pop_location_id    INT REFERENCES core.location(location_id)
);
CREATE INDEX IF NOT EXISTS award_recipient_idx ON core.award (recipient_entity_id);

CREATE TABLE IF NOT EXISTS core.risk_signal (
    risk_signal_id   SERIAL PRIMARY KEY,
    source_entity_id INT NOT NULL REFERENCES core.source_entity(source_entity_id) ON DELETE CASCADE,
    signal_type      TEXT NOT NULL,   -- exclusion | sanction | registration_inactive | company_inactive
    source           TEXT NOT NULL,
    severity         TEXT NOT NULL,   -- high | medium | low
    is_active        BOOLEAN NOT NULL,
    program          TEXT NOT NULL DEFAULT '',
    detail           TEXT,
    listed_on        DATE,
    UNIQUE (source_entity_id, signal_type, program)
);

-- Audit trail of every pairwise ER decision: what was compared, score, outcome.
CREATE TABLE IF NOT EXISTS core.er_decision (
    left_id   INT NOT NULL REFERENCES core.source_entity(source_entity_id) ON DELETE CASCADE,
    right_id  INT NOT NULL REFERENCES core.source_entity(source_entity_id) ON DELETE CASCADE,
    score     DOUBLE PRECISION NOT NULL,
    method    TEXT NOT NULL,          -- uei | fuzzy | llm
    is_match  BOOLEAN NOT NULL,
    reason    TEXT,
    decided_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (left_id, right_id)
);

-- ---------------------------------------------------------------- analytics
-- Views are recreated on every init so column changes apply cleanly.
DROP VIEW IF EXISTS analytics.supplier_names, analytics.risk_signals, analytics.awards,
                    analytics.agencies, analytics.suppliers CASCADE;

CREATE VIEW analytics.suppliers AS
SELECT s.supplier_id,
       s.canonical_name                         AS name,
       s.uei,
       s.country_code,
       s.state_code,
       array_to_string(s.sources, ',')          AS sources,
       COALESCE(a.n_awards, 0)                  AS n_awards,
       COALESCE(a.total_award_amount, 0)        AS total_award_amount,
       COALESCE(r.n_active_signals, 0)          AS n_active_risk_signals,
       CASE WHEN r.n_high > 0 THEN 'high'
            WHEN r.n_active_signals > 0 THEN 'medium'
            WHEN r.n_signals > 0 THEN 'low'
            ELSE 'none' END                     AS risk_level
FROM core.supplier s
LEFT JOIN (
    SELECT se.supplier_id, count(*) AS n_awards, sum(aw.amount) AS total_award_amount
    FROM core.award aw JOIN core.source_entity se ON se.source_entity_id = aw.recipient_entity_id
    GROUP BY se.supplier_id
) a ON a.supplier_id = s.supplier_id
LEFT JOIN (
    SELECT se.supplier_id,
           count(*) AS n_signals,
           count(*) FILTER (WHERE rs.is_active) AS n_active_signals,
           count(*) FILTER (WHERE rs.is_active AND rs.severity = 'high') AS n_high
    FROM core.risk_signal rs JOIN core.source_entity se ON se.source_entity_id = rs.source_entity_id
    GROUP BY se.supplier_id
) r ON r.supplier_id = s.supplier_id;

CREATE VIEW analytics.awards AS
SELECT aw.award_key                AS award_id,
       aw.piid,
       se.supplier_id,
       sup.canonical_name          AS supplier_name,
       se.name                     AS recipient_name_as_reported,
       ag.name                     AS agency,
       aw.sub_agency,
       aw.award_type,
       aw.description,
       aw.amount,
       aw.start_date,
       aw.end_date,
       aw.last_modified,
       aw.naics_code,
       aw.naics_description,
       loc.state_code              AS pop_state,
       loc.country_code            AS pop_country
FROM core.award aw
LEFT JOIN core.source_entity se ON se.source_entity_id = aw.recipient_entity_id
LEFT JOIN core.supplier sup     ON sup.supplier_id = se.supplier_id
LEFT JOIN core.agency ag        ON ag.agency_id = aw.agency_id
LEFT JOIN core.location loc     ON loc.location_id = aw.pop_location_id;

CREATE VIEW analytics.agencies AS
SELECT ag.agency_id, ag.toptier_code, ag.name,
       count(aw.award_key)              AS n_awards,
       COALESCE(sum(aw.amount), 0)      AS total_award_amount
FROM core.agency ag LEFT JOIN core.award aw ON aw.agency_id = ag.agency_id
GROUP BY ag.agency_id, ag.toptier_code, ag.name;

CREATE VIEW analytics.risk_signals AS
SELECT rs.risk_signal_id,
       se.supplier_id,
       sup.canonical_name AS supplier_name,
       se.name            AS listed_name,
       rs.signal_type, rs.source, rs.severity, rs.is_active, rs.program, rs.detail, rs.listed_on,
       rr.first_seen_at,  -- when OpsGraph first saw the list entry (listed_on is the publisher's date)
       -- "new": first seen in the last 7 days AND after the source's first load (on a fresh install every
       -- row is recent, but none is news). One definition for the API, the dashboard and NL questions.
       COALESCE(rr.first_seen_at >= now() - interval '7 days' AND rr.first_seen_at > fl.first_load_at, false)
                          AS is_new
FROM core.risk_signal rs
JOIN core.source_entity se ON se.source_entity_id = rs.source_entity_id
LEFT JOIN core.supplier sup ON sup.supplier_id = se.supplier_id
LEFT JOIN raw.record rr ON rr.source = se.source AND rr.source_key = se.source_key
LEFT JOIN (SELECT source, min(finished_at) AS first_load_at FROM ops.pipeline_run
           WHERE status = 'success' GROUP BY source) fl ON fl.source = rs.source;

CREATE VIEW analytics.supplier_names AS
SELECT se.supplier_id, se.source, se.name, se.uei, se.country_code, se.state_code,
       se.match_method, se.match_score
FROM core.source_entity se;

-- ---------------------------------------------------------------- read-only role
-- The NL-to-SQL connection logs in as opsgraph_reader. It can SELECT from the
-- analytics views and nothing else; every transaction is read-only and time-boxed.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'opsgraph_reader') THEN
        CREATE ROLE opsgraph_reader LOGIN PASSWORD 'opsgraph_reader';
    END IF;
END $$;
-- The password is set from READER_DATABASE_URL by db.init_db() on every init.
ALTER ROLE opsgraph_reader SET default_transaction_read_only = on;
ALTER ROLE opsgraph_reader SET statement_timeout = '5s';
ALTER ROLE opsgraph_reader SET idle_in_transaction_session_timeout = '30s';
ALTER ROLE opsgraph_reader SET search_path = analytics;
REVOKE ALL ON SCHEMA ops, raw, core FROM opsgraph_reader;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA analytics TO opsgraph_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA analytics TO opsgraph_reader;

-- Hardening that needs superuser (true for the local, Docker and CI setups). Skipped with a notice
-- otherwise, because the SQL guard and the grants above still hold.
DO $$
DECLARE f regprocedure;
BEGIN
    EXECUTE format('REVOKE TEMPORARY ON DATABASE %I FROM PUBLIC', current_database());
    ALTER ROLE opsgraph_reader SET temp_file_limit = '100MB';
    -- Functions that run SQL given as a string or read any table by name. EXECUTE is granted to PUBLIC
    -- by default, so it has to be revoked from PUBLIC (the owner role is unaffected).
    FOR f IN
        SELECT p.oid::regprocedure FROM pg_proc p
        WHERE p.pronamespace = 'pg_catalog'::regnamespace
          AND p.proname IN ('ts_stat', 'ts_rewrite', 'query_to_xml', 'query_to_xmlschema',
                            'query_to_xml_and_xmlschema', 'table_to_xml', 'table_to_xmlschema',
                            'table_to_xml_and_xmlschema', 'cursor_to_xml', 'cursor_to_xmlschema',
                            'schema_to_xml', 'schema_to_xmlschema', 'schema_to_xml_and_xmlschema',
                            'database_to_xml', 'database_to_xmlschema', 'database_to_xml_and_xmlschema')
    LOOP
        EXECUTE format('REVOKE EXECUTE ON FUNCTION %s FROM PUBLIC', f);
    END LOOP;
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'opsgraph: skipped superuser-only hardening of opsgraph_reader';
END $$;
