"use client";

import React, { useId, useState } from "react";
import { ApiError } from "@/lib/api";
import type { PayoutMethod, PayoutStatus, Reseller } from "@/lib/admin/client";
import { Alert, Badge, Button, CopyButton, Modal, formatNumber, type Tone } from "../ui";

export const PAYOUT_METHODS: { value: PayoutMethod; label: string; field: string; placeholder: string }[] = [
  { value: "TRX", label: "USDT (TRON / TRC20)", field: "TRON address", placeholder: "T…" },
  { value: "LTC", label: "Litecoin", field: "Litecoin address", placeholder: "ltc1… or L…" },
  { value: "BINANCE_PAY", label: "Binance Pay", field: "Binance Pay ID", placeholder: "123456789" },
];

export const methodLabel = (method: PayoutMethod) =>
  PAYOUT_METHODS.find((item) => item.value === method)?.label ?? method;

const PAYOUT_TONES: Record<PayoutStatus, Tone> = { requested: "warn", paid: "good", rejected: "neutral" };
const PAYOUT_LABELS: Record<PayoutStatus, string> = { requested: "Waiting", paid: "Paid", rejected: "Rejected" };

export function PayoutBadge({ status }: { status: PayoutStatus }) {
  return <Badge tone={PAYOUT_TONES[status]}>{PAYOUT_LABELS[status]}</Badge>;
}

/** A link or address on its own line with a copy button. */
export function CopyLine({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div>
      <p className="mb-1.5 text-xs font-medium text-adm-dim">{label}</p>
      <div className="flex items-center gap-1 rounded-xl border border-adm-line bg-adm-bg py-0.5 pl-3 pr-1">
        <span className="min-w-0 flex-1 break-all py-1.5 font-mono text-xs text-adm-text">{value}</span>
        <CopyButton value={value} label={`Copy ${label.toLowerCase()}`} />
      </div>
      {hint && <p className="adm-nums mt-1.5 text-xs text-adm-mute">{hint}</p>}
    </div>
  );
}

type Links = Pick<Reseller, "join_url" | "referral_url" | "invite_url"> & { stats?: Reseller["stats"] };

/** What a reseller shares, with click counts once there are stats to show. */
export function ShareLinks({ links: { join_url, referral_url, invite_url, stats } }: { links: Links }) {
  const clicks = (total: number, visitors: number) =>
    `${formatNumber(total)} click${total === 1 ? "" : "s"} · ${formatNumber(visitors)} unique`;
  return (
    <>
      {join_url && (
        <CopyLine
          label="Discord link"
          value={join_url}
          hint={stats && clicks(stats.clicks_discord, stats.visitors_discord)}
        />
      )}
      {referral_url && (
        <CopyLine
          label="Website link"
          value={referral_url}
          hint={stats && clicks(stats.clicks_website, stats.visitors_website)}
        />
      )}
      {invite_url && (
        <CopyLine
          label="Direct Discord invite"
          value={invite_url}
          hint="Works the same, but Discord does not report clicks on it."
        />
      )}
    </>
  );
}

/** A dialog around one API call: it stays open with the reason if the call fails. */
export function ActionModal<T>({
  title,
  confirmLabel,
  danger = false,
  valid = true,
  run,
  onDone,
  onClose,
  children,
}: {
  title: string;
  confirmLabel: string;
  danger?: boolean;
  valid?: boolean;
  run: () => Promise<T>;
  onDone: (result: T) => void;
  onClose: () => void;
  children: React.ReactNode;
}) {
  const formId = useId();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!valid || pending) return;
    setPending(true);
    setError(null);
    try {
      onDone(await run());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not reach the API.");
      setPending(false);
    }
  };

  return (
    <Modal
      title={title}
      onClose={onClose}
      footer={
        <>
          <Button className="flex-1" onClick={onClose} disabled={pending}>
            Cancel
          </Button>
          <Button
            className="flex-1"
            variant={danger ? "danger" : "primary"}
            loading={pending}
            disabled={!valid}
            type="submit"
            form={formId}
          >
            {confirmLabel}
          </Button>
        </>
      }
    >
      <form id={formId} onSubmit={submit} className="space-y-4">
        {children}
        {error && <Alert>{error}</Alert>}
      </form>
    </Modal>
  );
}
