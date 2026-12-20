"use client";

import React from "react";
import { Badge, type Tone } from "../ui";
import type { Transaction } from "@/lib/admin/client";

const STATUS: Record<string, { tone: Tone; label: string; hint: string }> = {
  completed: { tone: "good", label: "Completed", hint: "Verified and fulfilled" },
  pending: {
    tone: "warn",
    label: "Pending",
    hint: "Claimed but not finished. A buyer's verification timed out or is still running.",
  },
  voided: { tone: "bad", label: "Removed", hint: "Removed by an admin. The reference stays reserved." },
};

export function StatusBadge({ status }: { status: string }) {
  const entry = STATUS[status] ?? { tone: "neutral" as Tone, label: status, hint: "" };
  return (
    <Badge tone={entry.tone} title={entry.hint}>
      {entry.label}
    </Badge>
  );
}

export function SourceBadge({ source }: { source: string }) {
  return source === "manual" ? (
    <Badge tone="accent" title="Added by an admin, not verified by the payment flow">
      Manual
    </Badge>
  ) : (
    <Badge>Auto</Badge>
  );
}

/** Where a row's money is counted. Only completed payments are revenue. */
export const countsAsRevenue = (tx: Pick<Transaction, "status">) => tx.status === "completed";

/**
 * The payment methods the website offers, plus a catch-all. These are the only values
 * the API accepts for a manual entry, and the groups the overview reports under.
 */
export const PAYMENT_METHODS = [
  { value: "TRX", label: "USDT (TRON)" },
  { value: "LTC", label: "Litecoin" },
  { value: "BINANCE_PAY", label: "Binance Pay" },
  { value: "REDEEM", label: "Gift card" },
  { value: "OTHER", label: "Other" },
] as const;

export type PaymentMethod = (typeof PAYMENT_METHODS)[number]["value"];

export const methodLabel = (value: string) => PAYMENT_METHODS.find((m) => m.value === value)?.label ?? value;
