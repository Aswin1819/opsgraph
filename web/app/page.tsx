"use client";

// Dashboard: headline KPIs, the "awarded suppliers that also appear on a
// sanctions/exclusion list" table, and three small breakdown charts.

import { ShieldCheck, Workflow } from "lucide-react";
import Link from "next/link";
import {
  Bars,
  EmptyState,
  Hint,
  Kpi,
  SourceChip,
  StatusBadge,
  TextLink,
  type BarTone,
} from "@/components/data-display";
import { DataAsOf } from "@/components/freshness";
import { PageHeader } from "@/components/page-header";
import {
  BarsSkeleton,
  CardSkeleton,
  ErrorState,
  KpiSkeletons,
  LoadingText,
} from "@/components/states";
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
import { useApi } from "@/lib/api";
import { num, usd, usdExact } from "@/lib/format";
import type { Overview } from "@/lib/types";

export default function Dashboard() {
  const { data, error, loading, reload } = useApi<Overview>("/api/overview");

  return (
    <>
      <PageHeader
        title="Dashboard"
        description="Federal contract awardees that also appear on a sanctions or exclusion list, and how much data OpsGraph has loaded."
      />
      {error && (
        <ErrorState what="the dashboard" error={error} onRetry={reload} retrying={loading} />
      )}
      {!data && loading && <DashboardSkeleton />}
      {data && <DashboardBody d={data} />}
    </>
  );
}

function DashboardSkeleton() {
  return (
    <>
      <LoadingText what="dashboard" />
      <KpiSkeletons count={6} />
      <div className="grid gap-6 lg:grid-cols-3">
        <div className="lg:col-span-2">
          <CardSkeleton rows={4} cols={6} />
        </div>
        <BarsSkeleton />
      </div>
    </>
  );
}

function DashboardBody({ d }: { d: Overview }) {
  const k = d.kpis;

  if (k.suppliers === 0 && k.source_records === 0) {
    return (
      <Card>
        <EmptyState
          icon={<Workflow className="size-6" aria-hidden="true" />}
          title="No data yet — run the pipeline"
          action={
            <Button asChild>
              <Link href="/pipelines">Go to Pipelines</Link>
            </Button>
          }
        >
          OpsGraph hasn&apos;t ingested any source records. Run the pipeline to fetch awards,
          exclusions and sanctions, then come back here.
        </EmptyState>
      </Card>
    );
  }

  return (
    <>
      <DataAsOf items={d.freshness} className="mb-4" />
      <div className="mb-6 grid grid-cols-2 gap-4 sm:grid-cols-3 xl:grid-cols-6">
        <Kpi
          label="Suppliers"
          value={num(k.suppliers)}
          sub={`${num(k.source_records)} source records`}
          href="/suppliers"
        />
        <Kpi
          label="Multi-source suppliers"
          value={num(k.multi_source_suppliers)}
          sub="linked across 2+ sources"
          help="Suppliers whose records from different sources (e.g. a SAM exclusion and an OFAC entry) were matched as the same organisation."
        />
        <Kpi
          label="Awards"
          value={num(k.awards)}
          sub={
            <span title={usdExact(k.award_total)}>
              {usd(k.award_total)} to {num(k.suppliers_with_awards)} suppliers
            </span>
          }
        />
        <Kpi
          label="Flagged awardees"
          value={num(k.flagged_awardees)}
          sub="awarded + active risk signal"
          tone={k.flagged_awardees > 0 ? "danger" : undefined}
          help="Suppliers that received a federal contract award and also have an active sanction or exclusion."
        />
        <Kpi
          label="Active risk signals"
          value={num(k.active_signals)}
          sub="sanctions + exclusions"
        />
        <Kpi
          label="Open DQ alerts"
          value={num(k.open_dq_alerts)}
          sub="View pipelines →"
          href="/pipelines"
          tone={k.open_dq_alerts > 0 ? "warning" : undefined}
        />
      </div>

      <div className="grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2 lg:self-start">
          <CardHeader>
            <div className="space-y-1">
              <CardTitle>Awarded suppliers with active risk signals</CardTitle>
              <CardDescription>
                Suppliers that won contracts but are currently sanctioned or excluded.
              </CardDescription>
            </div>
            <StatusBadge
              value={`${d.flagged.length} flagged`}
              tone={d.flagged.length ? "danger" : "success"}
            />
          </CardHeader>
          <CardContent className="px-0 sm:px-0">
            <FlaggedTable rows={d.flagged} />
          </CardContent>
        </Card>

        <div className="flex min-w-0 flex-col gap-6">
          <Card>
            <CardHeader>
              <CardTitle>Top agencies by award $</CardTitle>
            </CardHeader>
            <CardContent>
              <Bars
                label="Top agencies by total award amount"
                rows={d.top_agencies.map((a) => ({
                  key: a.name,
                  label: <span title={a.name}>{a.name}</span>,
                  value: a.total_award_amount,
                }))}
                format={usd}
                title={(r) => usdExact(r.value)}
              />
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardTitle>Active signals by type and source</CardTitle>
            </CardHeader>
            <CardContent>
              <Bars
                label="Active risk signals by type, source and severity"
                rows={d.signals_by_type.map((s) => ({
                  key: `${s.signal_type}-${s.source}-${s.severity}`,
                  label: (
                    <span className="inline-flex items-center gap-2">
                      <span className="truncate">
                        {s.signal_type} · {s.source}
                      </span>
                      <StatusBadge value={s.severity} />
                    </span>
                  ),
                  value: s.n,
                  tone: (s.severity === "high"
                    ? "danger"
                    : s.severity === "medium"
                      ? "warning"
                      : "neutral") as BarTone,
                }))}
              />
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardTitle>Records by source</CardTitle>
            </CardHeader>
            <CardContent>
              <Bars
                label="Source records by source"
                rows={d.records_by_source.map((r) => ({
                  key: r.source,
                  label: <span className="font-mono text-xs">{r.source}</span>,
                  value: r.records,
                }))}
              />
            </CardContent>
          </Card>
        </div>
      </div>
    </>
  );
}

