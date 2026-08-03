"use client";

import { create } from "zustand";
import { persist } from "zustand/middleware";

interface AuthState {
  username: string | null;
  password: string | null; // base64-encoded
  setCredentials: (username: string, password: string) => void;
  clear: () => void;
}

export const useAuthStore = create<AuthState>()(
  persist(
    (set) => ({
      username: null,
      password: null,
      setCredentials: (username, password) => {
        const encoded = typeof window !== "undefined" ? window.btoa(`${username}:${password}`) : "";
        set({ username, password: encoded });
      },
      clear: () => set({ username: null, password: null }),
    }),
    {
      name: "mrg-auth",
    },
  ),
);

export function getApiUrl(): string {
  return process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
}

export function getAuthHeader(): Record<string, string> {
  const { username, password } = useAuthStore.getState();
  if (!username || !password) return {};
  return { Authorization: `Basic ${password}` };
}
