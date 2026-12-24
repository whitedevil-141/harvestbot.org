"use client";

import React, { useState } from "react";
import { resellers, type PayoutMethod, type ResellerDetail, type ResellerPayout } from "@/lib/admin/client";
import {
  Alert,
  Button,
  EmptyState,
  Input,
  Mono,
  Row,
  Rows,
  Select,
  Textarea,
  formatMoney,
  formatTimestamp,
  useToast,
} from "../ui";
import { ActionModal, CopyLine, PAYOUT_METHODS, PayoutBadge, methodLabel } from "./parts";

/** Payout requests with the actions that close them. Used by the tab and the drawer. */
export function PayoutList({
  payouts,
  showReseller = true,
  onChanged,
}: {
  payouts: ResellerPayout[];
  showReseller?: boolean;
  onChanged: () => void;
}) {
  const toast = useToast();
  const [acting, setActing] = useState<{ payout: ResellerPayout; action: "pay" | "reject" } | null>(null);

  const done = (message: string) => {
    setActing(null);
    toast.success(message);
    onChanged();
  };

  if (payouts.length === 0) return <EmptyState title="No payouts here." />;

  return (
    <>
      <Rows>
        {payouts.map((payout) => (
          <Row key={payout.id} className="flex-col sm:flex-row sm:items-center">
            <div className="min-w-0 flex-1 space-y-1">
              <p className="flex flex-wrap items-center gap-2 text-[13px] text-adm-text">
                <span className="adm-nums font-semibold">{formatMoney(payout.amount)}</span>
                {showReseller && <span>{payout.reseller_name}</span>}
                <PayoutBadge status={payout.status} />
              </p>
              <p className="text-xs text-adm-mute">
                {methodLabel(payout.method)} · <Mono className="break-all">{payout.address}</Mono>
              </p>
              <p className="text-xs text-adm-mute">
                Requested {formatTimestamp(payout.requested_at)}
                {payout.requested_by && ` by ${payout.requested_by}`}
                {payout.resolved_at && ` · ${payout.status} ${formatTimestamp(payout.resolved_at)}`}
              </p>
              {payout.tx_reference && (
                <p className="text-xs text-adm-mute">
                  Reference <Mono className="break-all">{payout.tx_reference}</Mono>
                </p>
              )}
              {payout.note && <p className="text-xs text-adm-mute">Reason: {payout.note}</p>}
              {payout.address_changed && (
                <p className="text-xs text-adm-warn">
                  Different address from their last payout. Check with them on Discord before sending.
                </p>
              )}
            </div>
            {payout.status === "requested" && (
              <div className="flex shrink-0 gap-2">
                <Button size="sm" variant="danger" onClick={() => setActing({ payout, action: "reject" })}>
                  Reject
                </Button>
                <Button size="sm" variant="primary" onClick={() => setActing({ payout, action: "pay" })}>
                  Pay
                </Button>
              </div>
            )}
          </Row>
        ))}
      </Rows>
      {acting?.action === "pay" && (
        <PayModal payout={acting.payout} onClose={() => setActing(null)} onDone={() => done("Payout marked as paid.")} />
      )}
      {acting?.action === "reject" && (
        <RejectModal
          payout={acting.payout}
          onClose={() => setActing(null)}
          onDone={() => done("Payout rejected. The amount is back in their balance.")}
        />
      )}
    </>
  );
}

function PayModal({ payout, onClose, onDone }: { payout: ResellerPayout; onClose: () => void; onDone: () => void }) {
  const [reference, setReference] = useState("");
  return (
    <ActionModal
      title={`Pay ${payout.reseller_name}`}
      confirmLabel="Mark as paid"
      valid={reference.trim().length >= 3}
      run={() => resellers.markPaid(payout.id, reference.trim())}
      onDone={onDone}
      onClose={onClose}
    >
      <p className="text-[13px] leading-relaxed text-adm-dim">
        Send <strong className="text-adm-text">{formatMoney(payout.amount)}</strong>{" "}
        {payout.method === "LTC" ? "worth of Litecoin" : "in USDT"} from your own wallet, then paste the transaction
        reference here. This page does not send crypto for you.
      </p>
      {payout.address_changed && (
        <Alert tone="warn">This address is different from their last payout. Check with them before sending.</Alert>
      )}
      <CopyLine label={PAYOUT_METHODS.find((m) => m.value === payout.method)!.field} value={payout.address} />
      <Input
        label="Transaction hash or Binance order ID"
        hint="The reseller sees this as proof of payment."
        value={reference}
        maxLength={128}
        onChange={(event) => setReference(event.target.value)}
        required
      />
    </ActionModal>
  );
}

function RejectModal({ payout, onClose, onDone }: { payout: ResellerPayout; onClose: () => void; onDone: () => void }) {
  const [reason, setReason] = useState("");
  return (
    <ActionModal
      title={`Reject ${formatMoney(payout.amount)} for ${payout.reseller_name}`}
      confirmLabel="Reject payout"
      danger
      valid={reason.trim().length >= 3}
      run={() => resellers.rejectPayout(payout.id, reason.trim())}
      onDone={onDone}
      onClose={onClose}
    >
      <p className="text-[13px] leading-relaxed text-adm-dim">
        The amount goes back to their balance and they can request again.
      </p>
      <Textarea
        label="Reason"
        hint="The reseller sees this."
        mono={false}
        rows={2}
        maxLength={500}
        value={reason}
        onChange={(event) => setReason(event.target.value)}
        autoFocus
        required
      />
    </ActionModal>
  );
}

/** Open a payout for a reseller who asked some other way. */
export function OpenPayoutModal({
  detail,
  onClose,
  onDone,
}: {
  detail: ResellerDetail;
  onClose: () => void;
  onDone: () => void;
}) {
  const [method, setMethod] = useState<PayoutMethod>(detail.payout_method ?? "TRX");
  const [address, setAddress] = useState(detail.payout_address ?? "");
  const info = PAYOUT_METHODS.find((item) => item.value === method)!;
  return (
    <ActionModal
      title={`Payout for ${detail.reseller.name}`}
      confirmLabel="Open payout"
      valid={address.trim().length > 0}
      run={() => resellers.openPayout(detail.reseller.id, method, address.trim())}
      onDone={onDone}
      onClose={onClose}
    >
      <p className="text-[13px] leading-relaxed text-adm-dim">
        Reserves the full balance of{" "}
        <strong className="text-adm-text">{formatMoney(detail.reseller.stats.balance)}</strong>. You then send it and
        mark it as paid.
      </p>
      <Select
        label="Pay with"
        value={method}
        onChange={(event) => {
          setMethod(event.target.value as PayoutMethod);
          setAddress("");
        }}
        options={PAYOUT_METHODS.map(({ value, label }) => ({ value, label }))}
      />
      <Input
        label={info.field}
        placeholder={info.placeholder}
        value={address}
        maxLength={128}
        onChange={(event) => setAddress(event.target.value)}
        required
      />
    </ActionModal>
  );
}
