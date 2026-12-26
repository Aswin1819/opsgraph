// "Data as of": every answer is only as current as the last successful sync of each source.
// Shown on the dashboard, a supplier page, Ask and Screen, so a stale or failed source is
// never silent. The backend decides what "stale" means (api.py, data_freshness).

import { Clock } from "lucide-react";
import { Alert, AlertTitle } from "@/components/ui/alert";
import { dt } from "@/lib/format";
import type { Freshness } from "@/lib/types";

export function DataAsOf({ items, className }: { items: Freshness[]; className?: string }) {
  if (!items || items.length === 0) return null;
  const stale = items.filter((f) => f.stale);
  if (stale.length > 0)
    return (
      <Alert tone="warning" className={className}>
        <AlertTitle>Some data may be out of date</AlertTitle>
        <ul className="list-disc pl-4">
          {stale.map((f) => (
            <li key={f.source}>
              <span className="font-medium">{f.source}</span>: {f.stale_reason} (last good sync{" "}
              {dt(f.last_success_at)})
            </li>
          ))}
        </ul>
      </Alert>
    );
  return (
    <p
      className={`flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground ${className ?? ""}`}
    >
      <Clock className="size-3.5" aria-hidden="true" />
      <span>Data as of</span>
      {items.map((f) => (
        <span key={f.source} className="tabular-nums">
          <span className="font-medium text-foreground">{f.source}</span> {dt(f.last_success_at)}
        </span>
      ))}
    </p>
  );
}
