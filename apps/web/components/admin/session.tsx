"use client";

import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { ApiError } from "@/lib/api";
import { auth, onSessionLost, type AdminUser } from "@/lib/admin/client";

export type SessionStatus = "loading" | "in" | "out";

type LoginResult = { ok: true } | { ok: false; needsCode?: boolean; message: string };

type SessionValue = {
  status: SessionStatus;
  user: AdminUser | null;
  /** Why the operator was signed out, shown once on the login card. */
  notice: string | null;
  login: (input: { email: string; password: string; totpCode?: string }) => Promise<LoginResult>;
  logout: () => Promise<void>;
  /** Re-read /me, e.g. after enabling 2FA changes `user.totp_enabled`. */
  refresh: () => Promise<void>;
};

const SessionContext = createContext<SessionValue | null>(null);

const describeLoginError = (err: unknown): LoginResult => {
  if (err instanceof ApiError) {
    if (err.status === 401 && err.message === "totp_required") {
      return { ok: false, needsCode: true, message: "Enter the 6-digit code from your authenticator app." };
    }
    if (err.status === 429) {
      const wait = err.retryAfter ? ` Try again in ${Math.ceil(err.retryAfter / 60)} min.` : "";
      return { ok: false, message: `Too many failed attempts.${wait}` };
    }
    if (err.status === 401) return { ok: false, message: "Incorrect email, password or code." };
    if (err.status === 403) return { ok: false, message: "This site is not allowed to sign in to the admin API." };
    return { ok: false, message: err.message };
  }
  return { ok: false, message: "Could not reach the admin API. Is the backend running?" };
};

/**
 * One session for the whole admin tree. Booted from GET /auth/me, which always
 * answers 200, so a signed-out visit is a normal state rather than an error.
 */
export function AdminSessionProvider({ children }: { children: React.ReactNode }) {
  const [status, setStatus] = useState<SessionStatus>("loading");
  const [user, setUser] = useState<AdminUser | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const apply = useCallback((me: Awaited<ReturnType<typeof auth.me>>) => {
    setUser(me.authenticated ? (me.user ?? null) : null);
    setStatus(me.authenticated ? "in" : "out");
  }, []);

  const refresh = useCallback(async () => {
    try {
      apply(await auth.me());
    } catch {
      setUser(null);
      setStatus("out");
    }
  }, [apply]);

  useEffect(() => {
    // Deferred a tick: the first state update would otherwise run synchronously
    // inside the effect body.
    const id = window.setTimeout(() => void refresh(), 0);
    return () => window.clearTimeout(id);
  }, [refresh]);

  useEffect(
    () =>
      onSessionLost(() => {
        setUser(null);
        setStatus("out");
        setNotice("Your session ended. Sign in again to continue.");
      }),
    [],
  );

  const login = useCallback<SessionValue["login"]>(
    async ({ email, password, totpCode }) => {
      try {
        const me = await auth.login({ email, password, ...(totpCode ? { totp_code: totpCode } : {}) });
        setNotice(null);
        apply(me);
        return { ok: true };
      } catch (err) {
        return describeLoginError(err);
      }
    },
    [apply],
  );

  const logout = useCallback(async () => {
    try {
      await auth.logout();
    } catch {
      /* the cookie is cleared server side when it can be; either way we are out */
    }
    setUser(null);
    setNotice(null);
    setStatus("out");
  }, []);

  const value = useMemo(
    () => ({ status, user, notice, login, logout, refresh }),
    [status, user, notice, login, logout, refresh],
  );
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useAdminSession() {
  const value = useContext(SessionContext);
  if (!value) throw new Error("useAdminSession must be used inside <AdminSessionProvider>");
  return value;
}
