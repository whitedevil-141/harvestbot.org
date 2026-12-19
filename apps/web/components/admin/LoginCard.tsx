"use client";

import React, { useState } from "react";
import Image from "next/image";
import { Alert, Button, Input } from "./ui";
import { useAdminSession } from "./session";

export function LoginCard() {
  const { login, notice } = useAdminSession();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [needsCode, setNeedsCode] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setPending(true);
    setError(null);
    const result = await login({ email, password, totpCode: needsCode ? code : undefined });
    setPending(false);
    if (result.ok) return; // the provider flips to the dashboard
    setPassword("");
    if (result.needsCode) {
      setNeedsCode(true);
      setError(null);
      return;
    }
    if (needsCode) setCode("");
    setError(result.message);
  };

  return (
    <div className="adm-enter relative flex min-h-dvh w-full items-center justify-center overflow-hidden bg-adm-bg px-4">
      <div className="pointer-events-none absolute inset-0 flex items-center justify-center">
        <div className="adm-glow h-[40rem] w-[40rem] rounded-full bg-adm-accent/10 blur-[120px]" />
      </div>
      <div className="relative w-full max-w-sm">
        <div className="rounded-2xl border border-adm-line bg-adm-surface/90 p-6 shadow-2xl shadow-black/50 backdrop-blur-xl">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-adm-accent-dim">
              <Image src="/logo.png" alt="" width={24} height={24} className="rounded" />
            </div>
            <div>
              <h1 className="text-sm font-semibold text-adm-text">HarvestBot admin</h1>
              <p className="text-xs text-adm-mute">Payments console</p>
            </div>
          </div>

          <form className="mt-6 space-y-3" onSubmit={submit}>
            {notice && !error && <Alert tone="warn">{notice}</Alert>}
            {needsCode ? (
              <>
                <p className="text-[13px] text-adm-dim">
                  Two-factor is on for <span className="text-adm-text">{email}</span>.
                </p>
                <Input
                  label="Authentication code"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  autoFocus
                  maxLength={8}
                  placeholder="123456"
                  value={code}
                  onChange={(event) => setCode(event.target.value.replace(/\s/g, ""))}
                  required
                />
              </>
            ) : (
              <>
                <Input
                  label="Email"
                  type="email"
                  autoComplete="username"
                  autoFocus
                  value={email}
                  onChange={(event) => setEmail(event.target.value)}
                  required
                />
                <Input
                  label="Password"
                  type="password"
                  autoComplete="current-password"
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  required
                />
              </>
            )}
            {error && <Alert>{error}</Alert>}
            <Button
              type="submit"
              variant="primary"
              loading={pending}
              disabled={needsCode ? code.length < 6 : !email || !password}
              className="w-full"
            >
              {needsCode ? "Verify" : "Sign in"}
            </Button>
            {needsCode && (
              <Button
                variant="ghost"
                className="w-full"
                onClick={() => {
                  setNeedsCode(false);
                  setCode("");
                  setError(null);
                }}
              >
                Back
              </Button>
            )}
          </form>

          <p className="mt-4 text-xs leading-relaxed text-adm-mute">
            Your session lives in a secure cookie. Nothing sensitive is kept in this browser&apos;s storage.
          </p>
        </div>
      </div>
    </div>
  );
}
