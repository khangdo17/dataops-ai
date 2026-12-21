import type { Metadata } from "next";
import type { ReactNode } from "react";
import { ServiceBanner } from "@/components/ServiceBanner";
import { AuthProvider } from "@/lib/auth";
import "./globals.css";

export const metadata: Metadata = {
  title: "DataOps AI",
  description: "Observability for data pipelines",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>
        <AuthProvider>
          <ServiceBanner />
          {children}
        </AuthProvider>
      </body>
    </html>
  );
}
