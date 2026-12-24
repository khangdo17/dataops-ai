import type { Metadata } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import type { ReactNode } from "react";
import { PREFS_SCRIPT } from "@/components/shell/prefs";
import { ServiceBanner } from "@/components/ServiceBanner";
import { AuthProvider } from "@/lib/auth";
import "./globals.css";
import "../styles/shell.css";
import "../styles/operator.css";
import "../styles/experience.css";

// Self-hosted at build time by Next.js: visitors make no request to a font service.
const geist = Geist({ subsets: ["latin"], variable: "--font-geist" });
const geistMono = Geist_Mono({ subsets: ["latin"], variable: "--font-geist-mono", preload: false });

export const metadata: Metadata = {
  title: "DataOps AI",
  description: "Observability for data pipelines",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" className={`${geist.variable} ${geistMono.variable}`} suppressHydrationWarning>
      <body>
        <script dangerouslySetInnerHTML={{ __html: PREFS_SCRIPT }} />
        <AuthProvider>
          <ServiceBanner />
          {children}
        </AuthProvider>
      </body>
    </html>
  );
}
