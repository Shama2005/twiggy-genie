"use client";

import { useEffect, type ReactNode } from "react";
import { usePathname, useRouter } from "next/navigation";
import { Loader2 } from "lucide-react";

import { useAuth } from "@/context/AuthContext";

interface ProtectedRouteProps {
  children: ReactNode;
}

export function ProtectedRoute({ children }: ProtectedRouteProps) {
  const { isAuthenticated, isInitializing } = useAuth();
  const router = useRouter();
  const pathname = usePathname();

  useEffect(() => {
    if (!isInitializing && !isAuthenticated) {
      const next = pathname && pathname.startsWith("/") ? `?next=${encodeURIComponent(pathname)}` : "";
      router.replace(`/login${next}`);
    }
  }, [isAuthenticated, isInitializing, pathname, router]);

  if (isInitializing) {
    return (
      <div className="flex min-h-[60vh] flex-col items-center justify-center gap-3 text-stone-600">
        <Loader2 className="h-6 w-6 animate-spin text-orange-600" aria-hidden="true" />
        <p className="text-sm font-medium">Checking your session...</p>
      </div>
    );
  }

  if (!isAuthenticated) {
    return (
      <div className="flex min-h-[60vh] flex-col items-center justify-center gap-3 text-stone-600">
        <Loader2 className="h-6 w-6 animate-spin text-orange-600" aria-hidden="true" />
        <p className="text-sm font-medium">Redirecting to sign in...</p>
      </div>
    );
  }

  return <>{children}</>;
}
