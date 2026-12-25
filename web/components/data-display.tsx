"use client";

// Presentational building blocks shared by the pages: status badges, KPI tiles,
// bar charts, empty states, help tooltips, monospace values and JSON details.

import { Info, Inbox } from "lucide-react";
import Link from "next/link";
import { type ReactElement, type ReactNode, useState } from "react";
import { Badge, type BadgeTone } from "@/components/ui/badge";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

// ---------------------------------------------------------------- badges

/** Maps a risk level / severity / status word to a semantic badge tone. */
const TONE: Record<string, BadgeTone> = {
  // risk + severity
  high: "danger",
  medium: "warning",
  low: "neutral",
  none: "neutral",
  // run / check status
  success: "success",
  pass: "success",
  available: "success",
  failed: "danger",
  fail: "danger",
  error: "danger",
  warn: "warning",
  running: "info",
  skipped: "neutral",
  unavailable: "neutral",
};

export function toneFor(value: string | null | undefined): BadgeTone {
  return TONE[(value ?? "").toLowerCase()] ?? "neutral";
}

/** Status / risk word as a coloured badge. The word itself is always shown, so colour is never the only cue. */
export function StatusBadge({
  value,
  tone,
}: {
  value: string | null | undefined;
  tone?: BadgeTone;
}) {
  return <Badge tone={tone ?? toneFor(value)}>{value ?? "—"}</Badge>;
}

/** Outlined monospace chip for a source name such as `ofac_sdn`. */
export function SourceChip({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <Badge tone="outline" className={className}>
      {children}
    </Badge>
  );
}

// ---------------------------------------------------------------- help

/**
 * Tooltip that also opens on tap: Radix tooltips open only on hover and focus, which touch screens never send.
 * A tap toggles it and a tap outside closes it.
 */
function TapTooltip({
  trigger,
  children,
  contentClassName,
}: {
  trigger: ReactElement;
  children: ReactNode;
  contentClassName?: string;
}) {
  const [open, setOpen] = useState(false);
  return (
    <Tooltip open={open} onOpenChange={setOpen}>
      <TooltipTrigger
        asChild
        onClick={(e) => {
          e.preventDefault(); // stops Radix closing the tooltip on click
          setOpen((o) => !o);
        }}
      >
        {trigger}
      </TooltipTrigger>
      <TooltipContent className={contentClassName}>{children}</TooltipContent>
    </Tooltip>
  );
}

/** Small (i) button that explains a term (hover, keyboard focus or tap). 24px target for WCAG 2.2. */
export function HelpTip({ label, children }: { label: string; children: ReactNode }) {
  return (
    <TapTooltip
      contentClassName="font-normal tracking-normal normal-case"
      trigger={
        <button
          type="button"
          aria-label={`What is ${label}?`}
          className="inline-flex size-6 shrink-0 items-center justify-center rounded-full align-middle text-muted-foreground normal-case hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background focus-visible:outline-none"
        >
          <Info className="size-4" aria-hidden="true" />
        </button>
      }
    >
      {children}
    </TapTooltip>
  );
}

/** Text with a dotted underline that reveals more detail on hover, focus or tap. */
export function Hint({ children, tip }: { children: ReactNode; tip: ReactNode }) {
  if (!tip) return <>{children}</>;
  return (
    <TapTooltip
      trigger={
        <span
          tabIndex={0}
          className="cursor-help rounded-sm underline decoration-muted-foreground decoration-dotted underline-offset-4 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
        >
          {children}
        </span>
      }
    >
      {tip}
    </TapTooltip>
  );
}

// ---------------------------------------------------------------- KPI tile

export function Kpi({
  label,
  value,
  sub,
  href,
  help,
  tone,
}: {
  label: string;
  value: ReactNode;
  sub?: ReactNode;
  href?: string;
  help?: ReactNode;
  tone?: "danger" | "warning";
}) {
  const body = (
    <>
      <div className="flex items-center gap-1 text-sm font-medium text-muted-foreground">
        {label}
        {help && <HelpTip label={label.toLowerCase()}>{help}</HelpTip>}
      </div>
      <div
        className={cn(
          "mt-2 text-2xl font-semibold tracking-tight tabular-nums",
          tone === "danger" && "text-danger",
          tone === "warning" && "text-warning",
        )}
      >
        {value}
      </div>
      {sub && <div className="mt-1 text-xs text-muted-foreground">{sub}</div>}
    </>
  );
  const base = "block min-w-0 rounded-lg border bg-card p-4 shadow-sm";
  return href ? (
    <Link
      href={href}
      className={cn(
        base,
        "transition-colors hover:border-primary/50 hover:bg-muted/40 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background focus-visible:outline-none",
      )}
    >
      {body}
    </Link>
  ) : (
    <div className={base}>{body}</div>
  );
}

