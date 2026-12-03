import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "SDA Orbital Conjunction Analyzer",
  description:
    "Air-gapped Space Domain Awareness dashboard with SGP4 propagation, conjunction screening and CDM export.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body className="min-h-screen antialiased">{children}</body>
    </html>
  );
}