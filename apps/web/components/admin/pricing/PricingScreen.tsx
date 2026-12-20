"use client";

import React, { useState } from "react";
import { ApiError } from "@/lib/api";
import { settings, type Pricing, type PricingMode } from "@/lib/admin/client";
import { useAdminResource } from "@/hooks/useAdminResource";
import {
  Alert,
  AsyncBlock,
  Badge,
  Button,
  KeyValueList,
  Modal,
  PageHeader,
  Panel,
  Textarea,
  formatTimestamp,
  useToast,
} from "../ui";

const usd = (n: number) => `$${n}`;

export function PricingScreen() {
  const toast = useToast();
  const { data, loading, error, refresh } = useAdminResource(() => settings.pricing(), []);
  const [choice, setChoice] = useState<PricingMode | null>(null);
  const [confirming, setConfirming] = useState(false);

  const live = data?.mode;
  const selected = choice ?? live;
  const changed = !!data && selected !== live;

  const applied = (next: Pricing) => {
    setConfirming(false);
    setChoice(null);
    refresh();
    toast.success(`Checkout now accepts the ${next.mode} prices.`);
  };

  return (
    <>
      <PageHeader
        title="Pricing"
        description="Which price list checkout accepts. The change applies immediately and the website shows the matching prices."
      />

      <AsyncBlock loading={loading && !data} error={error} onRetry={refresh}>
        {data && (
          <>
            <Panel
              title="Price list in force"
              description="Customers who pay a price from the other list are refused."
              actions={
                <Badge tone={data.source === "dashboard" ? "accent" : "neutral"}>
                  {data.source === "dashboard" ? "Set from the dashboard" : "Server default"}
                </Badge>
              }
              footer={
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <p className="text-xs text-adm-mute">
                    {data.updated_at
                      ? `Last changed ${formatTimestamp(data.updated_at)} by ${data.updated_by ?? "an admin"}.`
                      : `Never changed here; following the server default (${data.env_default}).`}
                  </p>
                  <Button variant="primary" disabled={!changed} onClick={() => setConfirming(true)}>
                    Apply change
                  </Button>
                </div>
              }
            >
              <div role="radiogroup" aria-label="Pricing mode" className="grid grid-cols-1 gap-3 md:grid-cols-3">
                {data.options.map((option) => {
                  const active = option.mode === selected;
                  const isLive = option.mode === live;
                  return (
                    <button
                      key={option.mode}
                      type="button"
                      role="radio"
                      aria-checked={active}
                      onClick={() => setChoice(option.mode)}
                      className={`flex flex-col gap-2 rounded-xl border p-4 text-left outline-none transition-colors duration-150 focus-visible:ring-2 focus-visible:ring-adm-accent ${
                        active
                          ? "border-adm-accent bg-adm-accent-dim"
                          : "border-adm-line bg-adm-bg hover:border-adm-mute"
                      }`}
                    >
                      <span className="flex items-center justify-between gap-2">
                        <span className="text-sm font-semibold text-adm-text">{option.label}</span>
                        {isLive && <Badge tone="good">In force</Badge>}
                      </span>
                      <span className="adm-nums text-[13px] text-adm-text">
                        {option.prices.map(usd).join("  ·  ")}
                      </span>
                      <span className="text-xs leading-relaxed text-adm-mute">{option.description}</span>
                    </button>
                  );
                })}
              </div>
            </Panel>

            <Panel title="What customers see" description="The plans the website and checkout show right now.">
              <KeyValueList
                items={data.plans.map((plan) => [
                  plan.days >= 3650 ? plan.label : `${plan.label} · ${plan.days} days`,
                  <span key={plan.id}>
                    {usd(plan.price)}
                    {plan.on_sale && <span className="ml-2 text-adm-mute line-through">{usd(plan.original_price)}</span>}
                  </span>,
                ])}
              />
            </Panel>
          </>
        )}
      </AsyncBlock>

      {confirming && data && selected && (
        <ConfirmChange current={data} next={selected} onClose={() => setConfirming(false)} onDone={applied} />
      )}
    </>
  );
}

function ConfirmChange({
  current,
  next,
  onClose,
  onDone,
}: {
  current: Pricing;
  next: PricingMode;
  onClose: () => void;
  onDone: (state: Pricing) => void;
}) {
  const [reason, setReason] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const target = current.options.find((o) => o.mode === next);
  const refused = current.options
    .flatMap((o) => o.prices)
    .filter((price, index, all) => all.indexOf(price) === index)
    .filter((price) => !target?.prices.includes(price));

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setPending(true);
    setError(null);
    try {
      onDone(await settings.setPricing(next, reason.trim() || undefined));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not reach the API.");
      setPending(false);
    }
  };

  return (
    <Modal
      title="Change the price list"
      onClose={onClose}
      footer={
        <>
          <Button className="flex-1" onClick={onClose} disabled={pending}>
            Cancel
          </Button>
          <Button className="flex-1" variant="primary" loading={pending} onClick={submit}>
            Switch to {target?.label}
          </Button>
        </>
      }
    >
      <form onSubmit={submit} className="space-y-4">
        <p className="text-[13px] leading-relaxed text-adm-dim">
          Checkout will accept <strong className="text-adm-text">{target?.prices.map(usd).join(", ")}</strong>
          {refused.length > 0 && (
            <>
              {" "}
              and refuse <strong className="text-adm-text">{refused.map(usd).join(", ")}</strong>
            </>
          )}
          , starting now.
        </p>
        <Alert tone="accent">
          Anyone paying at a price from the old list is refused. A crypto payment can be verified again after a
          switch back, but a gift card is spent the moment it is redeemed: it is recorded and raises a Discord
          alert, and you will need to resolve it by hand. Switch when no one is mid-checkout.
        </Alert>
        <Textarea
          label="Reason (optional)"
          mono={false}
          rows={2}
          maxLength={500}
          placeholder="e.g. spring sale ended"
          value={reason}
          onChange={(event) => setReason(event.target.value)}
        />
        {error && <Alert>{error}</Alert>}
      </form>
    </Modal>
  );
}
