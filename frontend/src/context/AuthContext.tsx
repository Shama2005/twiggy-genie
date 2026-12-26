"use client";

/**
 * Shared authentication, profile, and tracked conversation-ID metadata context.
 *
 * Dual-credential design:
 * - Bearer JWT stored in sessionStorage for ordinary REST calls.
 * - HttpOnly `twiggy_web_session` cookie issued/cleared by backend on signup/login/logout
 *   using `credentials: "include"` (never accessible to JavaScript).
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

import { ApiError, apiRequest } from "@/lib/api";
import {
  addKnownConversationId,
  clearAuthSessionStorage,
  clearKnownConversationIds,
  getAccessToken,
  getKnownConversationIds,
  removeKnownConversationId,
  setAccessToken,
} from "@/lib/authStorage";
import type {
  AuthTokenResponse,
  LoginRequest,
  LogoutResponse,
  ProfileUpdateRequest,
  SignupRequest,
  UserResponse,
} from "@/lib/types";

interface LogoutResult {
  serverCookieCleared: boolean;
}

interface AuthContextValue {
  user: UserResponse | null;
  token: string | null;
  isAuthenticated: boolean;
  isInitializing: boolean;
  authError: string | null;
  logoutWarning: string | null;
  /** Metadata only: backend has no conversation-list or history endpoint. */
  conversationIds: string[];
  login: (payload: LoginRequest) => Promise<UserResponse>;
  signup: (payload: SignupRequest) => Promise<UserResponse>;
  logout: () => Promise<LogoutResult>;
  refreshProfile: () => Promise<UserResponse | null>;
  updateProfile: (payload: ProfileUpdateRequest) => Promise<UserResponse>;
  trackConversationId: (conversationId: string) => void;
  untrackConversationId: (conversationId: string) => void;
  clearTrackedConversations: () => void;
  clearAuthError: () => void;
  clearLogoutWarning: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<UserResponse | null>(null);
  const [token, setToken] = useState<string | null>(null);
  const [isInitializing, setIsInitializing] = useState(true);
  const [authError, setAuthError] = useState<string | null>(null);
  const [logoutWarning, setLogoutWarning] = useState<string | null>(null);
  const [conversationIds, setConversationIds] = useState<string[]>([]);

  const clearLocalSession = useCallback(() => {
    clearAuthSessionStorage();
    setToken(null);
    setUser(null);
    setConversationIds([]);
  }, []);

  useEffect(() => {
    let active = true;
    const storedToken = getAccessToken();
    const storedConversationIds = getKnownConversationIds();

    if (!storedToken) {
      setIsInitializing(false);
      return;
    }

    setToken(storedToken);
    setConversationIds(storedConversationIds);

    apiRequest<UserResponse>("/api/profile", { token: storedToken })
      .then((profileUser) => {
        if (!active) {
          return;
        }
        setUser(profileUser);
        setAuthError(null);
      })
      .catch((err: unknown) => {
        if (!active) {
          return;
        }
        if (err instanceof ApiError && err.status === 401) {
          clearLocalSession();
          setAuthError("Your session has expired. Please sign in again.");
        } else {
          setAuthError(
            err instanceof Error
              ? err.message
              : "Could not verify your session with the backend.",
          );
        }
      })
      .finally(() => {
        if (active) {
          setIsInitializing(false);
        }
      });

    return () => {
      active = false;
    };
  }, [clearLocalSession]);

  const applyAuthenticatedSession = useCallback((result: AuthTokenResponse) => {
    setAccessToken(result.token);
    setToken(result.token);
    setUser(result.user);
    setAuthError(null);
    setLogoutWarning(null);
    setConversationIds(getKnownConversationIds());
  }, []);

  const login = useCallback(
    async (payload: LoginRequest): Promise<UserResponse> => {
      const result = await apiRequest<AuthTokenResponse>("/api/auth/login", {
        method: "POST",
        body: payload,
        auth: false,
        credentials: "include",
      });
      applyAuthenticatedSession(result);
      return result.user;
    },
    [applyAuthenticatedSession],
  );

  const signup = useCallback(
    async (payload: SignupRequest): Promise<UserResponse> => {
      const result = await apiRequest<AuthTokenResponse>("/api/auth/signup", {
        method: "POST",
        body: payload,
        auth: false,
        credentials: "include",
      });
      applyAuthenticatedSession(result);
      return result.user;
    },
    [applyAuthenticatedSession],
  );

  const logout = useCallback(async (): Promise<LogoutResult> => {
    let serverCookieCleared = false;
    try {
      await apiRequest<LogoutResponse>("/api/auth/logout", {
        method: "POST",
        auth: false,
        credentials: "include",
      });
      serverCookieCleared = true;
    } catch {
      // Do not expose server internals, tokens, or cookie values.
      serverCookieCleared = false;
    } finally {
      clearLocalSession();
      setAuthError(null);
      setLogoutWarning(
        serverCookieCleared
          ? null
          : "You were signed out locally in this tab, but clearing your server-side browser session cookie could not be confirmed. If this is a shared device, remove this site's cookies using your browser settings before leaving. Otherwise, try signing in and signing out again once the server is available.",
      );
    }
    return { serverCookieCleared };
  }, [clearLocalSession]);

  const refreshProfile = useCallback(async (): Promise<UserResponse | null> => {
    const activeToken = getAccessToken();
    if (!activeToken) {
      clearLocalSession();
      return null;
    }

    try {
      const refreshed = await apiRequest<UserResponse>("/api/profile", {
        token: activeToken,
      });
      setUser(refreshed);
      setAuthError(null);
      return refreshed;
    } catch (err: unknown) {
      if (err instanceof ApiError && err.status === 401) {
        clearLocalSession();
        setAuthError("Your session has expired. Please sign in again.");
        return null;
      }
      throw err;
    }
  }, [clearLocalSession]);

  const updateProfile = useCallback(
    async (payload: ProfileUpdateRequest): Promise<UserResponse> => {
      const activeToken = getAccessToken();
      if (!activeToken) {
        clearLocalSession();
        throw new ApiError(401, "You must be signed in to update your profile.");
      }

      try {
        const updated = await apiRequest<UserResponse>("/api/profile", {
          method: "PATCH",
          body: payload,
          token: activeToken,
        });
        setUser(updated);
        setAuthError(null);
        return updated;
      } catch (err: unknown) {
        if (err instanceof ApiError && err.status === 401) {
          clearLocalSession();
          setAuthError("Your session has expired. Please sign in again.");
        }
        throw err;
      }
    },
    [clearLocalSession],
  );

  const trackConversationId = useCallback((conversationId: string) => {
    setConversationIds(addKnownConversationId(conversationId));
  }, []);

  const untrackConversationId = useCallback((conversationId: string) => {
    setConversationIds(removeKnownConversationId(conversationId));
  }, []);

  const clearTrackedConversations = useCallback(() => {
    clearKnownConversationIds();
    setConversationIds([]);
  }, []);

  const clearAuthError = useCallback(() => {
    setAuthError(null);
  }, []);

  const clearLogoutWarning = useCallback(() => {
    setLogoutWarning(null);
  }, []);

  const value = useMemo<AuthContextValue>(
    () => ({
      user,
      token,
      isAuthenticated: Boolean(user && token),
      isInitializing,
      authError,
      logoutWarning,
      conversationIds,
      login,
      signup,
      logout,
      refreshProfile,
      updateProfile,
      trackConversationId,
      untrackConversationId,
      clearTrackedConversations,
      clearAuthError,
      clearLogoutWarning,
    }),
    [
      user,
      token,
      isInitializing,
      authError,
      logoutWarning,
      conversationIds,
      login,
      signup,
      logout,
      refreshProfile,
      updateProfile,
      trackConversationId,
      untrackConversationId,
      clearTrackedConversations,
      clearAuthError,
      clearLogoutWarning,
    ],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside <AuthProvider>.");
  }
  return ctx;
}
