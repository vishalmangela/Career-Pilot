import type { NextConfig } from "next";

// The browser only ever talks to this origin. /api is forwarded to the API service, so the session cookie
// stays same-origin and no cross-origin credentials are needed.
const apiOrigin = (process.env.CP_API_ORIGIN ?? "http://127.0.0.1:4201").replace(/\/$/, "");

const config: NextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  // container images use the standalone server; local builds on Windows skip it (it needs symlink rights)
  output: process.env.CP_WEB_STANDALONE === "1" ? "standalone" : undefined,
  experimental: {
    // document generation and question-library builds can take longer than the default 30 s
    proxyTimeout: 300_000,
  },
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${apiOrigin}/api/:path*` }];
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Referrer-Policy", value: "no-referrer" },
          { key: "Permissions-Policy", value: "camera=(), geolocation=(), microphone=(self)" },
        ],
      },
    ];
  },
};

export default config;
