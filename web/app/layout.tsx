import type { Metadata } from "next";
import { TopMenu } from "@/components/top-menu";
import "./globals.css";

export const metadata: Metadata = {
  title: "fenced-rag",
  description: "A restricted RAG chatbot that answers only from its documents and cites them.",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className="h-full antialiased">
      <body className="flex h-dvh flex-col">
        <TopMenu />
        <main className="flex min-h-0 flex-1 flex-col">{children}</main>
        <footer className="px-4 py-1 text-right text-xs text-muted-foreground">© 2026 Hasan Hüse</footer>
      </body>
    </html>
  );
}
