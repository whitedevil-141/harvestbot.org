"use client";

import React, { useState } from "react";
import {
  resellers,
  type PlanId,
  type Reseller,
  type ResellerCreated,
  type ResellerDetail,
  type ResellerProgram,
} from "@/lib/admin/client";
import { Alert, Button, Input, Modal, Textarea } from "../ui";
import { ActionModal, CopyLine } from "./parts";

const RATE = /^\d{0,3}(\.\d{0,2})?$/;

type Rates = Partial<Record<PlanId, string>>;

/** Percent boxes for each plan. Shared with the Commission tab. */
export function RateFields({
  plans,
  rates,
  placeholder,
  onChange,
}: {
  plans: ResellerProgram["rates"];
  rates: Rates;
  placeholder?: (plan: PlanId) => string;
  onChange: (rates: Rates) => void;
}) {
  return (
    <div className="grid grid-cols-2 gap-3">
      {plans.map((plan) => {
        const value = rates[plan.plan_id] ?? "";
        const shown = Number(value === "" ? (placeholder?.(plan.plan_id) ?? 0) : value);
        return (
          <Input
            key={plan.plan_id}
            label={`${plan.label} (%)`}
            hint={`$${((plan.price * shown) / 100).toFixed(2)} on a $${plan.price} sale`}
            error={shown > 100 ? "100 at most" : null}
            inputMode="decimal"
            placeholder={placeholder?.(plan.plan_id)}
            value={value}
            onChange={(event) => {
              if (RATE.test(event.target.value)) onChange({ ...rates, [plan.plan_id]: event.target.value });
            }}
          />
        );
      })}
    </div>
  );
}

export const ratesValid = (rates: Rates) => Object.values(rates).every((rate) => rate !== "." && Number(rate) <= 100);

const filled = (rates: Rates) => Object.fromEntries(Object.entries(rates).filter(([, rate]) => rate !== ""));

type Common = { program: ResellerProgram; onClose: () => void };

/** Create and edit share one form; the referral code can only be set at creation. */
export function ResellerForm(
  props: Common &
    (
      | { reseller?: undefined; onDone: (created: ResellerCreated) => void }
      | { reseller: Reseller; onDone: (updated: ResellerDetail) => void }
    ),
) {
  const { program, reseller, onClose } = props;
  const [name, setName] = useState(reseller?.name ?? "");
  const [code, setCode] = useState("");
  const [discordId, setDiscordId] = useState(reseller?.discord_id ?? "");
  const [note, setNote] = useState(reseller?.note ?? "");
  const [rates, setRates] = useState<Rates>(
    Object.fromEntries(Object.entries(reseller?.custom_rates ?? {}).map(([plan, rate]) => [plan, String(rate)])),
  );

  const fields = {
    name: name.trim(),
    discord_id: discordId.trim() || null,
    note: note.trim() || null,
    rates: filled(rates),
  };
  const idOk = !fields.discord_id || /^\d{15,21}$/.test(fields.discord_id);
  const valid = fields.name.length > 0 && idOk && ratesValid(rates);
  const defaultRate = (plan: PlanId) => String(program.rates.find((rate) => rate.plan_id === plan)?.rate_pct ?? 0);

  const body = (
    <>
      <Input
        label="Name"
        hint={reseller ? undefined : "The channel or person. Their Discord role is named after this."}
        value={name}
        maxLength={80}
        onChange={(event) => setName(event.target.value)}
        autoFocus
        required
      />
      {!reseller && (
        <Input
          label="Referral code (optional)"
          hint="Used in their website link. Made from the name if blank, and cannot be changed later."
          placeholder="proclash"
          value={code}
          maxLength={32}
          onChange={(event) => setCode(event.target.value.toLowerCase().replace(/[^a-z0-9_-]/g, ""))}
        />
      )}
      <Input
        label="Their Discord user ID (optional)"
        hint="So purchases they make themselves earn no commission."
        error={idOk ? null : "This is a number of 15 to 21 digits, not a username."}
        inputMode="numeric"
        value={discordId}
        onChange={(event) => setDiscordId(event.target.value)}
      />
      <div className="space-y-2">
        <p className="text-xs font-medium text-adm-dim">Commission. Leave a box blank to use the default rate.</p>
        <RateFields plans={program.rates} rates={rates} placeholder={defaultRate} onChange={setRates} />
      </div>
      <Textarea
        label="Private note (optional)"
        mono={false}
        rows={2}
        maxLength={1000}
        value={note}
        onChange={(event) => setNote(event.target.value)}
      />
    </>
  );

  if (props.reseller) {
    const { onDone } = props;
    const { id } = props.reseller;
    return (
      <ActionModal
        title={`Edit ${props.reseller.name}`}
        confirmLabel="Save changes"
        valid={valid}
        run={() => resellers.update(id, fields)}
        onDone={onDone}
        onClose={onClose}
      >
        {body}
      </ActionModal>
    );
  }
  return (
    <ActionModal
      title="Add reseller"
      confirmLabel="Create reseller"
      valid={valid && (code === "" || code.length >= 3)}
      run={() => resellers.create({ ...fields, code: code || null })}
      onDone={props.onDone}
      onClose={onClose}
    >
      {body}
    </ActionModal>
  );
}

/** Shown once after creating a reseller or replacing their private link. */
export function LinksModal({
  name,
  portalUrl,
  created,
  onClose,
}: {
  name: string;
  portalUrl: string;
  created?: ResellerCreated;
  onClose: () => void;
}) {
  return (
    <Modal
      title={created ? `${name} is ready` : `New private link for ${name}`}
      onClose={onClose}
      footer={
        <Button className="flex-1" variant="primary" onClick={onClose}>
          Done
        </Button>
      }
    >
      {created && (
        <>
          <p className="text-[13px] leading-relaxed text-adm-dim">
            Send them these. The first two are for their audience, the private link is only for them.
          </p>
          <CopyLine label="Website link" value={created.reseller.referral_url} />
          {created.reseller.invite_url && <CopyLine label="Discord invite" value={created.reseller.invite_url} />}
          {created.invite_error && (
            <Alert tone="warn">
              The Discord invite was not created. {created.invite_error} You can try again from their page.
            </Alert>
          )}
        </>
      )}
      <CopyLine label="Private partner link" value={portalUrl} />
      <Alert tone="accent">
        Copy the private link now: it is not shown again. It opens their earnings and lets them request payouts.
        {!created && " The previous link no longer works."}
      </Alert>
    </Modal>
  );
}
