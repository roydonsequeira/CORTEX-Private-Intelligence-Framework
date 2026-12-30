import type { Metadata, Viewport } from "next";

import { FIELD, THEME_SCRIPT } from "@/lib/themeScript";

import { fontVariables } from "./fonts";
import "./globals.css";

export const metadata: Metadata = {
  title: { default: "Quietpost", template: "%s – Quietpost" },
  description: "A private AI chief of staff that runs on your own machine."
};

export const viewport: Viewport = {
  colorScheme: "light dark",
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: FIELD.light },
    { media: "(prefers-color-scheme: dark)", color: FIELD.dark }
  ]
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    // The script below can have put the chosen theme on <html> before React reads the page.
    <html lang="en" className={fontVariables} suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_SCRIPT }} />
      </head>
      <body>{children}</body>
    </html>
  );
}
