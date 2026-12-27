"use client";

// Supplier detail — the "one entity from many sources" view.
// A supplier is a cluster of source records (USAspending recipient, SAM
// exclusion, OFAC SDN entry, ...) that entity resolution decided are the same
// real-world organisation. This page shows the cluster, why it was formed,
// and what that means (risk signals, awards).

import { ChevronRight, History, SearchX, ShieldAlert } from "lucide-react";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { type ReactNode, useEffect } from "react";
import {
  EmptyState,
  HelpTip,
  SourceChip,
  StatusBadge,
  TextLink,
  toneFor,
} from "@/components/data-display";
import { DataAsOf } from "@/components/freshness";
import { PageHeader } from "@/components/page-header";
import { CardSkeleton, ErrorState, LoadingText } from "@/components/states";
import { Alert, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useApi } from "@/lib/api";
import { num, splitSources, usd, usdExact } from "@/lib/format";
import type { SupplierDetail, SupplierMoved } from "@/lib/types";

function Breadcrumb({ current }: { current?: string }) {
  return (
    <nav aria-label="Breadcrumb" className="text-sm text-muted-foreground">
      <ol className="flex flex-wrap items-center gap-1">
        <li>
          <TextLink href="/suppliers">Suppliers</TextLink>
        </li>
        <li aria-hidden="true">
          <ChevronRight className="size-4" />
        </li>
        <li aria-current="page" className="max-w-[60vw] truncate">
          {current ?? "Supplier"}
        </li>
      </ol>
    </nav>
  );
}

export default function SupplierPage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const { data, error, loading, reload } = useApi<SupplierDetail | { moved: SupplierMoved }>(
    `/api/suppliers/${encodeURIComponent(id)}`,
  );
  const moved = data && "moved" in data ? data.moved : null;

  // An old link: the ID was retired when entity resolution merged or split suppliers.
  // Open the supplier that holds its records now, and say so there.
  useEffect(() => {
    if (moved?.to) router.replace(`/suppliers/${moved.to}?from=${moved.from}&why=${moved.status}`);
  }, [moved, router]);

  if (moved && !moved.to) {
    return (
      <>
        <Breadcrumb />
        <Card className="mt-6">
          <EmptyState
            icon={<History className="size-6" aria-hidden="true" />}
            title={`Supplier #${moved.from} no longer exists`}
            action={
              <Button asChild>
                <Link href="/suppliers">Search suppliers</Link>
              </Button>
            }
          >
            {moved.from_name ? `It was ${moved.from_name}. ` : ""}
            Its source records were removed from every source, so there is no supplier to open.
          </EmptyState>
        </Card>
      </>
    );
  }

  if (error?.startsWith("404")) {
    return (
      <>
        <Breadcrumb />
        <Card className="mt-6">
          <EmptyState
            icon={<SearchX className="size-6" aria-hidden="true" />}
            title="Supplier not found"
            action={
              <Button asChild>
                <Link href="/suppliers">Search suppliers</Link>
              </Button>
            }
          >
            There is no supplier with id {id}. It may have been merged into another supplier when
            entity resolution last ran.
          </EmptyState>
        </Card>
      </>
    );
  }

  return (
    <>
      {error && (
        <ErrorState what="this supplier" error={error} onRetry={reload} retrying={loading} />
      )}
      {!data && loading && (
        <div className="space-y-6">
          <LoadingText what="supplier" />
          <Skeleton className="h-4 w-40" />
          <Skeleton className="h-8 w-80 max-w-full" />
          <Skeleton className="h-24 w-full" />
          <CardSkeleton rows={3} cols={6} />
          <CardSkeleton rows={3} cols={6} />
        </div>
      )}
      {moved && <LoadingText what="the supplier this link moved to" />}
      {data && !("moved" in data) && <Detail d={data} />}
    </>
  );
}

/** Shown after following an old link here: which ID it was and what happened to it. */
function MovedHere({ current }: { current: number }) {
  const params = useSearchParams();
  const from = params.get("from");
  if (!from || from === String(current)) return null;
  const why =
    params.get("why") === "split"
      ? "was split by entity resolution; most of its records are now in this supplier"
      : "was merged into this supplier by entity resolution";
  return (
    <Alert tone="info" icon={<History aria-hidden="true" />}>
      <AlertTitle>You opened an old link</AlertTitle>
      <p>
        Supplier #{from} {why}. Saved links to #{from} keep working and open this page.
      </p>
    </Alert>
  );
}

/** Merges and splits that involved this supplier ID, newest first. */
function IdHistory({ d }: { d: SupplierDetail }) {
  if (!d.history?.length) return null;
  return (
    <SectionCard
      title="ID history"
      description="What entity resolution changed about this supplier between runs. Old IDs keep working as links."
      count={d.history.length}
    >
      <ul className="divide-y px-6 text-sm">
        {d.history.map((h) => (
          <li key={`${h.at}-${h.event}-${h.other_id}`} className="py-2">
            {h.text}{" "}
            <span className="text-muted-foreground">({new Date(h.at).toLocaleDateString()})</span>
          </li>
        ))}
      </ul>
    </SectionCard>
  );
}

