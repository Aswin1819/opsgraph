"use client";

// Route-level error boundary. If a page throws while rendering (e.g. the API
// returned a shape the page did not expect), show the message inside the app
// shell instead of a blank screen.

import { House, RotateCw } from "lucide-react";
import Link from "next/link";
import { Alert, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";

export default function ErrorPage({ error, reset }: { error: Error; reset: () => void }) {
  return (
    <div className="mx-auto max-w-2xl py-12">
      <Alert tone="danger">
        <AlertTitle>Something went wrong on this page</AlertTitle>
        <p>
          The page hit an unexpected problem while showing its data. Trying again usually fixes a
          temporary hiccup; if it keeps happening, the API may have returned something the page
          didn&apos;t expect.
        </p>
        <p className="font-mono text-xs break-all opacity-90">{error.message}</p>
        <div className="mt-2 flex flex-wrap gap-2">
          <Button size="sm" onClick={reset}>
            <RotateCw aria-hidden="true" />
            Try again
          </Button>
          <Button size="sm" variant="outline" asChild>
            <Link href="/">
              <House aria-hidden="true" />
              Go to the dashboard
            </Link>
          </Button>
        </div>
      </Alert>
    </div>
  );
}
