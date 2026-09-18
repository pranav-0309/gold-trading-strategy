/**
 * Real auth client (Phase 6).
 *
 * - `POST /auth/login` takes `{username, password}` and returns
 *   `{token, expiresAt}` (camelCase).
 * - Token + expiry persist in localStorage under `xau-token` /
 *   `xau-token-expires-at`, alongside the existing `xau-session` / `xau-theme`
 *   keys (which stay owned by the app store).
 * - No refresh endpoint exists: an expired token means re-login
 *   (`isAuthenticated()` already reports false; the next 401 also clears).
 */

import type { LoginRequest, LoginResponse } from '../contract';
import { onUnauthorized, setTokenProvider, apiRequest } from './client';

const TOKEN_KEY = 'xau-token';
const EXPIRES_AT_KEY = 'xau-token-expires-at';

export interface StoredAuth {
  token: string;
  /** Unix ms — when the token expires. */
  expiresAt: number;
}

/** Read persisted auth, or null when absent/malformed. No expiry check. */
export function loadAuth(): StoredAuth | null {
  try {
    const token = localStorage.getItem(TOKEN_KEY);
    const raw = localStorage.getItem(EXPIRES_AT_KEY);
    if (!token || !raw) return null;
    const expiresAt = Number(raw);
    if (!Number.isFinite(expiresAt)) return null;
    return { token, expiresAt };
  } catch {
    return null;
  }
}

export function saveAuth(token: string, expiresAt: number): void {
  try {
    localStorage.setItem(TOKEN_KEY, token);
    localStorage.setItem(EXPIRES_AT_KEY, String(expiresAt));
  } catch {
    // localStorage unavailable — auth applies for this session only.
  }
}

export function clearAuth(): void {
  try {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(EXPIRES_AT_KEY);
  } catch {
    // ignore
  }
}

/** True when no token is stored or the stored expiry has passed. */
export function isExpired(now: number = Date.now()): boolean {
  const stored = loadAuth();
  return stored === null || stored.expiresAt <= now;
}

/** The bearer token to send, or null when missing/expired. */
export function getToken(): string | null {
  const stored = loadAuth();
  if (!stored || stored.expiresAt <= Date.now()) return null;
  return stored.token;
}

/** True when a non-expired token is stored. */
export function isAuthenticated(): boolean {
  return getToken() !== null;
}

/** Log in, persist token + expiry, and return the server response as-is. */
export async function login(req: LoginRequest): Promise<LoginResponse> {
  const res = await apiRequest<LoginResponse>('/auth/login', {
    method: 'POST',
    body: req,
    auth: false,
  });
  saveAuth(res.token, res.expiresAt);
  return res;
}

// Wire the client: bearer source + self-clear on 401 (stores add logout via
// onUnauthorized themselves). Runs once on import; no store imports here.
setTokenProvider(getToken);
onUnauthorized(clearAuth);
