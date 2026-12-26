"use client";

// Supplier list: debounced search, risk filter, "only awarded", offset paging.
// All filtering happens server-side; we just build the query string.

import { ChevronLeft, ChevronRight, LoaderCircle, Search, SearchX } from "lucide-react";
import { useEffect, useState } from "react";
import { EmptyState, HelpTip, SourceChip, StatusBadge, TextLink } from "@/components/data-display";
import { PageHeader } from "@/components/page-header";
import { ErrorState, LoadingText, TableSkeleton } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardFooter } from "@/components/ui/card";
import { Input, NativeSelect } from "@/components/ui/input";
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
import type { SupplierList } from "@/lib/types";

const PAGE = 50;

export default function SuppliersPage() {
  const [search, setSearch] = useState(""); // what the user is typing
  const [query, setQuery] = useState(""); // debounced copy that drives the fetch
  const [risk, setRisk] = useState("");
  const [awarded, setAwarded] = useState(false);
  const [offset, setOffset] = useState(0);

  // Debounce: only update `query` 300 ms after the last keystroke.
  // Every filter change (here and in the onChange handlers below) resets to page 1.
  useEffect(() => {
    const t = setTimeout(() => {
      setQuery(search.trim());
      setOffset(0);
    }, 300);
    return () => clearTimeout(t);
  }, [search]);

  const params = new URLSearchParams({ limit: String(PAGE), offset: String(offset) });
  if (query) params.set("search", query);
  if (risk) params.set("risk", risk);
  if (awarded) params.set("awarded", "true");
  const { data, error, loading, reload } = useApi<SupplierList>(`/api/suppliers?${params}`);

  const total = data?.total ?? 0;
  const filtered = !!(query || risk || awarded);

  function clearFilters() {
    setSearch("");
    setQuery("");
    setRisk("");
    setAwarded(false);
    setOffset(0);
  }

  return (
    <>
      <PageHeader
        title="Suppliers"
        description="Every organisation OpsGraph knows about, merged from all sources by entity resolution. Search by name or UEI."
      />

      <Card className="mb-6">
        <CardContent className="flex flex-wrap items-end gap-4">
          <div className="w-full space-y-1 sm:w-80">
            <label htmlFor="supplier-search" className="text-sm font-medium">
              Search
            </label>
            <div className="relative">
              <Search
                className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground"
                aria-hidden="true"
              />
              <Input
                id="supplier-search"
                type="search"
                placeholder="Name or UEI…"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                className="pl-8"
              />
            </div>
          </div>
          <div className="space-y-1">
            <label htmlFor="risk-filter" className="flex items-center gap-1 text-sm font-medium">
              Risk level
              <HelpTip label="risk level">
                High = active sanction or exclusion. Medium/low = weaker or inactive signals. None =
                no signal on record.
              </HelpTip>
            </label>
            <NativeSelect
              id="risk-filter"
              value={risk}
              onChange={(e) => {
                setRisk(e.target.value);
                setOffset(0);
              }}
            >
              <option value="">Any</option>
              <option value="high">High</option>
              <option value="medium">Medium</option>
              <option value="low">Low</option>
              <option value="none">None</option>
            </NativeSelect>
          </div>
          <label className="flex h-10 items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={awarded}
              onChange={(e) => {
                setAwarded(e.target.checked);
                setOffset(0);
              }}
              className="size-4 rounded border-input accent-primary focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:outline-none"
            />
            Only suppliers with awards
          </label>
          <div
            className="ml-auto flex h-10 items-center gap-2 text-sm text-muted-foreground"
            aria-live="polite"
          >
            {loading && <LoaderCircle className="size-4 animate-spin" aria-hidden="true" />}
            {data ? `${num(total)} matching` : loading ? "Loading…" : ""}
          </div>
        </CardContent>
      </Card>

      {error && <ErrorState what="suppliers" error={error} onRetry={reload} retrying={loading} />}

      {!data && loading && (
        <Card>
          <LoadingText what="suppliers" />
          <TableSkeleton rows={10} cols={7} />
        </Card>
      )}

      {data && (
        <Card>
          {data.items.length === 0 ? (
            <EmptyState
              icon={<SearchX className="size-6" aria-hidden="true" />}
              title="No suppliers match these filters"
              action={
                filtered && (
                  <Button variant="outline" onClick={clearFilters}>
                    Clear filters
                  </Button>
                )
              }
            >
              {filtered ? (
                <>
                  Search matches the exact text, so &ldquo;vc displays inc&rdquo; misses &ldquo;VC
                  DISPLAYS, INC.&rdquo;. Try a shorter name or part of the UEI. To check a new
                  vendor against the lists, use <TextLink href="/screen">Screen</TextLink>.
                </>
              ) : (
                "No suppliers have been loaded yet. Run the pipeline to ingest source records."
              )}
            </EmptyState>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Name</TableHead>
                  <TableHead>UEI</TableHead>
                  <TableHead>Country / state</TableHead>
                  <TableHead>Sources</TableHead>
                  <TableHead numeric>Awards</TableHead>
                  <TableHead numeric>Total $</TableHead>
                  <TableHead numeric>Active signals</TableHead>
                  <TableHead>Risk</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {data.items.map((s) => (
                  <TableRow key={s.supplier_id}>
                    <TableCell className="min-w-56">
                      <TextLink href={`/suppliers/${s.supplier_id}`}>{s.name}</TextLink>
                    </TableCell>
                    <TableCell className="font-mono text-xs whitespace-nowrap">
                      {s.uei ?? "—"}
                    </TableCell>
                    <TableCell className="whitespace-nowrap">
                      {[s.country_code, s.state_code].filter(Boolean).join(" / ") || "—"}
                    </TableCell>
                    <TableCell>
                      <div className="flex flex-wrap gap-1">
                        {splitSources(s.sources).map((src) => (
                          <SourceChip key={src}>{src}</SourceChip>
                        ))}
                      </div>
                    </TableCell>
                    <TableCell numeric>{num(s.n_awards)}</TableCell>
                    <TableCell numeric title={usdExact(s.total_award_amount)}>
                      {usd(s.total_award_amount)}
                    </TableCell>
                    <TableCell numeric>{num(s.n_active_risk_signals)}</TableCell>
                    <TableCell>
                      <StatusBadge value={s.risk_level} />
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
          <CardFooter className="justify-between">
            <span className="text-sm text-muted-foreground tabular-nums">
              {total === 0 ? "0" : `${num(offset + 1)}–${num(Math.min(offset + PAGE, total))}`} of{" "}
              {num(total)}
            </span>
            <div className="flex gap-2">
              <Button
                variant="outline"
                size="sm"
                disabled={offset === 0}
                onClick={() => setOffset(Math.max(0, offset - PAGE))}
              >
                <ChevronLeft aria-hidden="true" />
                Previous
              </Button>
              <Button
                variant="outline"
                size="sm"
                disabled={offset + PAGE >= total}
                onClick={() => setOffset(offset + PAGE)}
              >
                Next
                <ChevronRight aria-hidden="true" />
              </Button>
            </div>
          </CardFooter>
        </Card>
      )}
    </>
  );
}
