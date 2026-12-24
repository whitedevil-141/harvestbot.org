"use client";

import React, { useCallback, useState } from "react";
import { Trash2 } from "lucide-react";
import { ApiError } from "@/lib/api";
import {
  resellers,
  type ResellerDetail,
  type ResellerProgram,
  type ResellerSale,
} from "@/lib/admin/client";
import { useAdminResource } from "@/hooks/useAdminResource";
import {
  Alert,
  AsyncBlock,
  Badge,
  Button,
  Drawer,
  EmptyState,
  IconButton,
  Input,
  KeyValueList,
  Mono,
  Panel,
  Row,
  Rows,
  formatMoney,
  formatTimestamp,
  useToast,
} from "../ui";
import { ActionModal, CopyLine } from "./parts";
import { OpenPayoutModal, PayoutList } from "./Payouts";
import { LinksModal, ResellerForm } from "./ResellerForm";

const SOURCE_LABELS = { discord_invite: "Discord invite", website: "Website link", manual: "Added by hand" };

type Dialog =
  | { kind: "edit" | "pause" | "link" | "assign" | "credit" | "payout" }
  | { kind: "remove"; sale: ResellerSale }
  | { kind: "newLink"; url: string };

export function ResellerDrawer({
  id,
  program,
  onClose,
  onChanged,
}: {
  id: string;
  program: ResellerProgram;
  onClose: () => void;
  onChanged: () => void;
}) {
  const toast = useToast();
  const { data, loading, error, refresh, setData } = useAdminResource(() => resellers.get(id), [id]);
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const [inviting, setInviting] = useState(false);
  const [inviteError, setInviteError] = useState<string | null>(null);
  const close = useCallback(() => setDialog(null), []);

  const reload = () => {
    void refresh();
    onChanged();
  };
  const updated = (message: string) => (next: ResellerDetail) => {
    setDialog(null);
    setData(next);
    onChanged();
    toast.success(message);
  };

  const makeInvite = async () => {
    setInviting(true);
    setInviteError(null);
    try {
      updated("Discord invite created.")(await resellers.newInvite(id));
    } catch (err) {
      setInviteError(err instanceof ApiError ? err.message : "Could not reach the API.");
    }
    setInviting(false);
  };

  const r = data?.reseller;
  const active = r?.status === "active";

  return (
    <>
      <Drawer
        title={r?.name ?? "Reseller"}
        subtitle={r && <Badge tone={active ? "good" : "neutral"}>{active ? "Active" : "Paused"}</Badge>}
        onClose={onClose}
        footer={
          r && (
            <div className="flex flex-wrap gap-2">
              <Button onClick={() => setDialog({ kind: "edit" })}>Edit</Button>
              <Button onClick={() => setDialog({ kind: "link" })}>New private link</Button>
              <Button variant={active ? "danger" : "secondary"} onClick={() => setDialog({ kind: "pause" })}>
                {active ? "Pause" : "Resume"}
              </Button>
            </div>
          )
        }
      >
        <AsyncBlock loading={loading && !data} error={error} onRetry={refresh}>
          {data && r && (
            <>
              <KeyValueList
                items={[
                  ["Balance", formatMoney(r.stats.balance)],
                  ["Waiting to be paid", formatMoney(r.stats.requested)],
                  ["Paid out", formatMoney(r.stats.paid_out)],
                  ["Earned in total", formatMoney(r.stats.earned)],
                  ["Sales", `${r.stats.sales} (${formatMoney(r.stats.sales_amount)})`],
                  ["Customers brought in", `${r.stats.referrals} (${r.stats.referrals_discord} by invite)`],
                  ...r.rates.map((rate): [string, React.ReactNode] => [
                    `${rate.label} commission`,
                    `${rate.rate_pct}%${rate.plan_id in r.custom_rates ? " (own rate)" : ""}`,
                  ]),
                ]}
              />
              {r.stats.balance < 0 && (
                <Alert tone="warn">
                  Sales they were already paid for have been removed since. Future commission covers the difference
                  first.
                </Alert>
              )}
              {r.note && <p className="text-[13px] whitespace-pre-wrap text-adm-dim">{r.note}</p>}

              <div className="space-y-3">
                {r.referral_url && <CopyLine label="Website link" value={r.referral_url} />}
                {r.invite_url ? (
                  <CopyLine label="Discord invite" value={r.invite_url} />
                ) : (
                  <Alert tone="warn">
                    <p>No links yet. Both use the code of their Discord invite, so create that first.</p>
                    <Button size="sm" className="mt-2" loading={inviting} onClick={makeInvite}>
                      Create invite
                    </Button>
                  </Alert>
                )}
                {inviteError && <Alert>{inviteError}</Alert>}
                {r.invite_url && (
                  <button
                    type="button"
                    disabled={inviting}
                    onClick={makeInvite}
                    className="text-xs text-adm-mute underline underline-offset-2 hover:text-adm-text"
                  >
                    {inviting ? "Creating…" : "Invite deleted in Discord? Create a new one"}
                  </button>
                )}
              </div>

              <Panel
                title="Payouts"
                padded={false}
                actions={
                  <Button
                    size="sm"
                    disabled={r.stats.requested > 0 || r.stats.balance < program.min_payout}
                    onClick={() => setDialog({ kind: "payout" })}
                  >
                    Open payout
                  </Button>
                }
              >
                <PayoutList payouts={data.payouts} showReseller={false} onChanged={reload} />
              </Panel>

              <Panel
                title="Sales"
                description="Newest 100"
                padded={false}
                actions={
                  <Button size="sm" onClick={() => setDialog({ kind: "credit" })}>
                    Credit a sale
                  </Button>
                }
              >
                {data.sales.length === 0 && <EmptyState title="No sales yet." />}
                <Rows>
                  {data.sales.map((sale) => (
                    <Row key={sale.id} className="items-center">
                      <div className="min-w-0 flex-1">
                        <p className={`text-[13px] ${sale.counted ? "text-adm-text" : "text-adm-mute line-through"}`}>
                          {formatMoney(sale.commission)} <span className="text-adm-mute">from {sale.plan}</span>
                        </p>
                        <p className="truncate text-xs text-adm-mute">
                          {formatTimestamp(sale.created_at)} · {formatMoney(sale.sale_amount)} at {sale.rate_pct}%
                          {sale.username && ` · ${sale.username}`}
                        </p>
                        <Mono className="block truncate">{sale.reference_id}</Mono>
                      </div>
                      {!sale.counted && <Badge>Transaction removed</Badge>}
                      <IconButton label="Remove this commission" danger onClick={() => setDialog({ kind: "remove", sale })}>
                        <Trash2 className="h-3.5 w-3.5" />
                      </IconButton>
                    </Row>
                  ))}
                </Rows>
              </Panel>

              <Panel
                title="Customers"
                description="Newest 100"
                padded={false}
                actions={
                  <Button size="sm" onClick={() => setDialog({ kind: "assign" })}>
                    Add customer
                  </Button>
                }
              >
                {data.referrals.length === 0 && <EmptyState title="Nobody has joined through them yet." />}
                <Rows>
                  {data.referrals.map((person) => (
                    <Row key={person.discord_id} className="items-center">
                      <div className="min-w-0 flex-1">
                        <p className="truncate text-[13px] text-adm-text">{person.username ?? person.discord_id}</p>
                        <p className="text-xs text-adm-mute">{formatTimestamp(person.created_at)}</p>
                      </div>
                      <Badge>{SOURCE_LABELS[person.source]}</Badge>
                    </Row>
                  ))}
                </Rows>
              </Panel>
            </>
          )}
        </AsyncBlock>
      </Drawer>

      {r && dialog?.kind === "edit" && (
        <ResellerForm program={program} reseller={r} onClose={close} onDone={updated("Changes saved.")} />
      )}
      {r && dialog?.kind === "pause" && (
        <ActionModal
          title={active ? `Pause ${r.name}` : `Resume ${r.name}`}
          confirmLabel={active ? "Pause" : "Resume"}
          danger={active}
          run={() => resellers.update(r.id, { status: active ? "paused" : "active" })}
          onDone={updated(active ? "Paused." : "Active again.")}
          onClose={close}
        >
          <p className="text-[13px] leading-relaxed text-adm-dim">
            {active
              ? "New sales stop earning commission and their links stop bringing them new customers. They keep the customers they have, and can still be paid what they have earned."
              : "Their links and customers start earning commission again. Sales made while paused stay uncredited."}
          </p>
        </ActionModal>
      )}
      {r && dialog?.kind === "link" && (
        <ActionModal
          title="New private link"
          confirmLabel="Replace link"
          danger
          run={() => resellers.newPortalLink(r.id)}
          onDone={(result) => setDialog({ kind: "newLink", url: result.portal_url })}
          onClose={close}
        >
          <p className="text-[13px] leading-relaxed text-adm-dim">
            Use this if {r.name} lost their link or someone else has it. The current one stops working straight away.
          </p>
        </ActionModal>
      )}
      {r && dialog?.kind === "newLink" && <LinksModal name={r.name} portalUrl={dialog.url} onClose={close} />}
      {r && dialog?.kind === "assign" && (
        <OneFieldModal
          title={`Add a customer to ${r.name}`}
          confirmLabel="Add customer"
          label="Customer's Discord user ID"
          hint="In Discord, turn on Developer Mode, right-click the person and choose Copy User ID."
          text="Their future purchases earn commission for this reseller. If they belong to another reseller, they are moved."
          run={(value) => resellers.assignCustomer(r.id, value)}
          onDone={updated("Customer added.")}
          onClose={close}
        />
      )}
      {r && dialog?.kind === "credit" && (
        <OneFieldModal
          title={`Credit a sale to ${r.name}`}
          confirmLabel="Credit sale"
          label="Transaction reference"
          hint="Copy it from the Transactions page."
          text="Adds commission for a past transaction at their current rate."
          run={(value) => resellers.creditSale(r.id, value)}
          onDone={updated("Sale credited.")}
          onClose={close}
        />
      )}
      {r && dialog?.kind === "remove" && (
        <ActionModal
          title="Remove commission"
          confirmLabel="Remove"
          danger
          run={() => resellers.removeSale(r.id, dialog.sale.id)}
          onDone={updated("Commission removed.")}
          onClose={close}
        >
          <p className="text-[13px] leading-relaxed text-adm-dim">
            Takes {formatMoney(dialog.sale.commission)} off {r.name}. The customer&apos;s transaction is not changed.
          </p>
        </ActionModal>
      )}
      {data && dialog?.kind === "payout" && (
        <OpenPayoutModal
          detail={data}
          onClose={close}
          onDone={() => {
            close();
            toast.success("Payout opened.");
            reload();
          }}
        />
      )}
    </>
  );
}

function OneFieldModal({
  title,
  confirmLabel,
  label,
  hint,
  text,
  run,
  onDone,
  onClose,
}: {
  title: string;
  confirmLabel: string;
  label: string;
  hint: string;
  text: string;
  run: (value: string) => Promise<ResellerDetail>;
  onDone: (detail: ResellerDetail) => void;
  onClose: () => void;
}) {
  const [value, setValue] = useState("");
  return (
    <ActionModal
      title={title}
      confirmLabel={confirmLabel}
      valid={value.trim().length > 0}
      run={() => run(value.trim())}
      onDone={onDone}
      onClose={onClose}
    >
      <p className="text-[13px] leading-relaxed text-adm-dim">{text}</p>
      <Input label={label} hint={hint} value={value} onChange={(event) => setValue(event.target.value)} autoFocus required />
    </ActionModal>
  );
}
