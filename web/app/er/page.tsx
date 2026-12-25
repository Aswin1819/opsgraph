"use client";

// Entity resolution: how source records were clustered into suppliers, how
// accurate that is (against labelled pairs and against OpenSanctions' curated
// OFAC↔SAM links), and the queue of borderline pairs a human should review.

import { CircleCheck } from "lucide-react";
import type { ReactNode } from "react";
import { Bars, EmptyState, HelpTip, Kpi, SourceChip, TextLink } from "@/components/data-display";
import { PageHeader } from "@/components/page-header";
import {
  BarsSkeleton,
  CardSkeleton,
  ErrorState,
  KpiSkeletons,
  LoadingText,
} from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useApi } from "@/lib/api";
import { num, pct } from "@/lib/format";
import type { Er, ErEval, PRF } from "@/lib/types";

const HELP = {
  review:
    "Pairs whose match score fell in the review band: too similar to ignore, not similar enough to merge automatically. A person should decide.",
  precision: "Of the links OpsGraph made, the share that are correct.",
  recall: "Of the true links, the share OpsGraph found.",
  blocking:
    "Share of true pairs that survived candidate blocking (the cheap pre-filter). Recall can never be higher than this.",
};

export default function ErPage() {
  const { data, error, loading, reload } = useApi<Er>("/api/er");
  return (
    <>
      <PageHeader
        title="Entity resolution"
        description="How records from different sources were merged into suppliers, how accurate that is, and the borderline pairs waiting for a human."
      />
      {error && (
        <ErrorState
          what="entity-resolution results"
          error={error}
          onRetry={reload}
          retrying={loading}
        />
      )}
      {!data && loading && (
        <>
          <LoadingText what="entity-resolution results" />
          <KpiSkeletons count={5} />
          <div className="mb-6 grid gap-6 lg:grid-cols-2">
            <CardSkeleton rows={3} cols={5} />
            <BarsSkeleton rows={3} />
          </div>
          <CardSkeleton rows={6} cols={6} />
        </>
      )}
      {data && <Body d={data} />}
    </>
  );
}

function SectionCard({
  title,
  description,
  extra,
  children,
  flush,
}: {
  title: ReactNode;
  description?: ReactNode;
  extra?: ReactNode;
  children: ReactNode;
  flush?: boolean;
}) {
  return (
    <Card>
      <CardHeader>
        <div className="space-y-1">
          <CardTitle className="flex items-center gap-1">{title}</CardTitle>
          {description && <CardDescription>{description}</CardDescription>}
        </div>
        {extra}
      </CardHeader>
      <CardContent className={flush ? "px-0 sm:px-0" : undefined}>{children}</CardContent>
    </Card>
  );
}

function Body({ d }: { d: Er }) {
  const s = d.stats;
  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-5">
        <Kpi label="Source records" value={num(s.source_records)} sub="rows from all sources" />
        <Kpi label="Suppliers" value={num(s.suppliers)} sub="after clustering" />
        <Kpi
          label="Multi-source suppliers"
          value={num(s.multi_source_suppliers)}
          sub="linked across 2+ sources"
        />
        <Kpi label="Matched pairs" value={num(s.matched_pairs)} sub="record pairs merged" />
        <Kpi
          label="Review queue"
          value={num(s.review_queue)}
          sub="pairs in the review band"
          help={HELP.review}
          tone={s.review_queue > 0 ? "warning" : undefined}
        />
      </div>

      <div className="grid gap-6 lg:grid-cols-2">
        <div className="flex min-w-0 flex-col gap-6">
          <SectionCard
            title="Evaluation"
            description="Accuracy measured against labelled pairs and against curated OFAC↔SAM links."
            flush
          >
            {d.eval ? (
              <EvalCard ev={d.eval} />
            ) : (
              <EmptyState title="No evaluation has been run yet">
                Run the entity-resolution evaluation in the backend to see precision and recall
                here.
              </EmptyState>
            )}
          </SectionCard>
          {d.eval?.sweep && d.eval.sweep.length > 1 && (
            <SectionCard
              title="Precision and recall vs threshold"
              description="Labelled sample. A higher threshold makes fewer, safer links."
            >
              <SweepChart sweep={d.eval.sweep} current={d.eval.sample?.threshold ?? null} />
            </SectionCard>
          )}
        </div>
        <div className="flex min-w-0 flex-col gap-6">
          <SectionCard
            title="How records joined their supplier"
            description="seed = first record of a cluster · uei = exact identifier match · fuzzy = name similarity above the threshold"
          >
            <Bars
              label="Records by match method"
              rows={d.by_method.map((m) => ({
                key: m.match_method,
                label: m.match_method,
                value: m.n,
              }))}
            />
          </SectionCard>
          <SectionCard
            title="Suppliers by source combination"
            description="Which sources each supplier's records came from."
          >
            <Bars
              label="Suppliers by source combination"
              rows={d.source_combinations.map((c) => ({
                key: c.sources,
                label: <span className="font-mono text-xs">{c.sources}</span>,
                value: c.n,
              }))}
            />
          </SectionCard>
        </div>
      </div>

      <SectionCard
        title={
          <>
            Review queue <HelpTip label="the review queue">{HELP.review}</HelpTip>
          </>
        }
        description="Highest-scoring ambiguous pairs first. Click a name to open its supplier."
        extra={
          <span className="text-sm text-muted-foreground tabular-nums">
            Showing {num(d.review_queue.length)} of {num(s.review_queue)}
          </span>
        }
        flush
      >
        <ReviewQueue rows={d.review_queue} />
      </SectionCard>
    </div>
  );
}

