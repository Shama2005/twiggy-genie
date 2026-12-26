"use client";

/**
 * Read-only CartContext foundation (Phase 5.3A).
 *
 * Uses POST /api/cart/preview exclusively so syncing never creates an empty Cart row
 * in the database. Visual cart drawer and mutation controls are intentionally deferred
 * to Phase 5.3B.
 */

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";

import { useAuth } from "@/context/AuthContext";
import { ApiError, apiRequest } from "@/lib/api";
import type { CartPreviewResponse } from "@/lib/types";

interface CartContextValue {
  cartPreview: CartPreviewResponse | null;
  isLoading: boolean;
  error: string | null;
  refreshCartPreview: () => Promise<CartPreviewResponse | null>;
}

const CartContext = createContext<CartContextValue | null>(null);

export function CartProvider({ children }: { children: ReactNode }) {
  const { isAuthenticated, isInitializing, token } = useAuth();
  const [cartPreview, setCartPreview] = useState<CartPreviewResponse | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const refreshCartPreview = useCallback(async (): Promise<CartPreviewResponse | null> => {
    if (!token) {
      setCartPreview(null);
      setError(null);
      return null;
    }

    setIsLoading(true);
    try {
      const preview = await apiRequest<CartPreviewResponse>("/api/cart/preview", {
        method: "POST",
        token,
      });
      setCartPreview(preview);
      setError(null);
      return preview;
    } catch (err: unknown) {
      const message =
        err instanceof ApiError
          ? err.message
          : "Unable to load cart preview from the backend.";
      setError(message);
      return null;
    } finally {
      setIsLoading(false);
    }
  }, [token]);

  useEffect(() => {
    if (isInitializing) {
      return;
    }
    if (!isAuthenticated || !token) {
      setCartPreview(null);
      setError(null);
      setIsLoading(false);
      return;
    }
    void refreshCartPreview();
  }, [isAuthenticated, isInitializing, token, refreshCartPreview]);

  const value = useMemo<CartContextValue>(
    () => ({
      cartPreview,
      isLoading,
      error,
      refreshCartPreview,
    }),
    [cartPreview, isLoading, error, refreshCartPreview],
  );

  return <CartContext.Provider value={value}>{children}</CartContext.Provider>;
}

export function useCart(): CartContextValue {
  const ctx = useContext(CartContext);
  if (!ctx) {
    throw new Error("useCart must be used inside <CartProvider>.");
  }
  return ctx;
}
