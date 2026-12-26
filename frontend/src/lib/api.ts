/**
 * Typed HTTP client helpers for the Twiggy Genie FastAPI backend.
 *
 * Two intentionally separated transport helpers:
 * 1. `apiRequest()` — ordinary REST endpoints authenticated via Bearer JWT from sessionStorage.
 *    Accepts optional `credentials: "include"` only for routes that issue/clear the HttpOnly
 *    `twiggy_web_session` cookie (signup, login, logout).
 * 2. `cookieOnlyRequest()` — browser-only HttpOnly cookie endpoints (such as high-value
 *    human approval in Phase 5.3C). Always sends `credentials: "include"` and strictly
 *    forbids/never attaches any `Authorization` header (matching backend `get_web_session_user()`).
 */

import { getAccessToken } from "@/lib/authStorage";

const RAW_API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";
export const API_BASE_URL = RAW_API_BASE.trim().replace(/\/+$/, "");

export class ApiError extends Error {
  readonly status: number;
  readonly detail: unknown;

  constructor(status: number, message: string, detail: unknown = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

interface ValidationIssue {
  loc?: unknown[];
  msg?: string;
}

function extractErrorMessage(payload: unknown, status: number): string {
  if (typeof payload === "string" && payload.trim().length > 0) {
    return payload.trim();
  }
  if (payload && typeof payload === "object" && "detail" in payload) {
    const detail = (payload as { detail: unknown }).detail;
    if (typeof detail === "string" && detail.trim().length > 0) {
      return detail.trim();
    }
    if (Array.isArray(detail) && detail.length > 0) {
      const messages = detail
        .map((item) => {
          const issue = item as ValidationIssue;
          if (!issue || typeof issue.msg !== "string") {
            return null;
          }
          const field = Array.isArray(issue.loc)
            ? issue.loc.filter((part) => part !== "body").join(".")
            : "";
          return field ? `${field}: ${issue.msg}` : issue.msg;
        })
        .filter((msg): msg is string => Boolean(msg));
      if (messages.length > 0) {
        return messages.join("; ");
      }
    }
  }
  return `Request failed with status ${status}.`;
}

function buildUrl(path: string): string {
  if (path.startsWith("http://") || path.startsWith("https://")) {
    throw new Error("API helpers accept relative backend paths only.");
  }
  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  return `${API_BASE_URL}${normalizedPath}`;
}

async function parseResponse<T>(response: Response): Promise<T> {
  if (response.status === 204) {
    return undefined as T;
  }

  const contentType = response.headers.get("content-type") ?? "";
  const isJson = contentType.includes("application/json");
  let payload: unknown = null;

  try {
    payload = isJson ? await response.json() : await response.text();
  } catch {
    payload = null;
  }

  if (!response.ok) {
    throw new ApiError(response.status, extractErrorMessage(payload, response.status), payload);
  }

  return payload as T;
}

export interface ApiRequestOptions {
  method?: "GET" | "POST" | "PATCH" | "PUT" | "DELETE";
  body?: unknown;
  headers?: HeadersInit;
  /** Attach Bearer JWT from sessionStorage (or explicit `token`). Defaults to true. */
  auth?: boolean;
  /** Explicit Bearer token override (useful right after login/signup before state commits). */
  token?: string | null;
  /** Set to "include" only for routes that issue or clear the HttpOnly web_session cookie. */
  credentials?: RequestCredentials;
  signal?: AbortSignal;
}

export async function apiRequest<T>(
  path: string,
  options: ApiRequestOptions = {},
): Promise<T> {
  const {
    method = "GET",
    body,
    headers: customHeaders,
    auth = true,
    token,
    credentials = "same-origin",
    signal,
  } = options;

  const headers = new Headers(customHeaders);
  headers.set("Accept", "application/json");

  if (body !== undefined && !(body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  if (auth) {
    const bearer = token !== undefined ? token : getAccessToken();
    if (bearer) {
      headers.set("Authorization", `Bearer ${bearer}`);
    }
  }

  let response: Response;
  try {
    response = await fetch(buildUrl(path), {
      method,
      headers,
      body:
        body === undefined
          ? undefined
          : body instanceof FormData
            ? body
            : JSON.stringify(body),
      credentials,
      signal,
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw err;
    }
    throw new ApiError(
      0,
      `Unable to reach the Twiggy Genie backend at ${API_BASE_URL}. Please ensure the API server is running.`,
    );
  }

  return parseResponse<T>(response);
}

export interface CookieOnlyRequestOptions {
  method?: "GET" | "POST" | "PATCH" | "DELETE";
  body?: unknown;
  headers?: HeadersInit;
  signal?: AbortSignal;
}

/**
 * Send a request authenticated strictly by the browser's HttpOnly `twiggy_web_session` cookie.
 * Never reads the access JWT and rejects any attempt to supply an `Authorization` header.
 */
export async function cookieOnlyRequest<T>(
  path: string,
  options: CookieOnlyRequestOptions = {},
): Promise<T> {
  const { method = "GET", body, headers: customHeaders, signal } = options;

  const headers = new Headers(customHeaders);
  if (headers.has("Authorization")) {
    throw new Error(
      "cookieOnlyRequest forbids Authorization headers; cookie-authenticated endpoints reject Bearer tokens.",
    );
  }
  headers.set("Accept", "application/json");

  if (body !== undefined && !(body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  let response: Response;
  try {
    response = await fetch(buildUrl(path), {
      method,
      headers,
      body:
        body === undefined
          ? undefined
          : body instanceof FormData
            ? body
            : JSON.stringify(body),
      credentials: "include",
      signal,
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw err;
    }
    throw new ApiError(
      0,
      `Unable to reach the Twiggy Genie backend at ${API_BASE_URL}. Please ensure the API server is running.`,
    );
  }

  return parseResponse<T>(response);
}
