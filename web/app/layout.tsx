import "@fontsource-variable/inter";
import "./globals.css";
import type { Metadata, Viewport } from "next";
import type { ReactNode } from "react";
import { AppHeader } from "@/components/app-header";
import { TooltipProvider } from "@/components/ui/tooltip";
import { AuthGate, SessionProvider } from "@/lib/session";

export const metadata: Metadata = {
  title: "OpsGraph — supplier risk",
  description:
    "Federal contract awards linked to SAM exclusions and OFAC sanctions via entity resolution",
};

export const viewport: Viewport = {
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#f8fafc" },
    { media: "(prefers-color-scheme: dark)", color: "#020617" },
  ],
};

// Runs before first paint so the page never flashes the wrong theme.
// A stored choice ("light" / "dark") wins; otherwise follow the OS, live.
const themeScript = `(function(){try{var r=document.documentElement,m=matchMedia('(prefers-color-scheme: dark)');function a(d){r.classList.toggle('dark',d)}var t=localStorage.getItem('theme');a(t?t==='dark':m.matches);m.addEventListener('change',function(e){if(!localStorage.getItem('theme'))a(e.matches)})}catch(e){}})()`;

// Root layout: sticky header + centred content. Every page is a client component
// that fetches its own data from /api/... (proxied to FastAPI by next.config.ts).
export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: themeScript }} />
      </head>
      <body className="min-h-dvh">
        <SessionProvider>
          <TooltipProvider delayDuration={200}>
            <a
              href="#main"
              className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded-md focus:bg-card focus:px-4 focus:py-2 focus:ring-2 focus:ring-ring"
            >
              Skip to content
            </a>
            <AppHeader />
            <main id="main" className="mx-auto max-w-7xl px-4 py-8 sm:px-6">
              <AuthGate>{children}</AuthGate>
            </main>
          </TooltipProvider>
        </SessionProvider>
      </body>
    </html>
  );
}
