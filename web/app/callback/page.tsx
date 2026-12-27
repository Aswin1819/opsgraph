"use client";
// Where the identity provider sends the browser back after sign-in, with a one-time code. We
// check `state`, trade the code (plus the PKCE verifier) for tokens, then open the page the user
// started from.
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { handleCallback, login, takeReturnTo } from "@/lib/oidc";

export default function CallbackPage() {
  const router = useRouter();
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    handleCallback(window.location.search)
      .then(() => router.replace(takeReturnTo()))
      .catch((e: Error) => setError(e.message));
  }, [router]);

  if (!error) return <p className="text-sm text-muted-foreground">Finishing sign-in…</p>;
  return (
    <Card className="mx-auto mt-12 max-w-md p-8 text-center">
      <h1 className="text-xl font-semibold">Sign-in did not finish</h1>
      <p role="alert" className="mt-2 text-sm text-danger">
        {error}
      </p>
      <Button className="mt-6 w-full" onClick={() => login("/")}>
        Try again
      </Button>
    </Card>
  );
}
