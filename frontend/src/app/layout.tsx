import type { Metadata } from "next";
import { Archivo } from "next/font/google";
import type { ReactNode } from "react";
import { ServiceBanner } from "@/components/ServiceBanner";
import { AuthProvider } from "@/lib/auth";
import "./globals.css";
import "../styles/operator.css";
import "../styles/experience.css";

// Self-hosted at build time by Next.js: visitors make no request to a font service.
const archivo = Archivo({ subsets: ["latin"], axes: ["wdth"], variable: "--font-archivo" });

export const metadata: Metadata = {
  title: "DataOps AI",
  description: "Observability for data pipelines",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" className={archivo.variable}>
      <body>
        <AuthProvider>
          <ServiceBanner />
          {children}
        </AuthProvider>
      </body>
    </html>
  );
}