/** The auditor's question first: why is this supplier flagged? One sentence per active signal. */
function WhyFlagged({ d }: { d: SupplierDetail }) {
  const active = d.signals.filter((g) => g.is_active);
  if (active.length === 0) return null;
  return (
    <Alert tone="danger" icon={<ShieldAlert aria-hidden="true" />}>
      <AlertTitle>Why this supplier is flagged</AlertTitle>
      <ul className="list-disc space-y-1 pl-4">
        {active.map((g) => (
          <li key={g.risk_signal_id}>
            {g.why}
            {g.is_new && (
              <span className="ml-2">
                <StatusBadge value="new" tone="danger" />
              </span>
            )}
          </li>
        ))}
      </ul>
    </Alert>
  );
}

function Fact({ label, children }: { label: ReactNode; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs font-medium text-muted-foreground">{label}</dt>
      <dd className="mt-1 text-sm font-medium tabular-nums">{children}</dd>
    </div>
  );
}

function SectionCard({
  title,
  description,
  count,
  children,
}: {
  title: string;
  description: ReactNode;
  count?: ReactNode;
  children: ReactNode;
}) {
  return (
    <Card>
      <CardHeader>
        <div className="space-y-1">
          <CardTitle>{title}</CardTitle>
          <CardDescription>{description}</CardDescription>
        </div>
        {count != null && <StatusBadge value={String(count)} tone="neutral" />}
      </CardHeader>
      <CardContent className="px-0 sm:px-0">{children}</CardContent>
    </Card>
  );
}

