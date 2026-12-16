import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  /* config options here */
  // CSP nonce (proxy.ts) tidak kompatibel dengan PPR/cacheComponents:
  // shell statis tidak mendapat nonce per-request. Halaman dirender
  // dinamis per-request (lihat connection() di RootLayout).
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
