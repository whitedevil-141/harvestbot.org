"use client";

import React, { useState } from "react";
import { ApiError } from "@/lib/api";
import { transactions, type Transaction } from "@/lib/admin/client";
import { Alert, Button, Input, Modal, Select, Textarea } from "../ui";
import { NETWORK_SUGGESTIONS } from "./parts";

const COINS = [
  { value: "USDT", label: "USDT" },
  { value: "LTC", label: "LTC" },
];

/**
 * Record a payment that happened outside the automatic flow (a bank transfer, a
 * PayPal payment, a gift). The reference is the idempotency key: adding one that
 * already exists, including a removed one, is refused rather than duplicated.
 */
export function AddTransactionModal({
  onClose,
  onAdded,
}: {
  onClose: () => void;
  onAdded: (tx: Transaction) => void;
}) {
  const [reference, setReference] = useState("");
  const [amount, setAmount] = useState("");
  const [coin, setCoin] = useState("USDT");
  const [network, setNetwork] = useState("OTHER");
  const [key, setKey] = useState("");
  const [note, setNote] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const amountNumber = Number(amount);
  const valid = reference.trim().length > 0 && amountNumber > 0 && network.trim().length > 0;

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!valid) return;
    setPending(true);
    setError(null);
    try {
      const tx = await transactions.add({
        reference_id: reference.trim(),
        amount: amount.trim(),
        coin: coin as "USDT" | "LTC",
        network: network.trim(),
        key: key.trim() || null,
        note: note.trim() || null,
      });
      onAdded(tx);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not reach the API.");
      setPending(false);
    }
  };

  return (
    <Modal
      title="Add manual transaction"
      onClose={onClose}
      footer={
        <>
          <Button className="flex-1" onClick={onClose} disabled={pending}>
            Cancel
          </Button>
          <Button className="flex-1" variant="primary" loading={pending} disabled={!valid} type="submit" form="add-tx-form">
            Add transaction
          </Button>
        </>
      }
    >
      <form id="add-tx-form" onSubmit={submit} className="space-y-3">
        <Input
          label="Reference"
          hint="A unique id for this payment: a transaction hash, order id or invoice number. It cannot be reused."
          value={reference}
          onChange={(event) => setReference(event.target.value)}
          autoFocus
          required
        />
        <div className="grid grid-cols-2 gap-3">
          <Input
            label="Amount (USD)"
            inputMode="decimal"
            placeholder="6"
            value={amount}
            onChange={(event) => setAmount(event.target.value.replace(/[^0-9.]/g, ""))}
            required
          />
          <Select label="Coin" value={coin} onChange={(event) => setCoin(event.target.value)} options={COINS} />
        </div>
        <Input
          label="Payment method"
          list="network-suggestions"
          value={network}
          onChange={(event) => setNetwork(event.target.value)}
          required
        />
        <datalist id="network-suggestions">
          {NETWORK_SUGGESTIONS.map((name) => (
            <option key={name} value={name} />
          ))}
        </datalist>
        <Input
          label="License key"
          hint="Optional. Leave blank if you issued it separately."
          value={key}
          onChange={(event) => setKey(event.target.value)}
          autoComplete="off"
        />
        <Textarea
          label="Note"
          hint="Why this was added by hand. Shown in the audit log."
          rows={2}
          value={note}
          onChange={(event) => setNote(event.target.value)}
        />
        {error && <Alert>{error}</Alert>}
      </form>
    </Modal>
  );
}
