import type { Metadata, Viewport } from "next";
import type { ReactNode } from "react";
import "./globals.css";
import { ServiceWorkerRegistrar } from "./components/ServiceWorkerRegistrar";

export const metadata: Metadata = {
  title: "Full Nancy",
  description: "Adaptive paper-first trading command center with safety-gated live architecture.",
  appleWebApp: {
    capable: true,
    title: "Full Nancy",
    statusBarStyle: "black-translucent"
  }
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  themeColor: "#111816"
};

export default function RootLayout({ children }: Readonly<{ children: ReactNode }>) {
  return (
    <html lang="en">
      <body>
        <ServiceWorkerRegistrar />
        {children}
      </body>
    </html>
  );
}