// ---------------------------------------------------------------- bar chart

export type BarTone = "primary" | "danger" | "warning" | "neutral";
const BAR_FILL: Record<BarTone, string> = {
  primary: "bg-primary",
  danger: "bg-danger",
  warning: "bg-warning",
  neutral: "bg-muted-foreground",
};

/**
 * Horizontal bars as plain divs (no chart library). Each bar's width is value / max.
 * The label and formatted value are real text, so the chart reads fine without colour or sight.
 */
export function Bars({
  rows,
  format = (n) => n.toLocaleString("en-US"),
  title,
  label,
}: {
  rows: { label: ReactNode; value: number; key?: string; tone?: BarTone }[];
  format?: (n: number) => string;
  title?: (row: { value: number }) => string;
  label: string;
}) {
  if (rows.length === 0) return <EmptyState title="No data yet" compact />;
  const max = Math.max(...rows.map((r) => r.value), 0) || 1; // avoid divide-by-zero when all are 0
  return (
    <ul aria-label={label} className="space-y-4">
      {rows.map((r, i) => (
        <li key={r.key ?? i} title={title?.(r)}>
          <div className="flex items-baseline justify-between gap-4 text-sm">
            <span className="min-w-0 truncate">{r.label}</span>
            <span className="shrink-0 font-medium tabular-nums">{format(r.value)}</span>
          </div>
          <div className="mt-1 h-2 overflow-hidden rounded-full bg-muted" aria-hidden="true">
            <div
              className={cn("h-full rounded-full", BAR_FILL[r.tone ?? "primary"])}
              style={{ width: `${Math.max((r.value / max) * 100, r.value > 0 ? 1 : 0)}%` }}
            />
          </div>
        </li>
      ))}
    </ul>
  );
}

// ---------------------------------------------------------------- states

/** Friendly empty state: what's missing and, ideally, what to do next. */
export function EmptyState({
  title,
  children,
  action,
  icon,
  compact,
}: {
  title: ReactNode;
  children?: ReactNode;
  action?: ReactNode;
  icon?: ReactNode;
  compact?: boolean;
}) {
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center gap-2 text-center",
        compact ? "py-6" : "px-4 py-12",
      )}
    >
      {!compact && (
        <div className="flex size-12 items-center justify-center rounded-full bg-muted text-muted-foreground">
          {icon ?? <Inbox className="size-6" aria-hidden="true" />}
        </div>
      )}
      <p className="text-sm font-medium">{title}</p>
      {children && <p className="max-w-md text-sm text-muted-foreground">{children}</p>}
      {action && <div className="mt-2">{action}</div>}
    </div>
  );
}

// ---------------------------------------------------------------- text

/** Monospace value clipped to one line; the full value is in the tooltip. */
export function Mono({ value, max = 40 }: { value: string | null | undefined; max?: number }) {
  if (!value) return <span className="text-muted-foreground">—</span>;
  const code = (
    <code className="font-mono text-xs">
      {value.length > max ? value.slice(0, max - 1) + "…" : value}
    </code>
  );
  return value.length > max ? (
    <Hint tip={<span className="font-mono break-all">{value}</span>}>{code}</Hint>
  ) : (
    code
  );
}

/** Collapsible pretty-printed JSON. */
export function JsonDetails({ value, summary = "details" }: { value: unknown; summary?: string }) {
  if (value == null) return <span className="text-muted-foreground">—</span>;
  return (
    <details className="group">
      <summary className="cursor-pointer rounded-sm text-sm text-primary select-none hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none">
        {summary}
      </summary>
      <pre className="mt-2 max-h-72 max-w-xl overflow-auto rounded-md bg-muted p-2 font-mono text-xs text-foreground">
        {JSON.stringify(value, null, 2)}
      </pre>
    </details>
  );
}

/** Code block for SQL. */
export function CodeBlock({ children }: { children: ReactNode }) {
  return (
    <pre className="overflow-x-auto rounded-md border bg-muted p-4 font-mono text-xs leading-5 whitespace-pre-wrap text-foreground">
      {children}
    </pre>
  );
}

/** Dash for missing values, in the muted colour. */
export function Dash() {
  return <span className="text-muted-foreground">—</span>;
}

/** In-text link to another page of the app. */
export function TextLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <Link
      href={href}
      className="rounded-sm font-medium text-primary underline-offset-4 hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background focus-visible:outline-none"
    >
      {children}
    </Link>
  );
}
