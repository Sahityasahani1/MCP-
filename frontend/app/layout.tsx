import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "AMRA — AI Research & Data Workspace",
  description: "AI research workspace for finding peer-reviewed papers, sourcing datasets, and preparing ML-ready data.",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en">
      <body className="bg-white text-black antialiased selection:bg-[#FFFF00] selection:text-black">
        {children}
      </body>
    </html>
  );
}
