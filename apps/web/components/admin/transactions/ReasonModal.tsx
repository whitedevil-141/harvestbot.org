"use client";

import React, { useState } from "react";
import { ApiError } from "@/lib/api";
import { transactions, type Transaction } from "@/lib/admin/client";
import { Alert, Button, Input, Mono, Modal, Textarea, formatMoney } from "../ui";

/**
 * Removing (voiding) and restoring share one dialog: both need a recorded reason,
 * and removal also needs the operator to type the reference to confirm.
 */
export function ReasonModal({
  mode,
  tx,
  onClose,
  onDone,
}: {
  mode: "remove" | "restore";
  tx: Transaction;
  onClose: () => void;
  onDone: (tx: Transaction) => void;
}) {
  const [reason, setReason] = useState("");
  const [typed, setTyped] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const removing = mode === "remove";
  const confirmed = !removing || typed.trim() === tx.reference_id;
  const valid = reason.trim().length >= 3 && confirmed;

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!valid) return;
    setPending(true);
    setError(null);
    try {
      const updated = removing
        ? await transactions.remove(tx.id, reason.trim())
        : await transactions.restore(tx.id, reason.trim());
      onDone(updated);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not reach the API.");
      setPending(false);
    }
  };

  return (
    <Modal
      title={removing ? "Remove transaction" : "Restore transaction"}
      onClose={onClose}
      footer={
        <>
          <Button className="flex-1" onClick={onClose} disabled={pending}>
            Cancel
          </Button>
          <Button
            className="flex-1"
            variant={removing ? "danger" : "primary"}
            loading={pending}
            disabled={!valid}
            type="submit"
            form="reason-form"
          >
            {removing ? "Remove" : "Restore"}
          </Button>
        </>
      }
    >
      <form id="reason-form" onSubmit={submit} className="space-y-4">
        <div className="rounded-xl border border-adm-line bg-adm-bg p-3 text-[13px]">
          <p className="adm-nums font-medium text-adm-text">
            {formatMoney(tx.amount)} {tx.coin}
          </p>
          <Mono className="break-all">{tx.reference_id}</Mono>
        </div>

        {removing ? (
          <Alert tone="warn">
            The row stays in the database, marked as removed, and stops counting as revenue. Its reference stays
            reserved, so the same payment cannot be submitted again to claim a second license. You can restore it
            later.
            <strong className="mt-2 block font-semibold">
              This only changes the record. It does not revoke the buyer&apos;s license key or their Discord role;
              do that separately if needed.
            </strong>
          </Alert>
        ) : (
          <Alert tone="accent">The payment counts as revenue again and appears in the default list.</Alert>
        )}

        <Textarea
          label="Reason"
          hint="Recorded in the audit log."
          rows={2}
          value={reason}
          onChange={(event) => setReason(event.target.value)}
          autoFocus
          required
        />

        {removing && (
          <Input
            label="Type the reference to confirm"
            placeholder={tx.reference_id}
            value={typed}
            onChange={(event) => setTyped(event.target.value)}
            autoComplete="off"
            spellCheck={false}
          />
        )}
        {error && <Alert>{error}</Alert>}
      </form>
    </Modal>
  );
}
