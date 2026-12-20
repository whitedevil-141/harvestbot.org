"use client";

import React from "react";
import { RotateCcw, Trash2 } from "lucide-react";
import { audit, type Transaction } from "@/lib/admin/client";
import { useAdminResource } from "@/hooks/useAdminResource";
import {
  AsyncBlock,
  Button,
  CopyButton,
  Drawer,
  KeyValueList,
  Mono,
  formatMoney,
  formatTimestamp,
} from "../ui";
import { SourceBadge, StatusBadge } from "./parts";

export function TransactionDrawer({
  tx,
  onClose,
  onRemove,
  onRestore,
}: {
  tx: Transaction;
  onClose: () => void;
  onRemove: () => void;
  onRestore: () => void;
}) {
  // What happened to this row, newest first. Reloaded whenever the row changes
  // (a remove or restore just landed).
  const history = useAdminResource(
    () => audit.list({ entity_type: "transaction", entity_id: String(tx.id), page_size: 20 }),
    [tx.id, tx.status],
  );

  const voided = tx.status === "voided";

  return (
    <Drawer
      title={
        <span className="adm-nums">
          {formatMoney(tx.amount)} {tx.coin}
        </span>
      }
      subtitle={
        <>
          <StatusBadge status={tx.status} />
          <SourceBadge source={tx.source} />
          {tx.plan && <span className="text-xs text-adm-mute">{tx.plan}</span>}
        </>
      }
      onClose={onClose}
      footer={
        voided ? (
          <Button className="w-full" onClick={onRestore}>
            <RotateCcw className="h-3.5 w-3.5" /> Restore transaction
          </Button>
        ) : (
          <Button className="w-full" variant="danger" onClick={onRemove}>
            <Trash2 className="h-3.5 w-3.5" /> Remove transaction
          </Button>
        )
      }
    >
      <KeyValueList
        items={[
          ["Reference", <Mono key="r" className="break-all">{tx.reference_id}</Mono>],
          ["Order ID", tx.order_id ? <Mono key="o" className="break-all">{tx.order_id}</Mono> : "—"],
          ["Transaction ID", tx.transaction_id ? <Mono key="t" className="break-all">{tx.transaction_id}</Mono> : "—"],
          ["Payment method", tx.network ?? "—"],
          ["Received", formatTimestamp(tx.verified_at)],
          ["Added by", tx.created_by ?? (tx.source === "auto" ? "Payment flow" : "—")],
          ["Note", tx.note ?? "—"],
        ]}
      />

      <div>
        <p className="mb-1.5 text-xs font-medium text-adm-dim">License key</p>
        {tx.key ? (
          <div className="flex items-center gap-2 rounded-xl border border-adm-line bg-adm-bg p-3">
            <Mono className="min-w-0 flex-1 break-all">{tx.key}</Mono>
            <CopyButton value={tx.key} />
          </div>
        ) : (
          <p className="text-[13px] text-adm-mute">No key was issued for this row.</p>
        )}
      </div>

      {voided && (
        <div className="rounded-xl border border-adm-bad/25 bg-adm-bad-dim p-3 text-[13px] text-adm-bad">
          <p className="font-medium">Removed {formatTimestamp(tx.voided_at)}</p>
          <p className="mt-1 text-adm-dim">
            {tx.void_reason ?? "No reason recorded."}
            {tx.voided_by ? ` — ${tx.voided_by}` : ""}
          </p>
        </div>
      )}

      <div>
        <p className="mb-2 text-xs font-medium text-adm-dim">History</p>
        <AsyncBlock
          loading={history.loading && !history.data}
          error={history.error}
          onRetry={history.refresh}
          isEmpty={history.data?.items.length === 0}
          emptyTitle="No admin actions on this row."
        >
          <ul className="space-y-2">
            {history.data?.items.map((entry) => (
              <li key={entry.id} className="rounded-xl border border-adm-line bg-adm-bg px-3 py-2.5 text-[13px]">
                <div className="flex items-center justify-between gap-3">
                  <span className="font-medium text-adm-text">{entry.action.replace("transaction.", "").replace("_", " ")}</span>
                  <span className="text-xs text-adm-mute">{formatTimestamp(entry.created_at)}</span>
                </div>
                <p className="mt-0.5 text-xs text-adm-mute">
                  {entry.actor_email ?? "system"}
                  {entry.reason ? ` · ${entry.reason}` : ""}
                </p>
              </li>
            ))}
          </ul>
        </AsyncBlock>
      </div>
    </Drawer>
  );
}
