"use client";

// Ask: natural-language question -> SQL -> rows.
// The backend has three layers that can refuse: the model itself, a SQL guard
// (SELECT-only, allow-listed tables), and the database (read-only role, timeouts).
// We show both the SQL the model proposed and the SQL that actually executed.

import { LoaderCircle, MessageSquareText, Send, ShieldAlert } from "lucide-react";
import { useState, type KeyboardEvent } from "react";
import { CodeBlock, EmptyState, HelpTip, StatusBadge } from "@/components/data-display";
import { DataAsOf } from "@/components/freshness";
import { PageHeader } from "@/components/page-header";
import { Alert, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Textarea } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { apiPost, useApi } from "@/lib/api";
import { NotAllowed, useCan } from "@/lib/session";
import { num } from "@/lib/format";
import type { AskExamples, AskResult } from "@/lib/types";

/** Plain-language meaning of each refusal layer. */
const REFUSED_BY: Record<string, string> = {
  model: "The model decided the question can't or shouldn't be answered with SQL.",
  guard:
    "The SQL guard blocked the generated query. Only read-only SELECT statements on allow-listed tables may run.",
  database:
    "The database stopped or rejected the query (it runs as a read-only user with time and size limits), so nothing was returned.",
};

export default function AskPage() {
  if (!useCan("ask")) return <NotAllowed what="ask questions" role="analyst" />;
  return <AskForm />;
}

