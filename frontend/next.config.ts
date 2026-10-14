import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  output: "standalone",
  distDir: process.env.NANCY_NEXT_DIST_DIR ?? ".next",
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${process.env.NANCY_API_PROXY_URL ?? "http://127.0.0.1:8000"}/api/:path*` }];
  },
  reactStrictMode: true
};

export default nextConfig;
