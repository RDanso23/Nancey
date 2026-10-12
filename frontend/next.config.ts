import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  output: "standalone",
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${process.env.NANCY_API_PROXY_URL ?? "http://127.0.0.1:8000"}/api/:path*` }];
  },
  reactStrictMode: true
};

export default nextConfig;