function Detail({ d }: { d: SupplierDetail }) {
  const s = d.supplier;
  const n = d.records.length;
  return (
    <>
      <PageHeader
        eyebrow={<Breadcrumb current={s.name} />}
        title={s.name}
        description={`One supplier assembled from ${n} source record${n === 1 ? "" : "s"} by entity resolution.`}
        actions={<StatusBadge value={`${s.risk_level} risk`} tone={toneFor(s.risk_level)} />}
      />

      <Card className="mb-6">
        <CardContent>
          <dl className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-6">
            <Fact label="UEI">
              <span className="font-mono text-xs">{s.uei ?? "—"}</span>
            </Fact>
            <Fact label="Location">
              {[s.country_code, s.state_code].filter(Boolean).join(" / ") || "No location"}
            </Fact>
            <Fact label="Awards">{num(s.n_awards)}</Fact>
            <Fact label="Total awarded">
              <span title={usdExact(s.total_award_amount)}>{usd(s.total_award_amount)}</span>
            </Fact>
            <Fact label="Active signals">
              <span className={s.n_active_risk_signals > 0 ? "text-danger" : undefined}>
                {num(s.n_active_risk_signals)}
              </span>
            </Fact>
            <Fact label="Sources">
              <span className="flex flex-wrap gap-1">
                {splitSources(s.sources).map((src) => (
                  <SourceChip key={src}>{src}</SourceChip>
                ))}
              </span>
            </Fact>
          </dl>
        </CardContent>
      </Card>

      <div className="space-y-6">
        <MovedHere current={s.supplier_id} />
        <WhyFlagged d={d} />
        <DataAsOf items={d.freshness} />
        <IdHistory d={d} />
        <SectionCard
          title="Source records"
          description={`${n} record${n === 1 ? "" : "s"} merged into this supplier.`}
          count={n}
        >
          {n === 0 ? (
            <EmptyState title="No source records" compact />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Source</TableHead>
                  <TableHead>Key</TableHead>
                  <TableHead>Kind</TableHead>
                  <TableHead>Name as listed</TableHead>
                  <TableHead>UEI</TableHead>
                  <TableHead>Location</TableHead>
                  <TableHead>
                    <span className="inline-flex items-center gap-1">
                      Match method
                      <HelpTip label="match method">
                        seed = the record that started the cluster · uei = exact identifier match ·
                        fuzzy = name similarity above the threshold
                      </HelpTip>
                    </span>
                  </TableHead>
                  <TableHead numeric>Score</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {d.records.map((r) => (
                  <TableRow key={r.source_entity_id}>
                    <TableCell>
                      <SourceChip>{r.source}</SourceChip>
                    </TableCell>
                    <TableCell className="font-mono text-xs">{r.source_key}</TableCell>
                    <TableCell className="text-muted-foreground">{r.entity_kind}</TableCell>
                    <TableCell className="min-w-56">
                      {r.name}
                      {r.aliases && r.aliases.length > 0 && (
                        <details className="mt-1">
                          <summary className="cursor-pointer rounded-sm text-xs text-primary hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none">
                            {r.aliases.length} alias{r.aliases.length === 1 ? "" : "es"}
                          </summary>
                          <p className="mt-1 text-xs text-muted-foreground">
                            {r.aliases.join(" · ")}
                          </p>
                        </details>
                      )}
                    </TableCell>
                    <TableCell className="font-mono text-xs">{r.uei ?? "—"}</TableCell>
                    <TableCell>
                      {[r.city, r.state_code, r.country_code].filter(Boolean).join(", ") || "—"}
                    </TableCell>
                    <TableCell>{r.match_method ?? "—"}</TableCell>
                    <TableCell numeric>
                      {r.match_score == null ? "—" : r.match_score.toFixed(1)}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </SectionCard>

        <SectionCard
          title="Risk signals"
          description="Sanctions and exclusions attached to this supplier's records."
          count={d.signals.length}
        >
          {d.signals.length === 0 ? (
            <EmptyState title="No risk signals for this supplier" compact />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Type</TableHead>
                  <TableHead>Source</TableHead>
                  <TableHead>Severity</TableHead>
                  <TableHead>Active</TableHead>
                  <TableHead>Program</TableHead>
                  <TableHead>Listed name</TableHead>
                  <TableHead>Detail</TableHead>
                  <TableHead>Listed on</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {d.signals.map((g) => (
                  <TableRow key={g.risk_signal_id}>
                    <TableCell>{g.signal_type}</TableCell>
                    <TableCell>
                      <SourceChip>{g.source}</SourceChip>
                    </TableCell>
                    <TableCell>
                      <StatusBadge value={g.severity} />
                    </TableCell>
                    <TableCell>
                      {g.is_active ? (
                        <StatusBadge value="active" tone="danger" />
                      ) : (
                        <StatusBadge value="inactive" tone="neutral" />
                      )}
                    </TableCell>
                    <TableCell className="font-mono text-xs">{g.program ?? "—"}</TableCell>
                    <TableCell>{g.listed_name ?? "—"}</TableCell>
                    <TableCell className="min-w-56">{g.detail ?? "—"}</TableCell>
                    <TableCell className="whitespace-nowrap">{g.listed_on ?? "—"}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </SectionCard>

        <SectionCard
          title="Awards"
          description="Federal contract awards linked to this supplier."
          count={d.awards.length === 100 ? "top 100 by amount" : d.awards.length}
        >
          {d.awards.length === 0 ? (
            <EmptyState title="No federal contract awards linked to this supplier" compact />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>PIID</TableHead>
                  <TableHead>Agency</TableHead>
                  <TableHead>Type</TableHead>
                  <TableHead>Description</TableHead>
                  <TableHead numeric>Amount</TableHead>
                  <TableHead>Start</TableHead>
                  <TableHead>End</TableHead>
                  <TableHead>Recipient as reported</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {d.awards.map((a) => (
                  <TableRow key={a.award_id}>
                    <TableCell className="font-mono text-xs whitespace-nowrap">
                      {a.piid ?? a.award_id}
                    </TableCell>
                    <TableCell className="min-w-48">
                      {a.agency ?? "—"}
                      {a.sub_agency && (
                        <div className="text-xs text-muted-foreground">{a.sub_agency}</div>
                      )}
                    </TableCell>
                    <TableCell>{a.award_type ?? "—"}</TableCell>
                    <TableCell className="min-w-64">{a.description ?? "—"}</TableCell>
                    <TableCell numeric title={usdExact(a.amount)}>
                      {usd(a.amount)}
                    </TableCell>
                    <TableCell className="whitespace-nowrap">{a.start_date ?? "—"}</TableCell>
                    <TableCell className="whitespace-nowrap">{a.end_date ?? "—"}</TableCell>
                    <TableCell className="min-w-48">
                      {a.recipient_name_as_reported ?? "—"}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </SectionCard>

        <SectionCard
          title="Why these records were linked"
          description="Entity-resolution decisions that touch this cluster, with the score and the reason."
          count={d.er_decisions.length}
        >
          {d.er_decisions.length === 0 ? (
            <EmptyState title="No pairwise decisions recorded" compact>
              This is a single-record supplier, or its records were linked by exact UEI only.
            </EmptyState>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Left record</TableHead>
                  <TableHead>Right record</TableHead>
                  <TableHead numeric>Score</TableHead>
                  <TableHead>Method</TableHead>
                  <TableHead>Matched</TableHead>
                  <TableHead>Reason</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {d.er_decisions.map((e) => (
                  <TableRow key={`${e.left_id}-${e.right_id}`}>
                    <TableCell className="min-w-48">
                      {e.left_name} <SourceChip>{e.left_source}</SourceChip>
                    </TableCell>
                    <TableCell className="min-w-48">
                      {e.right_name} <SourceChip>{e.right_source}</SourceChip>
                    </TableCell>
                    <TableCell numeric>{e.score.toFixed(1)}</TableCell>
                    <TableCell>{e.method}</TableCell>
                    <TableCell>
                      {e.is_match ? (
                        <StatusBadge value="yes" tone="success" />
                      ) : (
                        <StatusBadge value="no" tone="neutral" />
                      )}
                    </TableCell>
                    <TableCell className="min-w-64 font-mono text-xs">{e.reason ?? "—"}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </SectionCard>
      </div>
    </>
  );
}
