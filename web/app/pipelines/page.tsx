"use client";

// Pipelines: per-source ingestion status, a "Run pipeline" trigger, data-quality
// alerts and checks, and the run history.
//
// The run itself happens in a background thread on the API. We POST to start
// it, then poll GET /api/pipelines every 3 s for as long as job.running is true.

import { CircleCheck, History, LoaderCircle, Play } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import {
  EmptyState,
  HelpTip,
  JsonDetails,
  Mono,
  SourceChip,
  StatusBadge,
} from "@/components/data-display";
import { PageHeader } from "@/components/page-header";
import { CardSkeleton, ErrorState, LoadingText } from "@/components/states";
import { Alert, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { ApiError, apiPost, useApi } from "@/lib/api";
import { useCan } from "@/lib/session";
import { dt, num } from "@/lib/format";
import type { DqCheck, PipelineRun, Pipelines, SourceStatus } from "@/lib/types";

const POLL_MS = 3000;

const HELP = {
  watermark:
    "The bookmark where the next incremental fetch resumes — a date and page, a dataset version or a Last-Modified time, depending on the source. Only data newer than this is fetched.",
  retries: "HTTP requests that were retried after a timeout, rate limit or server error.",
  dq: "Automatic checks run after each ingest (row counts, null rates, duplicates…). Warn or fail means the metric crossed its threshold.",
};

export default function PipelinesPage() {
  const { data, error, loading, reload } = useApi<Pipelines>("/api/pipelines");
  const [starting, setStarting] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const running = !!data?.job.running;
  const canRun = useCan("run_pipelines");

  // Poll while a job is running. The effect re-arms each time `data` changes,
  // so polling stops by itself on the first response with running=false.
  useEffect(() => {
    if (!running) return;
    const t = setTimeout(reload, POLL_MS);
    return () => clearTimeout(t);
  }, [running, data, reload]);

  async function runPipeline() {
    setStarting(true);
    setRunError(null);
    try {
      // Empty sources list = all available sources; resolve = re-run entity resolution after.
      await apiPost("/api/pipelines/run", { sources: [], resolve: true });
    } catch (e) {
      // 409 means someone (maybe another tab) already started a run — just show it.
      setRunError(
        e instanceof ApiError && e.status === 409
          ? "A run is already in progress."
          : (e as Error).message,
      );
    } finally {
      setStarting(false);
      reload(); // picks up job.running=true and starts the polling loop above
    }
  }

  return (
    <>
      <PageHeader
        title="Pipelines"
        description="Incremental ingestion from each public source, the data-quality checks that run after every load, and the run history."
        actions={
          canRun ? (
            <Button onClick={runPipeline} disabled={running || starting || !data}>
              {running || starting ? (
                <LoaderCircle className="animate-spin" aria-hidden="true" />
              ) : (
                <Play aria-hidden="true" />
              )}
              {running ? "Running…" : starting ? "Starting…" : "Run pipeline"}
            </Button>
          ) : (
            <p className="max-w-56 text-right text-xs text-muted-foreground">
              Running the pipelines needs the data engineer role.
            </p>
          )
        }
      />

      {error && (
        <ErrorState what="pipeline status" error={error} onRetry={reload} retrying={loading} />
      )}
      {runError && (
        <Alert tone="warning" className="mb-6">
          <AlertTitle>The pipeline didn&apos;t start</AlertTitle>
          <p>{runError}</p>
        </Alert>
      )}
      {!data && loading && (
        <div className="space-y-6">
          <LoadingText what="pipeline status" />
          <CardSkeleton rows={5} cols={8} />
          <CardSkeleton rows={4} cols={5} />
        </div>
      )}
      {data && <JobBanner job={data.job} />}
      {data && <Body d={data} />}
    </>
  );
}

function JobBanner({ job }: { job: Pipelines["job"] }) {
  if (job.running)
    return (
      <Alert
        tone="info"
        className="mb-6"
        icon={
          <LoaderCircle className="animate-spin motion-reduce:animate-none" aria-hidden="true" />
        }
      >
        <AlertTitle>Pipeline running since {dt(job.started_at)}</AlertTitle>
        <p>
          Fetching sources and re-resolving entities. This can take several minutes; this page
          refreshes every {POLL_MS / 1000}s.
        </p>
      </Alert>
    );
  // The API keeps the last job's result in memory (until it restarts).
  if (!job.finished_at) return null;
  return (
    <Alert tone={job.error ? "danger" : "success"} className="mb-6">
      <AlertTitle>
        Last triggered run finished {dt(job.finished_at)}
        {job.error ? " with an error" : " successfully"}
      </AlertTitle>
      {job.error && <p className="font-mono text-xs break-all">{job.error}</p>}
      {job.log.length > 0 && (
        <JsonDetails value={job.log} summary={`Job log (${job.log.length} steps)`} />
      )}
    </Alert>
  );
}

function SectionCard({
  title,
  description,
  extra,
  children,
}: {
  title: ReactNode;
  description: ReactNode;
  extra?: ReactNode;
  children: ReactNode;
}) {
  return (
    <Card>
      <CardHeader>
        <div className="space-y-1">
          <CardTitle className="flex items-center gap-1">{title}</CardTitle>
          <CardDescription>{description}</CardDescription>
        </div>
        {extra}
      </CardHeader>
      <CardContent className="px-0 sm:px-0">{children}</CardContent>
    </Card>
  );
}

function HeadWithHelp({
  children,
  help,
  numeric,
}: {
  children: string;
  help: string;
  numeric?: boolean;
}) {
  return (
    <TableHead numeric={numeric}>
      <span className="inline-flex items-center gap-1">
        {children}
        <HelpTip label={children.toLowerCase()}>{help}</HelpTip>
      </span>
    </TableHead>
  );
}

function Body({ d }: { d: Pipelines }) {
  const neverRun = d.runs.length === 0 && d.sources.every((s) => !s.last_run);
  return (
    <div className="space-y-6">
      {neverRun && (
        <Card>
          <EmptyState
            icon={<History className="size-6" aria-hidden="true" />}
            title="No data yet — run the pipeline"
          >
            Nothing has been ingested so far. Press “Run pipeline” above to fetch every available
            source and resolve entities. A full first run takes a few minutes.
          </EmptyState>
        </Card>
      )}

      <SectionCard
        title="Sources"
        description="Status of the latest run per source. Unavailable sources need an API key in the backend configuration."
      >
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Source</TableHead>
              <TableHead>Availability</TableHead>
              <TableHead>Last run</TableHead>
              <TableHead numeric>Fetched</TableHead>
              <TableHead numeric>New</TableHead>
              <TableHead numeric>Changed</TableHead>
              <TableHead numeric>Unchanged</TableHead>
              <HeadWithHelp numeric help={HELP.retries}>
                Retries
              </HeadWithHelp>
              <HeadWithHelp help={HELP.watermark}>Watermark</HeadWithHelp>
              <TableHead>Last success</TableHead>
              <TableHead>Message</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {d.sources.map((s) => {
              const r = s.last_run;
              return (
                <TableRow key={s.source}>
                  <TableCell className="font-mono text-xs font-semibold whitespace-nowrap">
                    {s.source}
                  </TableCell>
                  <TableCell className="min-w-40">
                    {s.available ? (
                      <StatusBadge value="available" />
                    ) : (
                      <>
                        <StatusBadge value="unavailable" />
                        <div className="mt-1 text-xs text-muted-foreground">
                          {s.unavailable_reason}
                        </div>
                      </>
                    )}
                  </TableCell>
                  <TableCell>
                    {r ? (
                      <StatusBadge value={r.status} />
                    ) : (
                      <span className="text-muted-foreground">never</span>
                    )}
                  </TableCell>
                  <TableCell numeric>{r ? num(r.rows_fetched) : "—"}</TableCell>
                  <TableCell numeric>{r ? num(r.rows_inserted) : "—"}</TableCell>
                  <TableCell numeric>{r ? num(r.rows_updated) : "—"}</TableCell>
                  <TableCell numeric>{r ? num(r.rows_unchanged) : "—"}</TableCell>
                  <TableCell numeric>{r ? num(r.http_retries) : "—"}</TableCell>
                  <TableCell className="whitespace-nowrap">
                    <Mono value={s.watermark} max={28} />
                  </TableCell>
                  <TableCell className="whitespace-nowrap">{dt(s.last_success_at)}</TableCell>
                  <TableCell className="min-w-64 text-xs">{r?.message ?? "—"}</TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      </SectionCard>

      <RowsChart sources={d.sources} />

      <div className="grid gap-6 lg:grid-cols-2">
        <SectionCard
          title={
            <>
              Data-quality alerts <HelpTip label="a data-quality check">{HELP.dq}</HelpTip>
            </>
          }
          description="Latest checks that warned or failed."
          extra={
            <StatusBadge
              value={`${d.dq_alerts.length} open`}
              tone={d.dq_alerts.length ? "warning" : "success"}
            />
          }
        >
          <DqAlerts rows={d.dq_alerts} />
        </SectionCard>
        <SectionCard
          title="Latest checks"
          description="The most recent result of every check, by source."
        >
          <LatestChecks rows={d.dq_latest} />
        </SectionCard>
      </div>

      <SectionCard title="Run history" description="Every ingestion run, newest first.">
        <RunHistory runs={d.runs} />
      </SectionCard>
    </div>
  );
}

/**
 * Stacked bar per source: what the last run did with the rows it fetched.
 * Segment widths are shares of that run's total; exact counts are printed in the legend row.
 */
function RowsChart({ sources }: { sources: SourceStatus[] }) {
  const rows = sources.filter((s) => s.last_run);
  if (rows.length === 0) return null;
  const SEG = [
    { key: "rows_inserted", label: "New", cls: "bg-primary" },
    { key: "rows_updated", label: "Changed", cls: "bg-warning" },
    { key: "rows_unchanged", label: "Unchanged", cls: "bg-muted-foreground" },
  ] as const;
  return (
    <Card>
      <CardHeader>
        <div className="space-y-1">
          <CardTitle>Rows by outcome, last run</CardTitle>
          <CardDescription>
            Of the rows each source returned, how many were new, changed or already up to date.
          </CardDescription>
        </div>
        <ul className="flex flex-wrap gap-4 text-xs text-muted-foreground" aria-label="Legend">
          {SEG.map((s) => (
            <li key={s.key} className="flex items-center gap-1">
              <span className={`size-3 rounded-sm ${s.cls}`} aria-hidden="true" />
              {s.label}
            </li>
          ))}
        </ul>
      </CardHeader>
      <CardContent>
        <ul className="space-y-4">
          {rows.map((s) => {
            const r = s.last_run!;
            const total = r.rows_inserted + r.rows_updated + r.rows_unchanged;
            return (
              <li key={s.source}>
                <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 text-sm">
                  <span className="font-mono text-xs font-semibold">{s.source}</span>
                  <span className="text-xs text-muted-foreground tabular-nums">
                    {SEG.map((g) => `${g.label} ${num(r[g.key])}`).join(" · ")}
                  </span>
                </div>
                <div
                  className="mt-1 flex h-3 overflow-hidden rounded-full bg-muted"
                  aria-hidden="true"
                >
                  {total > 0 &&
                    SEG.map((g) =>
                      r[g.key] > 0 ? (
                        <div
                          key={g.key}
                          className={g.cls}
                          style={{ width: `${(r[g.key] / total) * 100}%` }}
                        />
                      ) : null,
                    )}
                </div>
                {total === 0 && (
                  <p className="mt-1 text-xs text-muted-foreground">
                    No rows processed ({r.status}).
                  </p>
                )}
              </li>
            );
          })}
        </ul>
      </CardContent>
    </Card>
  );
}

/** "metric vs threshold" — numbers can be rates (0.02) or counts, so show them raw. */
const metricVs = (c: DqCheck) => `${c.metric ?? "—"} vs ${c.threshold ?? "—"}`;

function DqAlerts({ rows }: { rows: DqCheck[] }) {
  if (rows.length === 0)
    return (
      <EmptyState icon={<CircleCheck className="size-6" aria-hidden="true" />} title="All clear">
        No open data-quality alerts — every latest check passed.
      </EmptyState>
    );
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Source</TableHead>
          <TableHead>Check</TableHead>
          <TableHead>Status</TableHead>
          <TableHead>Metric vs threshold</TableHead>
          <TableHead>Details</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {rows.map((c) => (
          <TableRow key={c.dq_id}>
            <TableCell>
              <SourceChip>{c.source}</SourceChip>
            </TableCell>
            <TableCell className="font-mono text-xs">{c.check_name}</TableCell>
            <TableCell>
              <StatusBadge value={c.status} />
            </TableCell>
            <TableCell className="font-mono text-xs whitespace-nowrap">{metricVs(c)}</TableCell>
            <TableCell>
              <JsonDetails value={c.details} />
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

function LatestChecks({ rows }: { rows: DqCheck[] }) {
  if (rows.length === 0)
    return (
      <EmptyState title="No checks have run yet">
        Checks run automatically after each pipeline run.
      </EmptyState>
    );
  // Group by source, preserving the API's order.
  const groups = new Map<string, DqCheck[]>();
  for (const c of rows) groups.set(c.source, [...(groups.get(c.source) ?? []), c]);
  return (
    <div className="space-y-4">
      {[...groups].map(([source, checks]) => (
        <div key={source}>
          <h3 className="px-4 pb-2 font-mono text-xs font-semibold sm:px-6">{source}</h3>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Check</TableHead>
                <TableHead>Status</TableHead>
                <TableHead>Metric vs threshold</TableHead>
                <TableHead>Details</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {checks.map((c) => (
                <TableRow key={c.dq_id}>
                  <TableCell className="font-mono text-xs">{c.check_name}</TableCell>
                  <TableCell>
                    <StatusBadge value={c.status} />
                  </TableCell>
                  <TableCell className="font-mono text-xs whitespace-nowrap text-muted-foreground">
                    {metricVs(c)}
                  </TableCell>
                  <TableCell>
                    <JsonDetails value={c.details} />
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      ))}
    </div>
  );
}

function RunHistory({ runs }: { runs: PipelineRun[] }) {
  if (runs.length === 0)
    return (
      <EmptyState title="No runs yet">
        Press “Run pipeline” to start the first ingestion.
      </EmptyState>
    );
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead numeric>#</TableHead>
          <TableHead>Source</TableHead>
          <TableHead>Status</TableHead>
          <TableHead>Started</TableHead>
          <TableHead>Finished</TableHead>
          <TableHead numeric>Fetched</TableHead>
          <TableHead numeric>New</TableHead>
          <TableHead numeric>Changed</TableHead>
          <TableHead numeric>Unchanged</TableHead>
          <TableHead numeric>Retries</TableHead>
          <HeadWithHelp help={HELP.watermark}>Watermark before → after</HeadWithHelp>
          <TableHead>Message</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {runs.map((r) => (
          <TableRow key={r.run_id}>
            <TableCell numeric>{r.run_id}</TableCell>
            <TableCell>
              <SourceChip>{r.source}</SourceChip>
            </TableCell>
            <TableCell>
              <StatusBadge value={r.status} />
            </TableCell>
            <TableCell className="whitespace-nowrap">{dt(r.started_at)}</TableCell>
            <TableCell className="whitespace-nowrap">{dt(r.finished_at)}</TableCell>
            <TableCell numeric>{num(r.rows_fetched)}</TableCell>
            <TableCell numeric>{num(r.rows_inserted)}</TableCell>
            <TableCell numeric>{num(r.rows_updated)}</TableCell>
            <TableCell numeric>{num(r.rows_unchanged)}</TableCell>
            <TableCell numeric>{num(r.http_retries)}</TableCell>
            <TableCell className="whitespace-nowrap">
              <Mono value={r.watermark_before} max={20} />
              <span className="px-1 text-muted-foreground" aria-label="to">
                →
              </span>
              <Mono value={r.watermark_after} max={20} />
            </TableCell>
            <TableCell className="min-w-64 text-xs">{r.message ?? "—"}</TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
