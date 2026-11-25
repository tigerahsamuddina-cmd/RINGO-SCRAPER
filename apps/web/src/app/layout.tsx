import type { Metadata } from "next";
import "./globals.css";
import "./aurora.css";

export const metadata: Metadata = {
  title: "RINGO SCRAPER | Lead Intelligence",
  description: "Discover, enrich, and qualify business prospects in the private RINGO workspace.",
  icons: {
    icon: "/ringo-logo.png",
    shortcut: "/ringo-logo.png",
    apple: "/ringo-logo.png",
  },
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
