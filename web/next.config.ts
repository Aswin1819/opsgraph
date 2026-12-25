import type { NextConfig } from "next";

// Where the FastAPI backend lives. Read when the config is loaded, which for
// `next build` means it is baked into the build output (rewrites are compiled
// into the routes manifest). Rebuild the image to point at a different API.
const API_URL = process.env.API_URL || "http://127.0.0.1:8102";

const nextConfig: NextConfig = {
  // Self-contained server bundle (.next/standalone/server.js) for the Docker image.
  output: "standalone",
  // A real-model question can take longer than the 30 s default proxy timeout (several model calls).
  experimental: { proxyTimeout: 240_000 },
  // Proxy /api/* to the backend so the browser only ever talks to this origin (no CORS).
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${API_URL}/api/:path*` }];
  },
};

export default nextConfig;