function PrfCells({ m }: { m: PRF }) {
  return (
    <>
      <TableCell numeric>{pct(m.precision)}</TableCell>
      <TableCell numeric>{pct(m.recall)}</TableCell>
      <TableCell numeric>{pct(m.f1)}</TableCell>
      <TableCell numeric className="text-muted-foreground">
        {m.tp == null ? "—" : `${m.tp} / ${m.fp} / ${m.fn}`}
      </TableCell>
    </>
  );
}

function PrfHeads() {
  return (
    <>
      <TableHead numeric>
        <span className="inline-flex items-center gap-1">
          Precision <HelpTip label="precision">{HELP.precision}</HelpTip>
        </span>
      </TableHead>
      <TableHead numeric>
        <span className="inline-flex items-center gap-1">
          Recall <HelpTip label="recall">{HELP.recall}</HelpTip>
        </span>
      </TableHead>
      <TableHead numeric>F1</TableHead>
      <TableHead numeric title="true positives / false positives / false negatives">
        TP / FP / FN
      </TableHead>
    </>
  );
}

function EvalCard({ ev }: { ev: ErEval }) {
  const { sample, population: pop } = ev;
  return (
    <div className="space-y-6">
      {sample ? (
        <SampleEval sample={sample} />
      ) : (
        <p className="px-4 text-sm text-muted-foreground sm:px-6">No labelled-sample evaluation.</p>
      )}
      {pop ? (
        <PopulationEval pop={pop} />
      ) : (
        <p className="px-4 text-sm text-muted-foreground sm:px-6">
          No population evaluation (gold links not available).
        </p>
      )}
    </div>
  );
}

function SampleEval({ sample }: { sample: NonNullable<ErEval["sample"]> }) {
  const llm = sample.with_llm_tiebreak;
  return (
    <div>
      <h3 className="px-4 pb-2 text-sm font-semibold sm:px-6">
        Labelled sample — {num(sample.n_pairs)} pairs ({num(sample.n_positive)} true matches),
        threshold {sample.threshold}
      </h3>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Method</TableHead>
            <PrfHeads />
          </TableRow>
        </TableHeader>
        <TableBody>
          <TableRow>
            <TableCell className="whitespace-nowrap">Rules only</TableCell>
            <PrfCells m={sample.rules_only} />
          </TableRow>
          {llm && (
            <TableRow>
              <TableCell className="min-w-40">
                Rules + LLM tiebreak
                {/* "fake" = offline stand-in heuristic, not Claude: it proves the wiring only */}
                {llm.model && (
                  <div className="text-xs text-muted-foreground">
                    {llm.model === "fake" ? "offline stand-in, not Claude" : llm.model}
                  </div>
                )}
              </TableCell>
              <PrfCells m={llm} />
            </TableRow>
          )}
        </TableBody>
      </Table>
    </div>
  );
}

function PopulationEval({ pop }: { pop: NonNullable<ErEval["population"]> }) {
  return (
    <div>
      <h3 className="px-4 pb-2 text-sm font-semibold sm:px-6">
        Population — vs OpenSanctions curated OFAC↔SAM links
      </h3>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead numeric>Gold links</TableHead>
            <TableHead numeric>Predicted</TableHead>
            <PrfHeads />
            <TableHead numeric>
              <span className="inline-flex items-center gap-1">
                Blocking recall <HelpTip label="blocking recall">{HELP.blocking}</HelpTip>
              </span>
            </TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          <TableRow>
            <TableCell numeric>{num(pop.gold_links)}</TableCell>
            <TableCell numeric>{num(pop.predicted_links)}</TableCell>
            <PrfCells m={pop} />
            <TableCell numeric>{pct(pop.blocking_recall)}</TableCell>
          </TableRow>
        </TableBody>
      </Table>
    </div>
  );
}

/**
 * Inline-SVG line chart: x = threshold, y = 0..1. Two series (precision solid,
 * recall dashed, so they differ by more than colour), plus a dotted vertical
 * line at the threshold currently in use.
 */
