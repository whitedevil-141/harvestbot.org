"use client";

import { useEffect, useState } from "react";
import { apiUrl } from "@/lib/api";
import { PLAN_OPTIONS, type PlanOption } from "@/lib/payment/constants";

// The prices the API currently accepts are controlled from the admin dashboard
// (Pricing). The site is a static export, so it asks at runtime instead of
// baking a price into the bundle. PLAN_OPTIONS stays as the first paint and as
// the fallback when the API cannot be reached, so a cold or down backend never
// leaves the page without prices.

const TTL_MS = 60_000;
const TIMEOUT_MS = 5_000;

type ApiPlan = { id?: unknown; price?: unknown; original_price?: unknown };

let cache: { at: number; plans: PlanOption[] } | null = null;
let inflight: Promise<PlanOption[] | null> | null = null;

const positiveInt = (v: unknown): v is number => typeof v === "number" && Number.isInteger(v) && v > 0;

/** Overlay the API's prices on the static catalogue; ignore anything malformed. */
export function mergePlans(apiPlans: unknown): PlanOption[] | null {
  if (!Array.isArray(apiPlans)) return null;
  let matched = 0;
  const merged = PLAN_OPTIONS.map((plan) => {
    const live = (apiPlans as ApiPlan[]).find((p) => p?.id === plan.id);
    if (!live || !positiveInt(live.price) || !positiveInt(live.original_price)) return plan;
    matched += 1;
    return { ...plan, price: live.price, originalPrice: live.original_price };
  });
  return matched === PLAN_OPTIONS.length ? merged : null;
}

function load(): Promise<PlanOption[] | null> {
  if (cache && Date.now() - cache.at < TTL_MS) return Promise.resolve(cache.plans);
  if (!inflight) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
    inflight = fetch(apiUrl("/api/website/pricing"), { signal: controller.signal })
      .then((res) => (res.ok ? res.json() : null))
      .then((body) => {
        const plans = mergePlans(body?.plans);
        if (plans) cache = { at: Date.now(), plans };
        return plans;
      })
      .catch(() => null)
      .finally(() => {
        clearTimeout(timer);
        inflight = null;
      });
  }
  return inflight;
}

/** Plans with the prices checkout currently accepts. */
export function usePlanOptions(): PlanOption[] {
  const [plans, setPlans] = useState<PlanOption[]>(cache?.plans ?? PLAN_OPTIONS);
  useEffect(() => {
    let live = true;
    load().then((next) => {
      if (live && next) setPlans(next);
    });
    return () => {
      live = false;
    };
  }, []);
  return plans;
}
