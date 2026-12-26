"use client";

import {
  Building2,
  GitMerge,
  LayoutDashboard,
  MessageSquareText,
  ScanSearch,
  Workflow,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { LogoMark } from "@/components/logo";
import { ThemeToggle } from "@/components/theme-toggle";
import { cn } from "@/lib/utils";

const LINKS = [
  { href: "/", label: "Dashboard", icon: LayoutDashboard },
  { href: "/suppliers", label: "Suppliers", icon: Building2 },
  { href: "/screen", label: "Screen", icon: ScanSearch },
  { href: "/pipelines", label: "Pipelines", icon: Workflow },
  { href: "/er", label: "Entity resolution", icon: GitMerge },
  { href: "/ask", label: "Ask", icon: MessageSquareText },
];

export function AppHeader() {
  const path = usePathname();
  // "/" must match exactly; the others also match their sub-pages (/suppliers/123).
  const isActive = (href: string) => (href === "/" ? path === "/" : path.startsWith(href));

  return (
    <header className="sticky top-0 z-40 border-b bg-card/90 backdrop-blur supports-[backdrop-filter]:bg-card/75">
      <div className="mx-auto flex max-w-7xl flex-wrap items-center gap-x-6 px-4 sm:px-6">
        <Link
          href="/"
          className="flex h-16 items-center gap-2 rounded-md focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background focus-visible:outline-none"
        >
          <LogoMark />
          <span className="text-lg font-semibold tracking-tight">OpsGraph</span>
          <span className="hidden text-sm text-muted-foreground sm:inline">Supplier risk</span>
        </Link>

        <div className="ml-auto md:order-last">
          <ThemeToggle />
        </div>

        {/* Below md the nav drops to its own row and scrolls sideways. */}
        <nav
          aria-label="Main"
          className="-mx-4 flex w-[calc(100%+2rem)] [scrollbar-width:thin] gap-1 overflow-x-auto px-4 pb-2 md:mx-0 md:w-auto md:flex-1 md:overflow-visible md:p-0"
        >
          {LINKS.map(({ href, label, icon: Icon }) => {
            const active = isActive(href);
            return (
              <Link
                key={href}
                href={href}
                aria-current={active ? "page" : undefined}
                className={cn(
                  "inline-flex h-10 shrink-0 items-center gap-2 rounded-md px-3 text-sm font-medium transition-colors focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background focus-visible:outline-none",
                  active
                    ? "bg-primary-soft text-primary-soft-foreground"
                    : "text-muted-foreground hover:bg-muted hover:text-foreground",
                )}
              >
                <Icon className="size-4" aria-hidden="true" />
                {label}
              </Link>
            );
          })}
        </nav>
      </div>
    </header>
  );
}
