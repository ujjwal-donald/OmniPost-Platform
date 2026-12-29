/**
 * API client.
 *
 * Security model (matches the backend, see backend/app/api/v1/auth.py):
 * - ACCESS token: short-lived JWT, kept in memory only (never localStorage).
 * - REFRESH token: HttpOnly cookie on /api/v1/auth — JavaScript never sees it.
 * - CSRF: /auth/refresh and /auth/logout need the readable csrf_token cookie
 *   echoed in the X-CSRF-Token header (double-submit).
 * - Refresh tokens ROTATE: a second concurrent /refresh would present an
 *   already-revoked token and log the user out. So refresh is single-flight:
 *   every request that hits 401 at the same moment awaits the SAME promise.
 */
import type { components } from "./api-schema";

export type Schemas = components["schemas"];
export type User = Schemas["UserResponse"];
export type Workspace = Schemas["WorkspaceResponse"];
export type Brand = Schemas["BrandResponse"];
export type Post = Schemas["PostResponse"];
export type PostList = Schemas["PostListResponse"];
export type SocialAccount = Schemas["SocialAccountResponse"];
export type UsageSummary = Schemas["UsageSummaryResponse"];

const API_BASE = "/api/v1";
const CSRF_COOKIE = "csrf_token";
const CSRF_HEADER = "X-CSRF-Token";

// ── Access token (memory only) ──────────────────────────────────────────
let accessToken: string | null = null;
const listeners = new Set<(signedIn: boolean) => void>();

export function setAccessToken(token: string | null): void {
  accessToken = token;
  listeners.forEach((fn) => fn(token !== null));
}

/** Notified when the session ends (refresh failed) or starts. */
export function onSessionChange(fn: (signedIn: boolean) => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

// ── Errors ──────────────────────────────────────────────────────────────
export class ApiError extends Error {
  readonly status: number;
  readonly detail: unknown;
  /** A machine-readable reason, where the API gives one. */
  readonly code: string | null;

  constructor(status: number, detail: unknown, code: string | null = null) {
    super(humanMessage(status, detail));
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.code = code;
  }
}

/** FastAPI returns `detail` as a string, or a list of field errors on 422. */
function humanMessage(status: number, detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && detail.length > 0) {
    return detail
      .map((d: { loc?: unknown[]; msg?: string }) => {
        const field = Array.isArray(d.loc) ? d.loc[d.loc.length - 1] : undefined;
        const msg = (d.msg ?? "is invalid").replace(/^Value error, /, "");
        return field && field !== "body" ? `${String(field)}: ${msg}` : msg;
      })
      .join(" · ");
  }
  if (status === 0) return "Can’t reach the server. Check your connection and try again.";
  if (status === 429) return "Too many attempts. Please wait a little and try again.";
  if (status >= 500) return "Something went wrong on our side. Please try again.";
  return "The request could not be completed.";
}

function readCookie(name: string): string | null {
  const match = document.cookie.split("; ").find((c) => c.startsWith(`${name}=`));
  return match ? decodeURIComponent(match.slice(name.length + 1)) : null;
}

// ── Low-level request ──────────────────────────────────────────────────
type RequestOptions = {
  method?: "GET" | "POST" | "PATCH" | "PUT" | "DELETE";
  body?: unknown;
  query?: Record<string, string | number | boolean | undefined | null>;
  /** Send the CSRF header (cookie-authenticated auth endpoints). */
  csrf?: boolean;
  /** Internal: don't try to refresh on 401 (auth endpoints themselves). */
  noRefresh?: boolean;
  signal?: AbortSignal;
};

async function rawRequest(path: string, opts: RequestOptions): Promise<Response> {
  const url = new URL(API_BASE + path, window.location.origin);
  for (const [k, v] of Object.entries(opts.query ?? {})) {
    if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, String(v));
  }

  const headers: Record<string, string> = { Accept: "application/json" };
  const isForm = opts.body instanceof FormData;
  if (opts.body !== undefined && !isForm) headers["Content-Type"] = "application/json";
  if (accessToken) headers.Authorization = `Bearer ${accessToken}`;
  if (opts.csrf) {
    const csrf = readCookie(CSRF_COOKIE);
    if (csrf) headers[CSRF_HEADER] = csrf;
  }

  try {
    return await fetch(url, {
      method: opts.method ?? "GET",
      headers,
      body: opts.body === undefined ? undefined : isForm ? (opts.body as FormData) : JSON.stringify(opts.body),
      credentials: "same-origin",
      signal: opts.signal,
    });
  } catch (err) {
    if ((err as Error).name === "AbortError") throw err;
    throw new ApiError(0, null);
  }
}

