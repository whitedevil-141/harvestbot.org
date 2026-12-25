"use client";

import React, { useCallback, useState } from "react";
import { Coins, Plus, RefreshCw, ShoppingCart, Users, Wallet } from "lucide-react";
import { ApiError } from "@/lib/api";
import {
  resellers,
  type PlanId,
  type Reseller,
  type ResellerCreated,
  type ResellerProgram,
} from "@/lib/admin/client";
import { useAdminResource } from "@/hooks/useAdminResource";
import {
  Alert,
  AsyncBlock,
  Badge,
  Button,
  EmptyState,
  Input,
  PageHeader,
  Panel,
  SegmentedControl,
  StatGrid,
  StatTile,
  Table,
  Td,
  Th,
  Tr,
  formatMoney,
  formatNumber,
  useToast,
} from "../ui";
import { PayoutList } from "./Payouts";
import { ResellerDrawer } from "./ResellerDrawer";
import { LinksModal, RateFields, ResellerForm, ratesValid } from "./ResellerForm";

const TABS = ["resellers", "payouts", "commission"] as const;
type Tab = (typeof TABS)[number];

export function ResellersScreen() {
  const toast = useToast();
  const [tab, setTab] = useState<Tab>("resellers");
  const [openId, setOpenId] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [created, setCreated] = useState<ResellerCreated | null>(null);
  const [syncing, setSyncing] = useState(false);

  const list = useAdminResource(() => resellers.list(), []);
  const program = useAdminResource(() => resellers.program(), []);
  const payouts = useAdminResource(() => resellers.payouts(), []);

  const reload = () => {
    void list.refresh();
    void payouts.refresh();
  };
  const closeDrawer = useCallback(() => setOpenId(null), []);
  const closeAdd = useCallback(() => setAdding(false), []);
  const closeCreated = useCallback(() => setCreated(null), []);

  const sync = async () => {
    setSyncing(true);
    try {
      const { added } = await resellers.sync();
      toast.success(added ? `${added} new member${added === 1 ? "" : "s"} recorded.` : "No new members since last time.");
      void list.refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Could not reach the API.");
    }
    setSyncing(false);
  };

  const items = list.data?.items ?? [];
  const sum = (pick: (reseller: Reseller) => number) => items.reduce((total, reseller) => total + pick(reseller), 0);
  const open = list.data?.open_payouts ?? 0;

  return (
    <>
      <PageHeader
        title="Resellers"
        description="Partners who bring in customers through their own website link and Discord invite, for a commission on every purchase."
        actions={
          <>
            <Button onClick={sync} loading={syncing} disabled={!program.data?.discord_ready}>
              {!syncing && <RefreshCw className="h-3.5 w-3.5" />} Check Discord joins
            </Button>
            <Button variant="primary" disabled={!program.data} onClick={() => setAdding(true)}>
              <Plus className="h-3.5 w-3.5" /> Add reseller
            </Button>
          </>
        }
      />

      {program.data && !program.data.configured && (
        <Alert tone="warn">
          Commission rates are not set, so sales earn 0%.{" "}
          <button className="font-semibold underline underline-offset-2" onClick={() => setTab("commission")}>
            Set them now
          </button>
        </Alert>
      )}
      {program.data && !program.data.discord_ready && (
        <Alert tone="warn">
          Discord is not connected to the API, so invites cannot be created. Set DISCORD_BOT_TOKEN and
          DISCORD_GUILD_ID on the server.
        </Alert>
      )}

      <StatGrid>
        <StatTile
          label="Customers brought in"
          value={formatNumber(sum((r) => r.stats.referrals))}
          hint={`${formatNumber(sum(clicksOf))} link clicks`}
          icon={<Users className="h-4 w-4" />}
        />
        <StatTile
          label="Reseller sales"
          value={formatMoney(sum((r) => r.stats.sales_amount))}
          hint={`${sum((r) => r.stats.sales)} purchases`}
          icon={<ShoppingCart className="h-4 w-4" />}
        />
        <StatTile label="You owe" value={formatMoney(list.data?.owed)} hint="Unpaid commission" icon={<Coins className="h-4 w-4" />} />
        <StatTile label="Paid out" value={formatMoney(sum((r) => r.stats.paid_out))} icon={<Wallet className="h-4 w-4" />} />
      </StatGrid>

      <SegmentedControl
        options={TABS}
        value={tab}
        onChange={setTab}
        className="[&>button]:w-28 sm:[&>button]:w-32"
        labels={{
          resellers: "Resellers",
          payouts: open ? `Payouts (${open})` : "Payouts",
          commission: "Commission",
        }}
      />

      {tab === "resellers" && (
        <Panel padded={false}>
          <AsyncBlock loading={list.loading && !list.data} error={list.error} onRetry={list.refresh}>
            {items.length === 0 ? (
              <EmptyState
                icon={<Users className="h-5 w-5" />}
                title="No resellers yet."
                hint="Add one to get a website link and Discord invite they can share."
              />
            ) : (
              <ResellerTable items={items} onOpen={setOpenId} />
            )}
          </AsyncBlock>
        </Panel>
      )}

      {tab === "payouts" && (
        <Panel title="Payouts" description="Send the crypto from your own wallet, then record it here." padded={false}>
          <AsyncBlock loading={payouts.loading && !payouts.data} error={payouts.error} onRetry={payouts.refresh}>
            <PayoutList
              payouts={[...(payouts.data ?? [])].sort(
                (a, b) => Number(b.status === "requested") - Number(a.status === "requested"),
              )}
              onChanged={reload}
            />
          </AsyncBlock>
        </Panel>
      )}

      {tab === "commission" && (
        <AsyncBlock loading={program.loading && !program.data} error={program.error} onRetry={program.refresh}>
          {program.data && (
            <CommissionPanel
              program={program.data}
              onSaved={(next) => {
                program.setData(next);
                void list.refresh();
                toast.success("Commission saved.");
              }}
            />
          )}
        </AsyncBlock>
      )}

      {openId && program.data && (
        <ResellerDrawer id={openId} program={program.data} onClose={closeDrawer} onChanged={reload} />
      )}
      {adding && program.data && (
        <ResellerForm
          program={program.data}
          onClose={closeAdd}
          onDone={(result) => {
            setAdding(false);
            setCreated(result);
            void list.refresh();
          }}
        />
      )}
      {created && (
        <LinksModal
          name={created.reseller.name}
          portalUrl={created.portal_url}
          created={created}
          onClose={closeCreated}
        />
      )}
    </>
  );
}

