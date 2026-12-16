import path from "node:path";
import type { NextConfig } from "next";

// Static export: the FastAPI backend serves the built UI from apps/frontend/out,
// so the whole app runs as one local process on 127.0.0.1.
const nextConfig: NextConfig = {
  output: "export",
  images: { unoptimized: true },
  devIndicators: false,
  outputFileTracingRoot: path.join(__dirname),
};

export default nextConfig;
