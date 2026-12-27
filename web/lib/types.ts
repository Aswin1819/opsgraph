// Response shapes of the FastAPI backend (opsgraph/backend/opsgraph/api.py).
// Written from real responses. NUMERIC columns arrive as JSON numbers.
// Nullable fields are typed `| null` where the backend actually sends null.

export type RiskLevel = "high" | "medium" | "low" | "none";

// ---- /api/health
export interface Health {
  ok: boolean;
  llm: string;
}

// ---- data freshness (overview, supplier, ask, screen)
export interface Freshness {
  source: string;
  last_success_at: string | null;
  age_days: number | null;
  last_run_status: string | null;
  stale: boolean;
  stale_reason: string | null;
}

// ---- /api/overview
export interface Signal {
  signal_type: string; // "sanction" | "exclusion" | ...
  source: string; // "ofac_sdn" | "sam_exclusions" | ...
  severity: string; // "high" | "medium" | "low"
  program: string | null;
  detail: string | null;
  listed_name: string | null;
  first_seen_at?: string | null; // when OpsGraph first loaded the list entry
  is_new?: boolean; // first seen in the last 7 days, after the source's first load
}

export interface FlaggedSupplier {
  supplier_id: number;
  name: string;
  uei: string | null;
  state_code: string | null;
  country_code: string | null;
  sources: string; // comma-separated, e.g. "ofac_sdn,sam_exclusions"
  n_awards: number;
  total_award_amount: number;
  risk_level: RiskLevel;
  n_active_risk_signals: number;
  signals: Signal[] | null;
  newly_flagged: boolean;
}

export interface Overview {
  kpis: {
    suppliers: number;
    suppliers_with_awards: number;
    multi_source_suppliers: number;
    source_records: number;
    awards: number;
    award_total: number;
    flagged_awardees: number;
    active_signals: number;
    open_dq_alerts: number;
  };
  flagged: FlaggedSupplier[];
  top_agencies: { name: string; n_awards: number; total_award_amount: number }[];
  signals_by_type: { signal_type: string; source: string; severity: string; n: number }[];
  records_by_source: { source: string; records: number }[];
  freshness: Freshness[];
}

// ---- /api/suppliers
export interface SupplierRow {
  supplier_id: number;
  name: string;
  uei: string | null;
  country_code: string | null;
  state_code: string | null;
  sources: string;
  n_awards: number;
  total_award_amount: number;
  n_active_risk_signals: number;
  risk_level: RiskLevel;
}

export interface SupplierList {
  total: number;
  items: SupplierRow[];
}

// ---- /api/suppliers/{id}
export interface SourceRecord {
  source_entity_id: number;
  source: string;
  source_key: string;
  entity_kind: string;
  name: string;
  aliases: string[] | null;
  uei: string | null;
  country_code: string | null;
  state_code: string | null;
  city: string | null;
  match_method: string | null; // "seed" | "uei" | "fuzzy" | ...
  match_score: number | null;
}

export interface Award {
  award_id: string;
  piid: string | null;
  agency: string | null;
  sub_agency: string | null;
  award_type: string | null;
  description: string | null;
  amount: number | null;
  start_date: string | null;
  end_date: string | null;
  recipient_name_as_reported: string | null;
}

export interface RiskSignal extends Signal {
  risk_signal_id: number;
  supplier_id: number;
  supplier_name: string;
  is_active: boolean;
  listed_on: string | null;
  source_key: string;
  why: string; // plain-English: which list entry, and how it was tied to this supplier
}

export interface ErDecision {
  left_id: number;
  right_id: number;
  left_name: string;
  left_source: string;
  right_name: string;
  right_source: string;
  score: number;
  method: string;
  is_match: boolean;
  reason: string | null;
}

export interface SupplierDetail {
  supplier: SupplierRow;
  records: SourceRecord[];
  awards: Award[];
  signals: RiskSignal[];
  er_decisions: ErDecision[];
  freshness: Freshness[];
  history: SupplierHistoryEvent[];
}

/** A merge or split that involved this supplier ID (core.supplier_lineage). */
export interface SupplierHistoryEvent {
  at: string;
  event: "merged_into" | "split_from";
  other_id: number;
  text: string;
}

/** An old supplier link: the ID was retired by a merge or split (core.supplier_registry). */
export interface SupplierMoved {
  from: number;
  from_name: string | null;
  status: "merged" | "split" | "retired";
  changed_at: string | null;
  to: number | null;
  to_name: string | null;
}

