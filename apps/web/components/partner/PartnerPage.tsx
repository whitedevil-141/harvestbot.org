"use client";

import React, { useCallback, useEffect, useState } from "react";
import Image from "next/image";
import { ApiError, ENDPOINTS, apiFetch } from "@/lib/api";
import type { components } from "@/lib/admin/schema";
import {
  Alert,
  Button,
  EmptyState,
  Input,
  Mono,
  Panel,
  Row,
  Rows,
  Select,
  Spinner,
  StatGrid,
  StatTile,
  formatMoney,
  formatTimestamp,
} from "@/components/admin/ui";
import { CopyLine, PAYOUT_METHODS, PayoutBadge, methodLabel } from "@/components/admin/resellers/parts";

type Partner = components["schemas"]["PartnerOut"];
type Method = NonNullable<Partner["payout_method"]>;

const KEY = "hb_partner_key";

/** The key arrives after the # of the private link, and is then remembered. */
function readKey(): string | null {
  const fromLink = new URLSearchParams(window.location.hash.slice(1)).get("key");
  try {
    if (fromLink) localStorage.setItem(KEY, fromLink);
    return fromLink ?? localStorage.getItem(KEY);
  } catch {
    return fromLink;
  }
}

const call = (key: string, path: string, body?: unknown) =>
  apiFetch<Partner>(path, {
    method: body ? "POST" : "GET",
    headers: { Authorization: `Bearer ${key}`, ...(body ? { "Content-Type": "application/json" } : {}) },
    body: body ? JSON.stringify(body) : undefined,
    cache: "no-store",
  });

const messageOf = (err: unknown) => (err instanceof ApiError ? err.message : "Could not reach the server. Try again.");

export function PartnerPage() {
  const [key, setKey] = useState<string | null>(null);
  const [data, setData] = useState<Partner | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    const found = readKey();
    if (!found) {
      setError("Open this page with the private link you were given.");
      return;
    }
    setKey(found);
    // Out of the address bar, so it is not in a screenshot or a shared tab.
    if (window.location.hash) window.history.replaceState(null, "", window.location.pathname);
    try {
      setData(await call(found, ENDPOINTS.partnerMe));
    } catch (err) {
      setError(messageOf(err));
    }
  }, []);

  useEffect(() => {
    queueMicrotask(() => void load());
    // Opening a new private link while this page is already open only changes the hash.
    const onHash = () => window.location.hash && void load();
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, [load]);

  const signOut = () => {
    localStorage.removeItem(KEY);
    setData(null);
    setKey(null);
    setError("Signed out. Open your private link to come back.");
  };

  return (
    <div className="adm-root min-h-dvh bg-adm-bg text-adm-text">
      <main className="mx-auto max-w-5xl space-y-6 p-4 md:p-8">
        <header className="flex items-center justify-between gap-4">
          <span className="flex items-center gap-2.5 text-sm font-semibold">
            <Image src="/logo.png" alt="" width={24} height={24} className="rounded-md" />
            <span>
              Harvest<span className="text-adm-accent">Bot</span> partners
            </span>
          </span>
          {data && (
            <Button size="sm" variant="ghost" onClick={signOut}>
              Sign out
            </Button>
          )}
        </header>

        {error ? (
          <Alert onRetry={key ? () => void load() : undefined}>{error}</Alert>
        ) : !data || !key ? (
          <p className="flex items-center justify-center gap-2 py-24 text-[13px] text-adm-mute">
            <Spinner /> Loading…
          </p>
        ) : (
          <Dashboard data={data} partnerKey={key} onUpdate={setData} />
        )}
      </main>
    </div>
  );
}

