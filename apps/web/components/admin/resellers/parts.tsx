"use client";

import React, { useId, useState } from "react";
import { ApiError } from "@/lib/api";
import type { PayoutMethod, PayoutStatus } from "@/lib/admin/client";
import { Alert, Badge, Button, CopyButton, Modal, type Tone } from "../ui";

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
export function CopyLine({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <p className="mb-1.5 text-xs font-medium text-adm-dim">{label}</p>
      <div className="flex items-center gap-1 rounded-xl border border-adm-line bg-adm-bg py-0.5 pl-3 pr-1">
        <span className="min-w-0 flex-1 break-all py-1.5 font-mono text-xs text-adm-text">{value}</span>
        <CopyButton value={value} label={`Copy ${label.toLowerCase()}`} />
      </div>
    </div>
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
