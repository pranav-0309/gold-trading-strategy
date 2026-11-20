import type { Metadata } from "next";
import { TopBar } from "@/components/TopBar";
import Providers from "./providers";
import "./globals.css";

export const metadata: Metadata = {
  title: "MRG — Macro Regime Gold",
  description: "TIPS-DXY Regime Gold Breakout dashboard",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en" className="dark">
      <body className="min-h-screen bg-[var(--color-bg-base)] text-[var(--color-text-primary)] antialiased">
        <Providers>
          <TopBar />
          {children}
        </Providers>
      </body>
    </html>
  );
}
