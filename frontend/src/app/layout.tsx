import type { Metadata } from "next";
import type { ReactNode } from "react";

import { AppHeader } from "@/components/AppHeader";
import { AuthProvider } from "@/context/AuthContext";
import { CartProvider } from "@/context/CartContext";
import "./globals.css";

export const metadata: Metadata = {
  title: "Twiggy Genie — Order Food over MCP",
  description:
    "Twiggy Genie web application with profile-aware dietary guardrails and dual-credential authentication.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body className="min-h-screen bg-[#faf8f5] text-stone-900">
        <AuthProvider>
          <CartProvider>
            <div className="flex min-h-screen flex-col">
              <AppHeader />
              <main className="mx-auto w-full max-w-5xl flex-1 px-4 py-8 sm:px-6">
                {children}
              </main>
              <footer className="border-t border-stone-200/70 bg-white/60 py-4 text-center text-xs text-stone-500">
                Twiggy Genie · AccioJob AI Open 2026 · Phase 5.3A Foundation
              </footer>
            </div>
          </CartProvider>
        </AuthProvider>
      </body>
    </html>
  );
}
