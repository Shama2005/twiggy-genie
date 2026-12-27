"use client";

/**
 * CartContext backed by read-only POST /api/cart/preview as the single display source of truth.
 *
 * Concurrency & freshness guarantees:
 * - Coalesces overlapping preview refreshes and schedules one follow-up refresh when a
 *   mutation completes while a preview request is already in flight.
 * - Uses monotonic request IDs and token guards so stale responses never overwrite newer state.
 * - Never auto-retries cart mutations; always refreshes preview after success, error, or
 *   uncertain network failure.
 */

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

import { useAuth } from "@/context/AuthContext";
import { ApiError, apiRequest } from "@/lib/api";
import type {
  CartPreviewResponse,
  CartResponse,
  RestaurantSummaryResponse,
} from "@/lib/types";

interface CartMutationResult {
  ok: boolean;
  uncertain: boolean;
  message: string | null;
}

interface CartContextValue {
  cartPreview: CartPreviewResponse | null;
  restaurantSummary: RestaurantSummaryResponse | null;
  isLoading: boolean;
  isRefreshing: boolean;
  isMutating: boolean;
  mutatingDishIds: ReadonlySet<string>;
  error: string | null;
  mutationError: string | null;
  mutationWarning: string | null;
  isStale: boolean;
  refreshCartPreview: () => Promise<CartPreviewResponse | null>;
  addItem: (dishId: string, quantity?: number) => Promise<CartMutationResult>;
  updateItemQuantity: (dishId: string, quantity: number) => Promise<CartMutationResult>;
  removeItem: (dishId: string) => Promise<CartMutationResult>;
  clearCart: () => Promise<CartMutationResult>;
  clearMutationFeedback: () => void;
}

const CartContext = createContext<CartContextValue | null>(null);

function isUncertainError(err: unknown): boolean {
  if (!(err instanceof ApiError)) {
    return true;
  }
  return err.status === 0 || err.status >= 500;
}