function SweepChart({
  sweep,
  current,
}: {
  sweep: NonNullable<ErEval["sweep"]>;
  current: number | null;
}) {
  const W = 480,
    H = 220,
    L = 40,
    R = 12,
    T = 12,
    B = 32; // size + margins
  const xs = sweep.map((p) => p.threshold);
  const x0 = Math.min(...xs),
    x1 = Math.max(...xs);
  const sx = (x: number) => L + ((x - x0) / (x1 - x0 || 1)) * (W - L - R);
  const sy = (y: number) => T + (1 - y) * (H - T - B);
  const line = (key: "precision" | "recall") =>
    sweep.map((p) => `${sx(p.threshold)},${sy(p[key])}`).join(" ");
  const yTicks = [0, 0.25, 0.5, 0.75, 1];

  return (
    <figure>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="h-auto w-full"
        role="img"
        aria-label={`Precision and recall by match threshold, from ${x0} to ${x1}${current != null ? `; current threshold ${current}` : ""}.`}
      >
        {yTicks.map((y) => (
          <g key={y}>
            <line x1={L} x2={W - R} y1={sy(y)} y2={sy(y)} stroke="var(--border)" />
            <text
              x={L - 8}
              y={sy(y) + 4}
              fontSize="11"
              textAnchor="end"
              fill="var(--muted-foreground)"
              className="tabular-nums"
            >
              {y * 100}%
            </text>
          </g>
        ))}
        {xs.map((x, i) =>
          i % 2 === 0 ? (
            <text
              key={x}
              x={sx(x)}
              y={H - 12}
              fontSize="11"
              textAnchor="middle"
              fill="var(--muted-foreground)"
              className="tabular-nums"
            >
              {x}
            </text>
          ) : null,
        )}
        {current != null && (
          <line
            x1={sx(current)}
            x2={sx(current)}
            y1={T}
            y2={H - B}
            stroke="var(--muted-foreground)"
            strokeDasharray="2 3"
          />
        )}
        <polyline
          points={line("precision")}
          fill="none"
          stroke="var(--primary)"
          strokeWidth="2.5"
          strokeLinejoin="round"
        />
        <polyline
          points={line("recall")}
          fill="none"
          stroke="var(--warning)"
          strokeWidth="2.5"
          strokeDasharray="6 4"
          strokeLinejoin="round"
        />
      </svg>
      <figcaption className="mt-2 flex flex-wrap gap-4 text-xs text-muted-foreground">
        <span className="inline-flex items-center gap-2">
          <svg width="20" height="4" aria-hidden="true">
            <line x1="0" x2="20" y1="2" y2="2" stroke="var(--primary)" strokeWidth="2.5" />
          </svg>
          Precision
        </span>
        <span className="inline-flex items-center gap-2">
          <svg width="20" height="4" aria-hidden="true">
            <line
              x1="0"
              x2="20"
              y1="2"
              y2="2"
              stroke="var(--warning)"
              strokeWidth="2.5"
              strokeDasharray="6 4"
            />
          </svg>
          Recall
        </span>
        {current != null && (
          <span className="inline-flex items-center gap-2">
            <svg width="4" height="12" aria-hidden="true">
              <line
                x1="2"
                x2="2"
                y1="0"
                y2="12"
                stroke="var(--muted-foreground)"
                strokeDasharray="2 3"
              />
            </svg>
            Current threshold ({current})
          </span>
        )}
      </figcaption>
    </figure>
  );
}

function ReviewQueue({ rows }: { rows: Er["review_queue"] }) {
  if (rows.length === 0)
    return (
      <EmptyState
        icon={<CircleCheck className="size-6" aria-hidden="true" />}
        title="Queue is empty"
      >
        Nothing in the review band — every candidate pair was confidently matched or rejected.
      </EmptyState>
    );
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Left record</TableHead>
          <TableHead>Country</TableHead>
          <TableHead>Right record</TableHead>
          <TableHead>Country</TableHead>
          <TableHead numeric>Score</TableHead>
          <TableHead>Reason</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {rows.map((r) => (
          <TableRow key={`${r.left_id}-${r.right_id}`}>
            <TableCell className="min-w-56">
              <SupplierName name={r.left_name} id={r.left_supplier} />{" "}
              <SourceChip>{r.left_source}</SourceChip>
            </TableCell>
            <TableCell>{r.left_country ?? "—"}</TableCell>
            <TableCell className="min-w-56">
              <SupplierName name={r.right_name} id={r.right_supplier} />{" "}
              <SourceChip>{r.right_source}</SourceChip>
            </TableCell>
            <TableCell>{r.right_country ?? "—"}</TableCell>
            <TableCell numeric>
              <Badge tone="warning" className="tabular-nums">
                {r.score.toFixed(2)}
              </Badge>
            </TableCell>
            <TableCell className="min-w-64 font-mono text-xs">{r.reason ?? "—"}</TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

function SupplierName({ name, id }: { name: string; id: number | null }) {
  return id == null ? <>{name}</> : <TextLink href={`/suppliers/${id}`}>{name}</TextLink>;
}
