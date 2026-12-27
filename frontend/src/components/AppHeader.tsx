"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { ClipboardList, LogOut, MessageSquare, Sparkles, User as UserIcon } from "lucide-react";
import { useState } from "react";

import { useAuth } from "@/context/AuthContext";
import { formatDietLabel } from "@/lib/format";

export function AppHeader() {
  const { user, isAuthenticated, isInitializing, logout } = useAuth();
  const pathname = usePathname();
  const router = useRouter();
  const [isLoggingOut, setIsLoggingOut] = useState(false);

  async function handleLogout() {
    setIsLoggingOut(true);
    try {
      const result = await logout();
      router.push(result.serverCookieCleared ? "/login" : "/login?logout=partial");
    } finally {
      setIsLoggingOut(false);
    }
  }

  const navLinkClass = (href: string, matchPrefix = false) => {
    const isActive = matchPrefix
      ? pathname === href || pathname.startsWith(`${href}/`)
      : pathname === href;
    return `inline-flex items-center gap-1.5 rounded-lg px-3 py-2 text-sm font-medium transition-colors ${
      isActive
        ? "bg-orange-50 text-orange-700"
        : "text-stone-600 hover:bg-stone-100 hover:text-stone-900"
    }`;
  };

  return (
    <header className="sticky top-0 z-30 border-b border-stone-200/80 bg-white/90 backdrop-blur-md">
      <div className="mx-auto flex h-16 max-w-5xl items-center justify-between px-4 sm:px-6">
        <Link
          href="/"
          className="flex items-center gap-2.5 text-stone-900 transition-opacity hover:opacity-85"
        >
          <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-orange-600 text-white shadow-sm">
            <Sparkles className="h-5 w-5" aria-hidden="true" />
          </span>
          <div className="leading-tight">
            <span className="block text-base font-bold tracking-tight">Twiggy Genie</span>
            <span className="block text-[11px] font-medium text-stone-500">
              MCP Food Assistant
            </span>
          </div>
        </Link>

        <nav className="flex items-center gap-2" aria-label="Primary navigation">
          {!isInitializing && isAuthenticated && user ? (
            <>
              <Link href="/" className={navLinkClass("/")}>
                Home
              </Link>
              <Link href="/chat" className={navLinkClass("/chat")}>
                <MessageSquare className="h-4 w-4" aria-hidden="true" />
                <span>Chat</span>
              </Link>
              <Link href="/orders" className={navLinkClass("/orders", true)}>
                <ClipboardList className="h-4 w-4" aria-hidden="true" />
                <span>Orders</span>
              </Link>
              <Link href="/profile" className={navLinkClass("/profile")}>
                <UserIcon className="h-4 w-4" aria-hidden="true" />
                <span>Profile</span>
              </Link>
              <span className="hidden items-center gap-1.5 rounded-full border border-emerald-200 bg-emerald-50 px-2.5 py-1 text-xs font-medium text-emerald-800 sm:inline-flex">
                {formatDietLabel(user.profile.diet)}
              </span>
              <button
                type="button"
                onClick={handleLogout}
                disabled={isLoggingOut}
                className="inline-flex items-center gap-1.5 rounded-lg border border-stone-200 bg-white px-3 py-2 text-sm font-medium text-stone-700 transition-colors hover:bg-stone-50 hover:text-stone-900 disabled:cursor-not-allowed disabled:opacity-60"
              >
                <LogOut className="h-4 w-4" aria-hidden="true" />
                <span>{isLoggingOut ? "Signing out..." : "Logout"}</span>
              </button>
            </>
          ) : !isInitializing ? (
            <>
              <Link href="/login" className={navLinkClass("/login")}>
                Sign In
              </Link>
              <Link
                href="/signup"
                className="inline-flex items-center rounded-lg bg-orange-600 px-3.5 py-2 text-sm font-semibold text-white shadow-sm transition-colors hover:bg-orange-700"
              >
                Create Account
              </Link>
            </>
          ) : null}
        </nav>
      </div>
    </header>
  );
}
