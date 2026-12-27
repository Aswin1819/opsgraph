"use client";

// Screen: check a prospective supplier against the exclusion and sanctions lists before onboarding.
// Unlike the Suppliers search (plain text), this normalises the name the way entity resolution does
// ("V.C. Displays Incorporated" finds "VC Displays, Inc."), scores every candidate and shows why.

import { LoaderCircle, ScanSearch, ShieldAlert, ShieldCheck } from "lucide-react";
import { useState, type FormEvent } from "react";
import { EmptyState, HelpTip, SourceChip, StatusBadge, TextLink } from "@/components/data-display";
import { DataAsOf } from "@/components/freshness";
import { PageHeader } from "@/components/page-header";
import { Alert, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { apiPost } from "@/lib/api";
import { num } from "@/lib/format";
import { NotAllowed, useCan } from "@/lib/session";
import type { ScreenResult } from "@/lib/types";

export default function ScreenPage() {
  if (!useCan("screen")) return <NotAllowed what="screen vendors" role="analyst" />;
  return <ScreenForm />;
}

function ScreenForm() {
  const [name, setName] = useState("");
  const [uei, setUei] = useState("");
  const [cage, setCage] = useState("");
  const [country, setCountry] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ScreenResult | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (name.trim().length < 2 || busy) return;
    setBusy(true);
    setError(null);
    try {
      setResult(
        await apiPost<ScreenResult>("/api/screen", {
          name: name.trim(),
          uei: uei.trim() || null,
          cage: cage.trim() || null,
          country: country.trim() || null,
        }),
      );
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <PageHeader
        title="Screen a supplier"
        description="Before onboarding a vendor, check it against the SAM.gov exclusions and OFAC sanctions lists. Type the name as the vendor wrote it; spelling, punctuation and legal suffixes don't need to match."
      />
      <Card className="mb-6">
        <CardContent>
          <form
            onSubmit={submit}
            className="grid gap-4 sm:grid-cols-2 lg:grid-cols-[2fr_1fr_0.7fr_1fr_auto] lg:items-end"
          >
            <label className="space-y-1 text-sm font-medium">
              <span>Company name</span>
              <Input
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="e.g. V.C. Displays Incorporated"
                required
                minLength={2}
                maxLength={300}
              />
            </label>
            <label className="space-y-1 text-sm font-medium">
              <span className="inline-flex items-center gap-1">
                UEI (optional)
                <HelpTip label="UEI">
                  The 12-character SAM.gov Unique Entity ID. With a UEI, a list record with the same
                  UEI is a certain match and one with a different UEI is ruled out.
                </HelpTip>
              </span>
              <Input value={uei} onChange={(e) => setUei(e.target.value)} maxLength={20} />
            </label>
            <label className="space-y-1 text-sm font-medium">
              <span className="inline-flex items-center gap-1">
                CAGE (optional)
                <HelpTip label="CAGE code">
                  The 5-character code the US government gives each contractor site. Some SAM
                  exclusion records list one; the same CAGE code is a certain match.
                </HelpTip>
              </span>
              <Input value={cage} onChange={(e) => setCage(e.target.value)} maxLength={10} />
            </label>
            <label className="space-y-1 text-sm font-medium">
              <span>Country (optional)</span>
              <Input
                value={country}
                onChange={(e) => setCountry(e.target.value)}
                placeholder="US, USA, Germany…"
                maxLength={60}
              />
            </label>
            <Button type="submit" disabled={busy || name.trim().length < 2}>
              {busy ? (
                <LoaderCircle className="animate-spin" aria-hidden="true" />
              ) : (
                <ScanSearch aria-hidden="true" />
              )}
              Screen
            </Button>
          </form>
        </CardContent>
      </Card>

      {error && (
        <Alert tone="danger" className="mb-6">
          <AlertTitle>Screening failed</AlertTitle>
          <p>{error}</p>
        </Alert>
      )}
      {result && <ScreenResultView r={result} />}
    </>
  );
}

const VERDICT = {
  match: {
    tone: "danger" as const,
    title: "Match on an active list entry",
    body: "Do not onboard without compliance review: the name, UEI or CAGE code matches an active exclusion or sanction.",
  },
  "possible match": {
    tone: "warning" as const,
    title: "Possible match: needs a human check",
    body: "A list entry looks similar but not similar enough to be sure. Compare the address, country and identifiers before deciding.",
  },
  incomplete: {
    tone: "warning" as const,
    title: "Not conclusive: too many similar names",
    body: "This name shares common words with more list records than one check compares, so some were not compared. Add the country, UEI or CAGE code and screen again.",
  },
  clear: {
    tone: "success" as const,
    title: "No active listing found",
    body: "No active exclusion or sanction matches this name as of the list dates below. Screening is a point-in-time check: OpsGraph re-checks suppliers on every weekly refresh.",
  },
  invalid: { tone: "warning" as const, title: "Nothing to screen", body: "" },
};

function ScreenResultView({ r }: { r: ScreenResult }) {
  const v = VERDICT[r.verdict];
  return (
    <div className="space-y-6">
      <Alert
        tone={v.tone}
        icon={
          r.verdict === "clear" ? (
            <ShieldCheck aria-hidden="true" />
          ) : (
            <ShieldAlert aria-hidden="true" />
          )
        }
      >
        <AlertTitle>{v.title}</AlertTitle>
        {v.body && <p>{v.body}</p>}
        {r.warnings.map((w) => (
          <p key={w} className="font-medium">
            {w}
          </p>
        ))}
      </Alert>
      {r.registration && (
        <p className="text-sm text-muted-foreground">
          <span className="font-medium text-foreground">SAM.gov registration: </span>
          {r.registration.message}
        </p>
      )}
      <DataAsOf items={r.lists_as_of ?? []} />
      <Card>
        <CardHeader>
          <div className="space-y-1">
            <CardTitle>List entries that look like this name</CardTitle>
            <CardDescription>
              Compared {num(r.records_compared ?? 0)} list records sharing a word with &ldquo;
              {r.query?.name_normalised}&rdquo;
              {r.query?.country ? ` in ${r.query.country} (or with no country)` : ""}
              {r.query?.cage ? `, plus any listing CAGE ${r.query.cage}` : ""}. Scores of 90+ are
              matches; 80–90 need review.
            </CardDescription>
          </div>
        </CardHeader>
        <CardContent className="px-0 sm:px-0">
          {r.hits.length === 0 ? (
            <EmptyState title="No list entry scored 80 or more" compact />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Listed name</TableHead>
                  <TableHead>List</TableHead>
                  <TableHead numeric>Score</TableHead>
                  <TableHead>Decision</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>Why it matched</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {r.hits.map((h) => (
                  <TableRow key={h.source_entity_id}>
                    <TableCell className="min-w-48 font-medium">
                      {h.supplier_id ? (
                        <TextLink href={`/suppliers/${h.supplier_id}`}>{h.listed_name}</TextLink>
                      ) : (
                        h.listed_name
                      )}
                      <div className="font-mono text-xs text-muted-foreground">
                        {h.source_key}
                        {h.country_code ? ` · ${h.country_code}` : ""}
                      </div>
                    </TableCell>
                    <TableCell>
                      <SourceChip>{h.source}</SourceChip>
                    </TableCell>
                    <TableCell numeric>{h.score.toFixed(1)}</TableCell>
                    <TableCell>
                      <StatusBadge
                        value={h.decision}
                        tone={h.decision === "match" ? "danger" : "warning"}
                      />
                    </TableCell>
                    <TableCell>
                      {h.active ? (
                        <StatusBadge value="active" tone="danger" />
                      ) : (
                        <StatusBadge value="inactive" tone="neutral" />
                      )}
                    </TableCell>
                    <TableCell className="min-w-64 font-mono text-xs">{h.reason}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