export function CartProvider({ children }: { children: ReactNode }) {
  const { isAuthenticated, isInitializing, token, refreshProfile } = useAuth();

  const [cartPreview, setCartPreview] = useState<CartPreviewResponse | null>(null);
  const [restaurantSummary, setRestaurantSummary] = useState<RestaurantSummaryResponse | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [isMutating, setIsMutating] = useState(false);
  const [mutatingDishIds, setMutatingDishIds] = useState<Set<string>>(() => new Set());
  const [error, setError] = useState<string | null>(null);
  const [mutationError, setMutationError] = useState<string | null>(null);
  const [mutationWarning, setMutationWarning] = useState<string | null>(null);
  const [isStale, setIsStale] = useState(false);

  const tokenRef = useRef<string | null>(token);
  tokenRef.current = token;

  const hasLoadedOnceRef = useRef(false);
  const activeRequestSeqRef = useRef(0);
  const inFlightPromiseRef = useRef<Promise<CartPreviewResponse | null> | null>(null);
  const followUpNeededRef = useRef(false);
  const restaurantCacheRef = useRef<Map<string, RestaurantSummaryResponse>>(new Map());
  const mutatingKeysRef = useRef<Set<string>>(new Set());

  const loadRestaurantSummary = useCallback(
    async (restaurantId: string | null, activeToken: string) => {
      if (!restaurantId) {
        setRestaurantSummary(null);
        return;
      }
      const cached = restaurantCacheRef.current.get(restaurantId);
      if (cached) {
        setRestaurantSummary(cached);
        return;
      }
      try {
        const detail = await apiRequest<RestaurantSummaryResponse>(
          `/api/restaurants/${encodeURIComponent(restaurantId)}`,
          { token: activeToken },
        );
        if (tokenRef.current !== activeToken) {
          return;
        }
        restaurantCacheRef.current.set(restaurantId, detail);
        setRestaurantSummary(detail);
      } catch {
        // Non-fatal: cart preview still renders restaurant_id safely without blocking.
        if (tokenRef.current === activeToken) {
          setRestaurantSummary(null);
        }
      }
    },
    [],
  );

  const executePreviewFetch = useCallback(
    async (activeToken: string): Promise<CartPreviewResponse | null> => {
      const seq = ++activeRequestSeqRef.current;
      if (!hasLoadedOnceRef.current) {
        setIsLoading(true);
      } else {
        setIsRefreshing(true);
      }

      try {
        const preview = await apiRequest<CartPreviewResponse>("/api/cart/preview", {
          method: "POST",
          token: activeToken,
        });
        if (tokenRef.current !== activeToken || seq !== activeRequestSeqRef.current) {
          return null;
        }
        hasLoadedOnceRef.current = true;
        setCartPreview(preview);
        setError(null);
        setIsStale(false);
        void loadRestaurantSummary(preview.restaurant_id, activeToken);
        return preview;
      } catch (err: unknown) {
        if (tokenRef.current !== activeToken || seq !== activeRequestSeqRef.current) {
          return null;
        }
        if (err instanceof ApiError && err.status === 401) {
          setError("Your session has expired. Please sign in again.");
          void refreshProfile().catch(() => undefined);
          return null;
        }
        const message =
          err instanceof ApiError
            ? err.message
            : "Unable to load cart preview from the backend.";
        setError(message);
        if (hasLoadedOnceRef.current) {
          setIsStale(true);
        }
        return null;
      } finally {
        if (tokenRef.current === activeToken && seq === activeRequestSeqRef.current) {
          setIsLoading(false);
          setIsRefreshing(false);
        }
      }
    },
    [loadRestaurantSummary, refreshProfile],
  );

  const refreshCartPreview = useCallback(async (): Promise<CartPreviewResponse | null> => {
    const activeToken = tokenRef.current;
    if (!activeToken) {
      setCartPreview(null);
      setRestaurantSummary(null);
      setError(null);
      setIsStale(false);
      return null;
    }

    if (inFlightPromiseRef.current) {
      // Coalesce concurrent requests and guarantee one fresh follow-up read after completion.
      followUpNeededRef.current = true;
      return inFlightPromiseRef.current;
    }

    const runLoop = async (): Promise<CartPreviewResponse | null> => {
      let latest: CartPreviewResponse | null = null;
      do {
        followUpNeededRef.current = false;
        const currentToken = tokenRef.current;
        if (!currentToken) {
          break;
        }
        latest = await executePreviewFetch(currentToken);
      } while (followUpNeededRef.current && tokenRef.current);
      return latest;
    };

    const promise = runLoop().finally(() => {
      inFlightPromiseRef.current = null;
    });
    inFlightPromiseRef.current = promise;
    return promise;
  }, [executePreviewFetch]);

  useEffect(() => {
    if (isInitializing) {
      return;
    }
    if (!isAuthenticated || !token) {
      activeRequestSeqRef.current += 1;
      followUpNeededRef.current = false;
      hasLoadedOnceRef.current = false;
      restaurantCacheRef.current.clear();
      mutatingKeysRef.current.clear();
      setCartPreview(null);
      setRestaurantSummary(null);
      setError(null);
      setMutationError(null);
      setMutationWarning(null);
      setIsLoading(false);
      setIsRefreshing(false);
      setIsMutating(false);
      setMutatingDishIds(new Set());
      setIsStale(false);
      return;
    }
    void refreshCartPreview();
  }, [isAuthenticated, isInitializing, token, refreshCartPreview]);

  const runMutation = useCallback(
    async (
      lockKey: string,
      action: (activeToken: string) => Promise<void>,
      opts?: { allowNotFoundAsSuccess?: boolean },
    ): Promise<CartMutationResult> => {
      const activeToken = tokenRef.current;
      if (!activeToken) {
        return {
          ok: false,
          uncertain: false,
          message: "You must be signed in to update your cart.",
        };
      }
      if (mutatingKeysRef.current.has(lockKey)) {
        return {
          ok: false,
          uncertain: false,
          message: "A cart update for this item is already in progress.",
        };
      }

      mutatingKeysRef.current.add(lockKey);
      setMutatingDishIds(new Set(mutatingKeysRef.current));
      setIsMutating(true);
      setMutationError(null);
      setMutationWarning(null);

      try {
        await action(activeToken);
        await refreshCartPreview();
        return { ok: true, uncertain: false, message: null };
      } catch (err: unknown) {
        if (
          opts?.allowNotFoundAsSuccess &&
          err instanceof ApiError &&
          err.status === 404
        ) {
          await refreshCartPreview();
          return { ok: true, uncertain: false, message: null };
        }

        if (err instanceof ApiError && err.status === 401) {
          setMutationError("Your session has expired. Please sign in again.");
          void refreshProfile().catch(() => undefined);
          return {
            ok: false,
            uncertain: false,
            message: "Your session has expired. Please sign in again.",
          };
        }

        const uncertain = isUncertainError(err);
        const msg =
          err instanceof ApiError
            ? err.message
            : "Could not confirm whether the cart update completed.";

        if (uncertain) {
          setMutationWarning(
            "This cart change may already have completed on the server. The cart has been refreshed below before you retry.",
          );
        } else {
          setMutationError(msg);
        }

        // Always refresh read-only preview after failed or uncertain mutations.
        await refreshCartPreview();
        return { ok: false, uncertain, message: msg };
      } finally {
        mutatingKeysRef.current.delete(lockKey);
        setMutatingDishIds(new Set(mutatingKeysRef.current));
        setIsMutating(mutatingKeysRef.current.size > 0);
      }
    },
    [refreshCartPreview, refreshProfile],
  );

  const addItem = useCallback(
    async (dishId: string, quantity = 1): Promise<CartMutationResult> =>
      runMutation(dishId, async (activeToken) => {
        await apiRequest<CartResponse>("/api/cart/items", {
          method: "POST",
          body: { dish_id: dishId, quantity },
          token: activeToken,
        });
      }),
    [runMutation],
  );

  const updateItemQuantity = useCallback(
    async (dishId: string, quantity: number): Promise<CartMutationResult> =>
      runMutation(dishId, async (activeToken) => {
        await apiRequest<CartResponse>(
          `/api/cart/items/${encodeURIComponent(dishId)}`,
          {
            method: "PATCH",
            body: { quantity },
            token: activeToken,
          },
        );
      }),
    [runMutation],
  );

  const removeItem = useCallback(
    async (dishId: string): Promise<CartMutationResult> =>
      runMutation(dishId, async (activeToken) => {
        await apiRequest<CartResponse>(
          `/api/cart/items/${encodeURIComponent(dishId)}`,
          {
            method: "DELETE",
            token: activeToken,
          },
        );
      }),
    [runMutation],
  );

  const clearCart = useCallback(
    async (): Promise<CartMutationResult> =>
      runMutation(
        "__clear__",
        async (activeToken) => {
          await apiRequest<CartResponse>("/api/cart", {
            method: "DELETE",
            token: activeToken,
          });
        },
        { allowNotFoundAsSuccess: true },
      ),
    [runMutation],
  );

  const clearMutationFeedback = useCallback(() => {
    setMutationError(null);
    setMutationWarning(null);
  }, []);

  const value = useMemo<CartContextValue>(
    () => ({
      cartPreview,
      restaurantSummary,
      isLoading,
      isRefreshing,
      isMutating,
      mutatingDishIds,
      error,
      mutationError,
      mutationWarning,
      isStale,
      refreshCartPreview,
      addItem,
      updateItemQuantity,
      removeItem,
      clearCart,
      clearMutationFeedback,
    }),
    [
      cartPreview,
      restaurantSummary,
      isLoading,
      isRefreshing,
      isMutating,
      mutatingDishIds,
      error,
      mutationError,
      mutationWarning,
      isStale,
      refreshCartPreview,
      addItem,
      updateItemQuantity,
      removeItem,
      clearCart,
      clearMutationFeedback,
    ],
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
