// Loading skeletons and the inline error state used while client pages fetch.

import { RotateCw } from "lucide-react";
import { Alert, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";

/** Plain-language error with the technical detail underneath and an optional retry. */
export function ErrorState({
  what,
  error,
  onRetry,
  retrying,
}: {
  what: string;
  error: string;
  onRetry?: () => void;
  retrying?: boolean;
}) {
  return (
    <Alert tone="danger" className="mb-6">
      <AlertTitle>Couldn&apos;t load {what}</AlertTitle>
      <p>
        The OpsGraph API didn&apos;t answer as expected. Check that the API server is running, then
        try again.
      </p>
      <p className="font-mono text-xs break-all opacity-90">{error}</p>
      {onRetry && (
        <Button variant="outline" size="sm" onClick={onRetry} disabled={retrying} className="mt-2">
          <RotateCw className={retrying ? "animate-spin" : undefined} aria-hidden="true" />
          {retrying ? "Retrying…" : "Try again"}
        </Button>
      )}
    </Alert>
  );
}

export function KpiSkeletons({ count }: { count: number }) {
  return (
    <div className="mb-6 grid grid-cols-2 gap-4 sm:grid-cols-3 xl:grid-cols-6">
      {Array.from({ length: count }, (_, i) => (
        <div key={i} className="rounded-lg border bg-card p-4 shadow-sm">
          <Skeleton className="h-4 w-24" />
          <Skeleton className="mt-4 h-6 w-16" />
          <Skeleton className="mt-2 h-3 w-28" />
        </div>
      ))}
    </div>
  );
}

export function TableSkeleton({ rows = 6, cols = 5 }: { rows?: number; cols?: number }) {
  return (
    <div className="space-y-4 px-4 py-4 sm:px-6" aria-hidden="true">
      {Array.from({ length: rows }, (_, r) => (
        <div key={r} className="flex gap-4">
          {Array.from({ length: cols }, (_, c) => (
            <Skeleton key={c} className={c === 0 ? "h-4 flex-[2]" : "h-4 flex-1"} />
          ))}
        </div>
      ))}
    </div>
  );
}

export function CardSkeleton({ rows = 6, cols = 5 }: { rows?: number; cols?: number }) {
  return (
    <Card>
      <CardHeader>
        <Skeleton className="h-5 w-48" />
      </CardHeader>
      <TableSkeleton rows={rows} cols={cols} />
    </Card>
  );
}

export function BarsSkeleton({ rows = 5 }: { rows?: number }) {
  return (
    <Card>
      <CardHeader>
        <Skeleton className="h-5 w-40" />
      </CardHeader>
      <CardContent className="space-y-4">
        {Array.from({ length: rows }, (_, i) => (
          <div key={i} className="space-y-2">
            <Skeleton className="h-3 w-3/4" />
            <Skeleton className="h-2 w-full" />
          </div>
        ))}
      </CardContent>
    </Card>
  );
}

/** Screen-reader announcement while a page loads (the skeletons themselves are aria-hidden). */
export function LoadingText({ what }: { what: string }) {
  return (
    <p role="status" className="sr-only">
      Loading {what}…
    </p>
  );
}