function AskForm() {
  const examples = useApi<AskExamples>("/api/ask/examples");
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<AskResult | null>(null);
  const [history, setHistory] = useState<AskResult[]>([]); // this session only, newest first

  async function ask(q: string) {
    q = q.trim();
    if (!q || busy) return;
    setQuestion(q);
    setBusy(true);
    setError(null);
    try {
      const r = await apiPost<AskResult>("/api/ask", { question: q });
      setResult(r);
      setHistory((h) => [r, ...h].slice(0, 20));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  // Enter submits; Shift+Enter inserts a newline (default textarea behaviour).
  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      ask(question);
    }
  }

  const model = examples.data?.model;
  return (
    <>
      <PageHeader
        title="Ask the data"
        description="Ask a question in plain English. OpsGraph turns it into SQL, checks it is safe, runs it read-only and shows you every step."
        actions={
          model && (
            <span className="inline-flex items-center gap-2 text-sm text-muted-foreground">
              Model
              <Badge tone="outline">{model}</Badge>
            </span>
          )
        }
      />
      {model === "fake" && (
        <Alert tone="warning" className="mb-6">
          <AlertTitle>No LLM is configured</AlertTitle>
          <p>
            Answers come from <b>fake</b> — an offline keyword baseline that maps a few known
            question shapes to SQL templates. Try the example questions.
          </p>
        </Alert>
      )}

      <div className="grid gap-6 lg:grid-cols-3">
        <div className="flex min-w-0 flex-col gap-6 lg:col-span-2">
          <Card>
            <CardHeader>
              <CardTitle>
                <label htmlFor="question">Question</label>
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-4">
              <Textarea
                id="question"
                rows={3}
                placeholder="e.g. Which agencies awarded the most money?"
                aria-describedby="question-hint"
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                onKeyDown={onKeyDown}
              />
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p id="question-hint" className="text-xs text-muted-foreground">
                  Press <kbd className="rounded border bg-muted px-1">Enter</kbd> to ask,{" "}
                  <kbd className="rounded border bg-muted px-1">Shift</kbd>+
                  <kbd className="rounded border bg-muted px-1">Enter</kbd> for a new line.
                </p>
                <Button onClick={() => ask(question)} disabled={busy || !question.trim()}>
                  {busy ? (
                    <LoaderCircle className="animate-spin" aria-hidden="true" />
                  ) : (
                    <Send aria-hidden="true" />
                  )}
                  {busy ? "Asking…" : "Ask"}
                </Button>
              </div>
              {examples.data && examples.data.examples.length > 0 && (
                <div className="space-y-2">
                  <p className="text-sm font-medium">Try an example</p>
                  <div className="flex flex-wrap gap-2">
                    {examples.data.examples.map((ex) => (
                      <Button
                        key={ex}
                        variant="outline"
                        size="sm"
                        className="h-auto min-h-8 max-w-full shrink py-1 text-left whitespace-normal"
                        onClick={() => ask(ex)}
                        disabled={busy}
                        title="Ask this"
                      >
                        {ex}
                      </Button>
                    ))}
                  </div>
                </div>
              )}
              {examples.loading && !examples.data && (
                <div className="flex flex-wrap gap-2" aria-hidden="true">
                  {[48, 64, 56, 40].map((w) => (
                    <Skeleton key={w} className="h-8" style={{ width: `${w * 4}px` }} />
                  ))}
                </div>
              )}
              {examples.error && (
                <p className="text-sm text-muted-foreground">
                  Example questions are unavailable right now ({examples.error}). You can still type
                  your own.
                </p>
              )}
            </CardContent>
          </Card>

          {error && (
            <Alert tone="danger">
              <AlertTitle>The question couldn&apos;t be sent</AlertTitle>
              <p>The OpsGraph API didn&apos;t answer. Check that it is running, then ask again.</p>
              <p className="font-mono text-xs break-all opacity-90">{error}</p>
            </Alert>
          )}
          {busy && <ResultSkeleton />}
          {!busy && result && <ResultView r={result} />}
          {!busy && !result && !error && (
            <Card>
              <EmptyState
                icon={<MessageSquareText className="size-6" aria-hidden="true" />}
                title="Your answer will appear here"
              >
                You&apos;ll see the SQL that was generated, whether the safety guard allowed it, and
                the resulting rows.
              </EmptyState>
            </Card>
          )}
        </div>

        <Card className="self-start">
          <CardHeader>
            <div className="space-y-1">
              <CardTitle>This session</CardTitle>
              <CardDescription>
                Click a question to see its answer again (no re-run).
              </CardDescription>
            </div>
          </CardHeader>
          <CardContent>
            {history.length === 0 ? (
              <p className="text-sm text-muted-foreground">No questions yet.</p>
            ) : (
              <ul className="-mx-2 space-y-1">
                {history.map((h, i) => (
                  <li key={i}>
                    <button
                      type="button"
                      onClick={() => {
                        setQuestion(h.question);
                        setResult(h); // show the stored answer; don't re-run
                      }}
                      className="flex w-full items-start justify-between gap-2 rounded-md px-2 py-2 text-left text-sm hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                    >
                      <span className="min-w-0 text-primary">{h.question}</span>
                      {h.refused ? (
                        <StatusBadge value="refused" tone="danger" />
                      ) : (
                        <span className="shrink-0 text-xs text-muted-foreground tabular-nums">
                          {num(h.row_count)} rows
                        </span>
                      )}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
      </div>
    </>
  );
}

function ResultSkeleton() {
  return (
    <Card aria-busy="true">
      <p role="status" className="sr-only">
        Generating SQL and running the query…
      </p>
      <CardHeader>
        <Skeleton className="h-5 w-24" />
      </CardHeader>
      <CardContent className="space-y-4">
        <Skeleton className="h-4 w-2/3" />
        <Skeleton className="h-24 w-full" />
        <Skeleton className="h-32 w-full" />
      </CardContent>
    </Card>
  );
}

function ResultView({ r }: { r: AskResult }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Answer</CardTitle>
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          <span className="tabular-nums">{num(r.latency_ms)} ms</span>
          <Badge tone="outline">{r.model}</Badge>
          {/* repaired = the first SQL failed and the model was asked to fix it */}
          {r.repaired && (
            <span className="inline-flex items-center gap-1">
              <StatusBadge value="repaired" tone="warning" />
              <HelpTip label="repaired">
                The first SQL failed, so the model was shown the error and asked to fix it.
              </HelpTip>
            </span>
          )}
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        {r.refused && r.refused_by === "llm_error" && (
          <Alert tone="danger">
            <AlertTitle>The model call failed (not a refusal)</AlertTitle>
            <p>
              The language model could not be reached or returned an error, so no SQL was produced.
              Try again in a moment.
            </p>
            <p className="font-mono text-xs break-all">{r.refusal_reason ?? "no detail"}</p>
          </Alert>
        )}
        {r.refused && r.refused_by !== "llm_error" && (
          <Alert tone="warning" icon={<ShieldAlert aria-hidden="true" />}>
            <AlertTitle>Refused by {r.refused_by ?? "unknown"}</AlertTitle>
            {r.refused_by && REFUSED_BY[r.refused_by] && <p>{REFUSED_BY[r.refused_by]}</p>}
            <p>
              <span className="font-medium">Reason:</span> {r.refusal_reason ?? "no reason given"}
            </p>
          </Alert>
        )}
        {r.explanation && <p className="text-sm">{r.explanation}</p>}

        {r.sql && (
          <section className="space-y-2">
            <h3 className="flex items-center gap-2 text-sm font-semibold">
              Generated SQL
              {r.refused && <StatusBadge value="not executed" tone="neutral" />}
            </h3>
            <CodeBlock>{r.sql}</CodeBlock>
          </section>
        )}
        {r.executed_sql && (
          <section className="space-y-2">
            <h3 className="flex items-center gap-1 text-sm font-semibold">
              Executed SQL
              <HelpTip label="executed SQL">
                What actually ran: table names made schema-qualified and a row LIMIT enforced by the
                guard.
              </HelpTip>
            </h3>
            <CodeBlock>{r.executed_sql}</CodeBlock>
          </section>
        )}

        {!r.refused && (
          <section className="space-y-2">
            <h3 className="text-sm font-semibold">
              Results — {num(r.row_count)} row{r.row_count === 1 ? "" : "s"}
              {r.truncated && (
                <span className="font-normal text-muted-foreground">
                  {" "}
                  (truncated: only the first rows are shown)
                </span>
              )}
            </h3>
            {r.rows.length === 0 ? (
              <div className="rounded-md border">
                <EmptyState title="No rows matched" compact>
                  For a &ldquo;which &hellip; have &hellip;&rdquo; question this is the answer: none
                  do, as of the dates below. Check the executed SQL to confirm it asked what you
                  meant.
                </EmptyState>
              </div>
            ) : (
              <div className="overflow-hidden rounded-md border">
                <Table>
                  <TableHeader>
                    <TableRow>
                      {r.columns.map((c, j) => (
                        <TableHead key={`${j}-${c}`} numeric={typeof r.rows[0]?.[j] === "number"}>
                          {c}
                        </TableHead>
                      ))}
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {r.rows.map((row, i) => (
                      <TableRow key={i}>
                        {row.map((v, j) => (
                          <Cell key={j} v={v} />
                        ))}
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            )}
          </section>
        )}
        <DataAsOf items={r.data_as_of ?? []} />
      </CardContent>
    </Card>
  );
}

/** Arbitrary SQL result cell: right-align numbers, stringify objects/arrays. */
function Cell({ v }: { v: unknown }) {
  if (v == null) return <TableCell className="text-muted-foreground">null</TableCell>;
  if (typeof v === "number") return <TableCell numeric>{v.toLocaleString("en-US")}</TableCell>;
  if (typeof v === "object")
    return <TableCell className="font-mono text-xs">{JSON.stringify(v)}</TableCell>;
  return <TableCell>{String(v)}</TableCell>;
}
