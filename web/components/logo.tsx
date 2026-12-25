import { cn } from "@/lib/utils";

/** OpsGraph mark: three linked nodes (records resolved into one entity) on an indigo tile. */
export function LogoMark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 32 32" aria-hidden="true" className={cn("size-8 text-primary", className)}>
      <rect width="32" height="32" rx="8" fill="currentColor" />
      <g stroke="var(--primary-foreground)" strokeWidth="2" strokeLinecap="round">
        <line x1="10" y1="11" x2="21" y2="9" />
        <line x1="10" y1="11" x2="16" y2="22" />
        <line x1="21" y1="9" x2="16" y2="22" />
      </g>
      <g fill="var(--primary-foreground)">
        <circle cx="10" cy="11" r="3" />
        <circle cx="21" cy="9" r="3" />
        <circle cx="16" cy="22" r="3.5" />
      </g>
    </svg>
  );
}
