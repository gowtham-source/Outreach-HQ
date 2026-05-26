/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  // We serve the user's locally-generated resume PDFs through a Next API
  // route; no <Image> from external hosts. Keep it minimal.
  images: { remotePatterns: [] },
};
export default nextConfig;
