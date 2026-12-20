"use client";

import React, { useEffect, useState } from "react";
import QRCode from "qrcode";
import { ApiError } from "@/lib/api";
import { auth, type TotpSetup } from "@/lib/admin/client";
import { Alert, Badge, Button, CopyButton, Input, Mono, Panel, useToast } from "../ui";
import { useAdminSession } from "../session";

/**
 * TOTP enrolment. The QR is drawn in the browser from the otpauth URI, so the
 * secret never goes to a third-party QR service.
 */
export function TwoFactorPanel() {
  const { user, refresh } = useAdminSession();
  const toast = useToast();
  const enabled = Boolean(user?.totp_enabled);

  const [setup, setSetup] = useState<TotpSetup | null>(null);
  const [qr, setQr] = useState<string | null>(null);
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [disabling, setDisabling] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!setup) return;
    let cancelled = false;
    QRCode.toDataURL(setup.otpauth_uri, { margin: 1, width: 192 })
      .then((url) => !cancelled && setQr(url))
      .catch(() => !cancelled && setQr(null));
    return () => {
      cancelled = true;
    };
  }, [setup]);

  const run = async (action: () => Promise<void>) => {
    setPending(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not reach the API.");
    } finally {
      setPending(false);
    }
  };

  const reset = () => {
    setSetup(null);
    setQr(null);
    setCode("");
    setPassword("");
    setDisabling(false);
    setError(null);
  };

  return (
    <Panel
      title="Two-factor authentication"
      description="A code from an authenticator app is required at sign-in."
      actions={<Badge tone={enabled ? "good" : "neutral"}>{enabled ? "On" : "Off"}</Badge>}
    >
      {!enabled && !setup && (
        <Button
          variant="primary"
          loading={pending}
          onClick={() => run(async () => setSetup(await auth.totpSetup()))}
        >
          Set up two-factor
        </Button>
      )}

      {!enabled && setup && (
        <form
          className="space-y-4"
          onSubmit={(event) => {
            event.preventDefault();
            void run(async () => {
              await auth.totpEnable(code);
              toast.success("Two-factor is on.");
              reset();
              await refresh();
            });
          }}
        >
          <p className="text-[13px] text-adm-dim">
            Scan this with an authenticator app (1Password, Authy, Google Authenticator), then enter the 6-digit code it
            shows.
          </p>
          <div className="flex flex-col items-start gap-4 sm:flex-row">
            {qr ? (
              // eslint-disable-next-line @next/next/no-img-element
              <img src={qr} alt="Authenticator QR code" width={160} height={160} className="rounded-xl bg-white p-1.5" />
            ) : (
              <div className="h-40 w-40 animate-pulse rounded-xl bg-adm-surface-2" />
            )}
            <div className="min-w-0 space-y-1.5">
              <p className="text-xs text-adm-mute">Can&apos;t scan? Enter this key by hand:</p>
              <div className="flex items-center gap-2">
                <Mono className="break-all">{setup.secret}</Mono>
                <CopyButton value={setup.secret} />
              </div>
            </div>
          </div>
          <Input
            label="Code"
            inputMode="numeric"
            autoComplete="one-time-code"
            maxLength={8}
            placeholder="123456"
            value={code}
            onChange={(event) => setCode(event.target.value.replace(/\s/g, ""))}
          />
          {error && <Alert>{error}</Alert>}
          <div className="flex gap-2">
            <Button type="submit" variant="primary" loading={pending} disabled={code.length < 6}>
              Turn on
            </Button>
            <Button onClick={reset} disabled={pending}>
              Cancel
            </Button>
          </div>
        </form>
      )}

      {enabled && !disabling && (
        <Button variant="danger" onClick={() => setDisabling(true)}>
          Turn off two-factor
        </Button>
      )}

      {enabled && disabling && (
        <form
          className="space-y-3"
          onSubmit={(event) => {
            event.preventDefault();
            void run(async () => {
              await auth.totpDisable(password, code);
              toast.success("Two-factor is off.");
              reset();
              await refresh();
            });
          }}
        >
          <Input
            label="Password"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
          />
          <Input
            label="Current code"
            inputMode="numeric"
            autoComplete="one-time-code"
            maxLength={8}
            value={code}
            onChange={(event) => setCode(event.target.value.replace(/\s/g, ""))}
          />
          {error && <Alert>{error}</Alert>}
          <div className="flex gap-2">
            <Button type="submit" variant="danger" loading={pending} disabled={!password || code.length < 6}>
              Turn off
            </Button>
            <Button onClick={reset} disabled={pending}>
              Cancel
            </Button>
          </div>
        </form>
      )}
    </Panel>
  );
}