function FlaggedTable({ rows }: { rows: Overview["flagged"] }) {
  if (rows.length === 0)
    return (
      <EmptyState
        icon={<ShieldCheck className="size-6" aria-hidden="true" />}
        title="No flagged awardees"
      >
        No awarded supplier currently matches an exclusion or sanctions record. New matches appear
        here after the pipeline runs.
      </EmptyState>
    );
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Supplier</TableHead>
          <TableHead>UEI</TableHead>
          <TableHead>State</TableHead>
          <TableHead numeric>Awards</TableHead>
          <TableHead numeric>Total $</TableHead>
          <TableHead>Risk</TableHead>
          <TableHead>Signals</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {rows.map((r) => (
          <TableRow key={r.supplier_id}>
            <TableCell className="min-w-48 font-medium">
              <TextLink href={`/suppliers/${r.supplier_id}`}>{r.name}</TextLink>
              {r.newly_flagged && (
                <Hint tip="Listed since the last weekly refresh: first seen by OpsGraph in the last 7 days.">
                  <span className="ml-2">
                    <StatusBadge value="new" tone="danger" />
                  </span>
                </Hint>
              )}
            </TableCell>
            <TableCell className="font-mono text-xs">{r.uei ?? "—"}</TableCell>
            <TableCell>{r.state_code ?? r.country_code ?? "—"}</TableCell>
            <TableCell numeric>{num(r.n_awards)}</TableCell>
            <TableCell numeric title={usdExact(r.total_award_amount)}>
              {usd(r.total_award_amount)}
            </TableCell>
            <TableCell>
              <StatusBadge value={r.risk_level} />
            </TableCell>
            <TableCell>
              <div className="flex flex-wrap gap-1">
                {(r.signals ?? []).map((s, i) => (
                  <Hint
                    key={i}
                    tip={[s.detail, s.listed_name && `listed as ${s.listed_name}`]
                      .filter(Boolean)
                      .join(" — ")}
                  >
                    <SourceChip>
                      {s.source}
                      {s.program ? `: ${s.program}` : ""}
                    </SourceChip>
                  </Hint>
                ))}
              </div>
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
