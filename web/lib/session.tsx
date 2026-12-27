"use client";
// Who is signed in. <SessionProvider> wraps the app; <AuthGate> around the page content shows a
// sign-in screen instead of the page when there is no valid access token. The API is the judge
// of the token (GET /api/me), so an expired or forged one also lands on the sign-in screen.
// Hiding a button here is only a courtesy: the API refuses the action for the wrong role anyway.
import { LogIn } from "lucide-react";
import { usePathname } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { apiFetch, ApiError, SIGNED_OUT_EVENT, type Me } from "./api";
import { getAccessToken, login } from "./oidc";

type Session = {
  status: "loading" | "signed-out" | "signed-in";
  me: Me | null;
  error: string | null;
};

const SessionContext = createContext<Session>({ status: "loading", me: null, error: null });

export function useSession(): Session {
  return useContext(SessionContext);
}

/** Whether the signed-in user's role allows an action. */
export function useCan(permission: Me["permissions"][number]): boolean {
  return useSession().me?.permissions.includes(permission) ?? false;
}

export function SessionProvider({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const [session, setSession] = useState<Session>({ status: "loading", me: null, error: null });

  const refresh = useCallback(() => {
    // No token: signed out without asking the API.
    const check = getAccessToken()
      ? apiFetch<Me>("/api/me")
      : Promise.reject(new ApiError(401, "signed out"));
    check
      .then((me) => setSession({ status: "signed-in", me, error: null }))
      .catch((e: Error) =>
        setSession({
          status: "signed-out",
          me: null,
          // A 401 is just "sign in again"; anything else (API down, no role) is worth showing.
          error: e instanceof ApiError && e.status === 401 ? null : e.message,
        }),
      );
  }, []);

  useEffect(() => {
    if (pathname === "/callback") return; // the callback page finishes sign-in, then navigates
    refresh();
    window.addEventListener(SIGNED_OUT_EVENT, refresh);
    return () => window.removeEventListener(SIGNED_OUT_EVENT, refresh);
  }, [pathname, refresh]);

  return <SessionContext.Provider value={session}>{children}</SessionContext.Provider>;
}

export function AuthGate({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const session = useSession();
  if (pathname === "/callback") return <>{children}</>;
  if (session.status !== "signed-in") return <SignInScreen session={session} />;
  return <>{children}</>;
}

function SignInScreen({ session }: { session: Session }) {
  const [error, setError] = useState<string | null>(null);
  if (session.status === "loading") {
    return <p className="text-sm text-muted-foreground">Checking your sign-in…</p>;
  }
  return (
    <Card className="mx-auto mt-12 max-w-md p-8 text-center">
      <h1 className="text-2xl font-semibold">Sign in to OpsGraph</h1>
      <p className="mt-2 text-sm text-muted-foreground">
        OpsGraph shows which suppliers you pay and which of them appear on exclusion and sanctions
        lists, so every page needs a signed-in user. Your role decides what you can do: analysts ask
        questions and screen vendors, data engineers run the pipelines.
      </p>
      {(session.error || error) && (
        <p role="alert" className="mt-4 text-sm text-danger">
          {session.error || error}
        </p>
      )}
      <Button
        className="mt-6 w-full"
        onClick={() =>
          login().catch((e: Error) => setError(`Cannot reach the sign-in service: ${e.message}`))
        }
      >
        <LogIn className="size-4" aria-hidden="true" />
        Sign in
      </Button>
    </Card>
  );
}

/** Shown in place of a page (or an action) that the user's role does not allow. */
export function NotAllowed({ what, role }: { what: string; role: string }) {
  return (
    <Card className="mx-auto mt-6 max-w-xl p-6 text-center">
      <h2 className="text-lg font-semibold">Your role cannot {what}</h2>
      <p className="mt-2 text-sm text-muted-foreground">
        This needs the {role} role. Ask your administrator if you need it.
      </p>
    </Card>
  );
}
