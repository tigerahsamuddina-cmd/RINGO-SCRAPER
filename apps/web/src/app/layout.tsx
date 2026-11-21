import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "RINGO SCRAPER | Lead Intelligence",
  description: "Discover, enrich, and qualify business prospects for RINGO Agency.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
