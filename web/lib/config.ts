// Sign-in settings, inlined into the browser bundle at build time (NEXT_PUBLIC_*).
// Keycloak in docker compose and the dev identity provider (backend/devidp) both answer at this issuer URL.
export const OIDC_ISSUER = (
  process.env.NEXT_PUBLIC_OIDC_ISSUER || "http://localhost:8302/realms/opsgraph"
).replace(/\/$/, "");
export const OIDC_CLIENT_ID = process.env.NEXT_PUBLIC_OIDC_CLIENT_ID || "opsgraph-web";
