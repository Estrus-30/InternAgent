import type { NextConfig } from 'next';

const nextConfig: NextConfig = {
  devIndicators: false,
  ...(process.env.INTERNAGENT_STANDALONE === "1" ? { output: "standalone" } : {}),
};

export default nextConfig;