// ── Plan restrictions ──────────────────────────────────────────────────
const planListeners = new Set<() => void>();

/**
 * Called whenever the API refuses something because of the workspace's plan
 * (403 with X-Plan-Restriction): the plan, a feature switch or a limit may
 * have changed since the app last read it. Returns an unsubscribe function.
 */
export function onPlanRestriction(listener: () => void): () => void {
  planListeners.add(listener);
  return () => planListeners.delete(listener);
}

async function parse<T>(res: Response): Promise<T> {
  const text = await res.text();
  const data = text ? JSON.parse(text) : null;
  if (!res.ok) {
    if (res.status === 403 && res.headers.get("X-Plan-Restriction")) planListeners.forEach((listener) => listener());
    throw new ApiError(res.status, data?.detail ?? null, typeof data?.code === "string" ? data.code : null);
  }
  return data as T;
}

// ── Single-flight refresh ──────────────────────────────────────────────
let refreshing: Promise<boolean> | null = null;

/** One refresh at a time across ALL open tabs. The refresh cookie is
 * single-use and shared by every tab: two tabs refreshing together would
 * send the same cookie, and the second would be refused. With the lock the
 * second tab waits, then sends the new cookie the first tab received. */
function acrossTabs<T>(fn: () => Promise<T>): Promise<T> {
  const locks = typeof navigator !== "undefined" ? navigator.locks : undefined;
  return locks ? locks.request("omnipost-auth-refresh", fn) : fn();
}

/** Read an answer nobody needs to the end. Until then the browser keeps its connection open. */
const drain = (res: Response) => res.text().catch(() => "");

const postRefresh = () => rawRequest("/auth/refresh", { method: "POST", csrf: true, noRefresh: true });

/** Exchange the refresh cookie for a new access token. Never throws. */
export function refreshSession(): Promise<boolean> {
  if (!refreshing) {
    refreshing = (async () => {
      try {
        let res = await acrossTabs(postRefresh);
        if (res.status === 401) {
          // Browsers without the lock (or a tab that raced in just before it):
          // another tab may have just rotated the cookie. One retry picks up
          // the new one; a truly expired session gets 401 again.
          await drain(res);
          await new Promise((r) => setTimeout(r, 400));
          res = await acrossTabs(postRefresh);
        }
        if (!res.ok) {
          await drain(res);
          setAccessToken(null);
          return false;
        }
        const data = (await res.json()) as Schemas["AccessTokenResponse"];
        setAccessToken(data.access_token);
        return true;
      } catch {
        setAccessToken(null);
        return false;
      } finally {
        refreshing = null;
      }
    })();
  }
  return refreshing;
}

/** JSON API call with one transparent retry after a successful refresh. */
export async function api<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  let res = await rawRequest(path, opts);
  if (res.status === 401 && !opts.noRefresh && accessToken !== null) {
    if (await refreshSession()) {
      await drain(res);
      res = await rawRequest(path, opts);
    }
  }
  return parse<T>(res);
}

/** A file download (CSV and the like) with the same auth and refresh as `api`. */
export async function apiBlob(path: string, opts: RequestOptions = {}): Promise<Blob> {
  let res = await rawRequest(path, opts);
  if (res.status === 401 && !opts.noRefresh && accessToken !== null) {
    if (await refreshSession()) {
      await drain(res);
      res = await rawRequest(path, opts);
    }
  }
  if (!res.ok) {
    const text = await res.text();
    let detail: unknown = null;
    try {
      detail = text ? JSON.parse(text)?.detail ?? null : null;
    } catch {
      detail = null;
    }
    throw new ApiError(res.status, detail);
  }
  return res.blob();
}

// ── Auth endpoints ─────────────────────────────────────────────────────
export const authApi = {
  /** Platform staff: refused with code "second_step" until `code` is right too. */
  login: (email: string, password: string, code?: string) =>
    api<Schemas["AuthResponse"]>("/auth/login", { method: "POST", body: { email, password, code: code || null }, noRefresh: true }),
  register: (full_name: string, email: string, password: string, accept_terms: boolean) =>
    api<Schemas["AuthResponse"]>("/auth/register", {
      method: "POST",
      body: { full_name, email, password, accept_terms },
      noRefresh: true,
    }),
  logout: () => api<Schemas["MessageResponse"]>("/auth/logout", { method: "POST", csrf: true, noRefresh: true }),
  me: () => api<User>("/auth/me"),
  changePassword: (current_password: string, new_password: string) =>
    api<Schemas["AuthResponse"]>("/auth/change-password", { method: "POST", body: { current_password, new_password } }),
  updateMe: (body: Schemas["UserPreferencesUpdate"]) => api<User>("/auth/me", { method: "PATCH", body }),
};
