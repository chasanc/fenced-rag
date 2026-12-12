import type { NextConfig } from "next";

// Server-only (never NEXT_PUBLIC_). Rewrites are resolved at build time, so `next build`
// needs the same value as the one you run with (the Dockerfile takes it as a build arg).
const BACKEND_URL = process.env.BACKEND_URL ?? "http://localhost:8000";

const nextConfig: NextConfig = {
  output: "standalone",
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${BACKEND_URL}/api/:path*` }];
  },
};

export default nextConfig;