// ---- /api/pipelines
export interface PipelineRun {
  run_id: number;
  source: string;
  started_at: string;
  finished_at: string | null;
  status: string; // "running" | "success" | "failed" | "skipped"
  watermark_before: string | null;
  watermark_after: string | null;
  rows_fetched: number;
  rows_inserted: number;
  rows_updated: number;
  rows_unchanged: number;
  http_retries: number;
  message: string | null;
}

export interface SourceStatus {
  source: string;
  available: boolean;
  unavailable_reason: string; // "" when available
  watermark: string | null; // may itself be a JSON string, e.g. '{"date": "...", "page": 31}'
  last_success_at: string | null;
  last_run: PipelineRun | null;
}

export interface DqCheck {
  dq_id: number;
  run_id: number;
  source: string;
  check_name: string;
  status: string; // "pass" | "warn" | "fail"
  metric: number | null;
  threshold: number | null;
  details: unknown; // free-form JSON object
  created_at: string;
}

export interface Job {
  running: boolean;
  // NOTE: these two are Unix epoch *seconds* (Python time.time()), not ISO strings.
  started_at: number | null;
  finished_at: number | null;
  log: unknown[]; // one free-form object per source step
  started_by?: string | null; // the signed-in user who started the run
  error: string | null;
}

export interface Pipelines {
  sources: SourceStatus[];
  runs: PipelineRun[];
  dq_latest: DqCheck[];
  dq_alerts: DqCheck[];
  job: Job;
}

// ---- /api/er
export interface PRF {
  precision: number;
  recall: number;
  f1: number;
  tp?: number;
  fp?: number;
  fn?: number;
}

// Each part can be null independently (e.g. population is null when the
// OpenSanctions gold links were not loaded for this run).
export interface ErEval {
  sample: null | {
    n_pairs: number;
    n_positive: number;
    threshold: number;
    rules_only: PRF;
    with_llm_tiebreak?: (PRF & { model?: string; seconds?: number }) | null;
  };
  sweep: (PRF & { threshold: number })[] | null;
  population:
    | null
    | (PRF & {
        gold_links: number;
        predicted_links: number;
        blocking_recall: number;
        ofac_entities?: number;
        sam_organisations?: number;
      });
}

export interface ReviewPair {
  left_id: number;
  right_id: number;
  left_name: string;
  left_source: string;
  left_country: string | null;
  right_name: string;
  right_source: string;
  right_country: string | null;
  score: number;
  reason: string | null;
  left_supplier: number | null;
  right_supplier: number | null;
}

export interface Er {
  stats: {
    source_records: number;
    suppliers: number;
    multi_source_suppliers: number;
    matched_pairs: number;
    review_queue: number;
  };
  by_method: { match_method: string; n: number }[];
  source_combinations: { sources: string; n: number }[];
  review_queue: ReviewPair[];
  eval: ErEval | null;
}

// ---- /api/ask
export interface AskResult {
  question: string;
  sql: string | null; // what the model proposed
  executed_sql: string | null; // what actually ran (schema-qualified, LIMIT enforced)
  explanation: string | null;
  refused: boolean;
  refusal_reason: string | null;
  refused_by: "model" | "guard" | "database" | "llm_error" | null;
  columns: string[];
  rows: unknown[][];
  row_count: number;
  truncated: boolean;
  model: string;
  latency_ms: number;
  repaired: boolean;
  data_as_of: Freshness[];
}

// ---- /api/screen
export interface ScreenHit {
  source_entity_id: number;
  source: string;
  source_key: string;
  listed_name: string;
  uei: string | null;
  country_code: string | null;
  supplier_id: number | null;
  score: number;
  decision: "match" | "possible match";
  reason: string;
  active: boolean;
  signals: {
    signal_type: string;
    severity: string;
    is_active: boolean;
    program: string;
    detail: string | null;
    listed_on: string | null;
  }[];
}

export interface ScreenResult {
  verdict: "match" | "possible match" | "clear" | "incomplete" | "invalid";
  complete?: boolean;
  query?: {
    name: string;
    name_normalised: string;
    uei: string | null;
    country: string | null;
    cage: string | null;
  };
  registration?: {
    checked: boolean;
    message: string;
    status?: string;
    expires?: string | null;
  };
  records_compared?: number;
  hits: ScreenHit[];
  warnings: string[];
  lists_as_of?: Freshness[];
}

export interface AskExamples {
  model: string;
  eval: Record<string, unknown> | null;
  examples: string[];
}
