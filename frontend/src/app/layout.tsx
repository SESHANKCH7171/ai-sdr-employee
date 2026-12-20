import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Seshank AI Labs // Autonomous B2B SDR",
  description: "Autonomous B2B SDR Command Center powered by Mesh API",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className="h-full antialiased dark">
      <body className="min-h-full bg-[#09090B] text-zinc-100 flex flex-col font-sans">
        {children}
      </body>
    </html>
  );
}
