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

export const NETWORK_SUGGESTIONS = ["TRX", "LTC", "BINANCE_PAY", "REDEEM", "PAYPAL", "OTHER"];