function Dashboard({ data, partnerKey, onUpdate }: { data: Partner; partnerKey: string; onUpdate: (d: Partner) => void }) {
  const { stats } = data;
  return (
    <>
      <h1 className="text-2xl font-semibold tracking-tight">Hi {data.name}</h1>
      {data.status === "paused" && (
        <Alert tone="warn">Your links are paused and new sales do not earn commission. You can still be paid your balance.</Alert>
      )}

      <StatGrid>
        <StatTile label="Balance" value={formatMoney(stats.balance)} hint={`Payouts start at ${formatMoney(data.min_payout)}`} />
        <StatTile label="Paid to you" value={formatMoney(stats.paid_out)} />
        <StatTile label="Sales" value={stats.sales} hint={`${formatMoney(stats.earned)} earned`} />
        <StatTile label="People you brought in" value={stats.referrals} />
      </StatGrid>

      <Panel title="Your links" description="Purchases by people who arrive through either one earn you commission, including when they renew.">
        <div className="space-y-4">
          {data.invite_url && <CopyLine label="Discord invite" value={data.invite_url} />}
          {data.referral_url && <CopyLine label="Website link" value={data.referral_url} />}
          {!data.referral_url && <p className="text-[13px] text-adm-dim">Your links are not ready yet. Ask us to create them.</p>}
        </div>
      </Panel>

      <div className="grid gap-6 lg:grid-cols-2">
        <PayoutPanel data={data} partnerKey={partnerKey} onUpdate={onUpdate} />
        <Panel title="Your commission" description="At today's prices." padded={false}>
          <Rows>
            {data.rates.map((rate) => (
              <Row key={rate.plan_id} className="justify-between">
                <span className="text-[13px]">{rate.label}</span>
                <span className="adm-nums text-[13px] text-adm-dim">
                  {rate.rate_pct}% · {formatMoney(rate.commission)} per sale
                </span>
              </Row>
            ))}
          </Rows>
        </Panel>
      </div>

      <Panel title="Sales" description="Newest 100" padded={false}>
        {data.sales.length === 0 && <EmptyState title="No sales yet." hint="They appear here as soon as someone buys." />}
        <Rows>
          {data.sales.map((sale) => (
            <Row key={sale.id} className="items-center justify-between">
              <div>
                <p className="text-[13px]">{sale.plan}</p>
                <p className="text-xs text-adm-mute">
                  {formatTimestamp(sale.created_at)}
                  {!sale.counted && " · payment was removed"}
                </p>
              </div>
              <span className={`adm-nums text-[13px] ${sale.counted ? "text-adm-good" : "text-adm-mute line-through"}`}>
                +{formatMoney(sale.commission)}
              </span>
            </Row>
          ))}
        </Rows>
      </Panel>

      {data.payouts.length > 0 && (
        <Panel title="Payouts" padded={false}>
          <Rows>
            {data.payouts.map((payout) => (
              <Row key={payout.id}>
                <div className="min-w-0 flex-1 space-y-1">
                  <p className="flex items-center gap-2 text-[13px]">
                    <span className="adm-nums font-semibold">{formatMoney(payout.amount)}</span>
                    <PayoutBadge status={payout.status} />
                  </p>
                  <p className="text-xs text-adm-mute">
                    {formatTimestamp(payout.requested_at)} · {methodLabel(payout.method)} ·{" "}
                    <Mono className="break-all">{payout.address}</Mono>
                  </p>
                  {payout.tx_reference && (
                    <p className="text-xs text-adm-mute">
                      Transaction <Mono className="break-all">{payout.tx_reference}</Mono>
                    </p>
                  )}
                  {payout.note && <p className="text-xs text-adm-warn">{payout.note}</p>}
                </div>
              </Row>
            ))}
          </Rows>
        </Panel>
      )}
    </>
  );
}

function PayoutPanel({ data, partnerKey, onUpdate }: { data: Partner; partnerKey: string; onUpdate: (d: Partner) => void }) {
  const [method, setMethod] = useState<Method>(data.payout_method ?? "TRX");
  const [address, setAddress] = useState(data.payout_address ?? "");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const { balance, requested } = data.stats;
  const short = data.min_payout - balance;
  const info = PAYOUT_METHODS.find((item) => item.value === method)!;

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setPending(true);
    setError(null);
    try {
      onUpdate(await call(partnerKey, ENDPOINTS.partnerPayouts, { method, address: address.trim() }));
    } catch (err) {
      setError(messageOf(err));
    }
    setPending(false);
  };

  return (
    <Panel title="Get paid" description="Your whole balance is paid out at once, in crypto.">
      {requested > 0 ? (
        <Alert tone="accent">
          {formatMoney(requested)} requested. You will see the transaction here once it has been sent.
        </Alert>
      ) : short > 0 ? (
        <p className="text-[13px] text-adm-dim">
          You can request a payout at {formatMoney(data.min_payout)}. {formatMoney(short)} to go.
        </p>
      ) : (
        <form onSubmit={submit} className="space-y-4">
          <Select
            label="Pay me with"
            value={method}
            onChange={(event) => {
              setMethod(event.target.value as Method);
              setAddress("");
            }}
            options={PAYOUT_METHODS.map(({ value, label }) => ({ value, label }))}
          />
          <Input
            label={info.field}
            hint="Check this carefully. Crypto sent to a wrong address cannot be recovered."
            placeholder={info.placeholder}
            value={address}
            maxLength={128}
            onChange={(event) => setAddress(event.target.value)}
            required
          />
          {error && <Alert>{error}</Alert>}
          <Button type="submit" variant="primary" loading={pending} disabled={!address.trim()} className="w-full">
            Request {formatMoney(balance)}
          </Button>
        </form>
      )}
    </Panel>
  );
}