const clicksOf = (r: Reseller) => r.stats.clicks_website + r.stats.clicks_discord;

function ResellerTable({ items, onOpen }: { items: Reseller[]; onOpen: (id: string) => void }) {
  return (
    <Table
      minWidth="min-w-[48rem]"
      head={
        <>
          <Th>Reseller</Th>
          <Th align="right">Clicks</Th>
          <Th align="right">Customers</Th>
          <Th align="right">Sales</Th>
          <Th align="right">Earned</Th>
          <Th align="right">Balance</Th>
          <Th />
        </>
      }
    >
      {items.map((r) => (
        <Tr key={r.id}>
          <Td>
            <button
              type="button"
              onClick={() => onOpen(r.id)}
              className="rounded text-left font-medium text-adm-text outline-none hover:text-adm-accent focus-visible:ring-2 focus-visible:ring-adm-accent/40"
            >
              {r.name}
            </button>
            <span className="ml-2 text-xs text-adm-mute">{r.code}</span>
          </Td>
          <Td className="adm-nums text-right">{formatNumber(clicksOf(r))}</Td>
          <Td className="adm-nums text-right">{formatNumber(r.stats.referrals)}</Td>
          <Td className="adm-nums text-right">
            {formatNumber(r.stats.sales)} · {formatMoney(r.stats.sales_amount)}
          </Td>
          <Td className="adm-nums text-right">{formatMoney(r.stats.earned)}</Td>
          <Td className="adm-nums text-right font-medium text-adm-text">{formatMoney(r.stats.balance)}</Td>
          <Td className="text-right">
            <span className="inline-flex gap-1.5">
              {r.stats.requested > 0 && <Badge tone="warn">{formatMoney(r.stats.requested)} requested</Badge>}
              {!r.invite_url && <Badge tone="warn">No invite</Badge>}
              {r.status === "paused" && <Badge>Paused</Badge>}
            </span>
          </Td>
        </Tr>
      ))}
    </Table>
  );
}

function CommissionPanel({
  program,
  onSaved,
}: {
  program: ResellerProgram;
  onSaved: (program: ResellerProgram) => void;
}) {
  const [rates, setRates] = useState<Partial<Record<PlanId, string>>>(
    Object.fromEntries(program.rates.map((rate) => [rate.plan_id, String(rate.rate_pct)])),
  );
  const [minimum, setMinimum] = useState(String(program.min_payout));
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const valid = ratesValid(rates) && Object.values(rates).every((rate) => rate !== "") && Number(minimum) >= 1;

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!valid) return;
    setPending(true);
    setError(null);
    try {
      onSaved(await resellers.setProgram({ rates: rates as Record<PlanId, string>, min_payout: minimum }));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not reach the API.");
    }
    setPending(false);
  };

  return (
    <form onSubmit={save}>
      <Panel
        title="Default commission"
        description="What a reseller earns on each plan, unless they have their own rate. Changes apply to future sales only."
        footer={
          <div className="flex justify-end">
            <Button type="submit" variant="primary" loading={pending} disabled={!valid}>
              Save
            </Button>
          </div>
        }
      >
        <div className="max-w-xl space-y-5">
          <RateFields plans={program.rates} rates={rates} onChange={setRates} />
          <Input
            label="Smallest payout (USD)"
            hint="Resellers can request a payout once their balance reaches this."
            error={Number(minimum) >= 1 ? null : "At least $1"}
            inputMode="decimal"
            value={minimum}
            onChange={(event) => {
              if (/^\d{0,6}(\.\d{0,2})?$/.test(event.target.value)) setMinimum(event.target.value);
            }}
          />
          {error && <Alert>{error}</Alert>}
        </div>
      </Panel>
    </form>
  );
}
