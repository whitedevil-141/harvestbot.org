// Typed client for the admin API (/api/admin/*).
//
// Authentication is an HttpOnly cookie the browser attaches by itself, so this
// code never sees or stores the session token. The only secret it holds is the
// CSRF token, which lives in memory for the tab: it is returned by /login and
// /me, sent back as X-CSRF-Token on state-changing requests, and is useless
// without the cookie.
//
// Types come from the API's OpenAPI document (lib/admin/schema.d.ts, regenerate
// with `npm run gen:api`), so a renamed field fails the build instead of
// rendering `undefined` in production.

import { ApiError, apiUrl } from "@/lib/api";
import type { components, operations } from "./schema";

type Schemas = components["schemas"];

export type Me = Schemas["MeOut"];
export type AdminUser = Schemas["AdminOut"];
export type Transaction = Schemas["TransactionOut"];
export type TransactionPage = Schemas["TransactionPage"];
export type ManualTransactionInput = Schemas["ManualTransactionIn"];
export type Overview = Schemas["OverviewOut"];
export type Breakdown = Schemas["Breakdown"];
export type AuditEntry = Schemas["AuditEntryOut"];
export type AuditPage = Schemas["AuditPage"];
export type AdminSession = Schemas["SessionOut"];
export type TotpSetup = Schemas["TotpSetupOut"];
export type Pricing = Schemas["PricingOut"];
export type PricingMode = Pricing["mode"];
export type Reseller = Schemas["ResellerOut"];
export type ResellerList = Schemas["ResellerListOut"];
export type ResellerDetail = Schemas["ResellerDetail"];
export type ResellerInput = Schemas["ResellerIn"];
export type ResellerPatch = Schemas["ResellerPatch"];
export type ResellerCreated = Schemas["ResellerCreated"];
export type ResellerSale = Schemas["AdminSaleOut"];
export type ResellerProgram = Schemas["ProgramOut"];
export type ResellerPayout = Schemas["AdminPayoutOut"];
export type PayoutStatus = ResellerPayout["status"];
export type PayoutMethod = ResellerPayout["method"];
export type PlanId = Schemas["PlanRate"]["plan_id"];

export type TransactionQuery = NonNullable<operations["list_transactions_api_admin_transactions_get"]["parameters"]["query"]>;
export type OverviewPeriod = NonNullable<
  NonNullable<operations["overview_api_admin_overview_get"]["parameters"]["query"]>["period"]
>;
export type TransactionStatusFilter = NonNullable<TransactionQuery["status"]>;

const BASE = "/api/admin";
const UNSAFE = new Set(["POST", "PUT", "PATCH", "DELETE"]);

// --- CSRF token (memory only) ----------------------------------------------

let csrfToken: string | null = null;

export const setCsrfToken = (token: string | null | undefined) => {
  csrfToken = token ?? null;
};

// --- session-loss broadcast ------------------------------------------------
//
// The session can expire or be revoked from another device at any time. A 401
// from any admin endpoint tells the whole dashboard to fall back to the login
// card, which beats every screen handling it separately.

const LOST_EVENT = "harvestbot:admin-session-lost";

export function onSessionLost(handler: () => void): () => void {
  if (typeof window === "undefined") return () => {};
  const listener = () => handler();
  window.addEventListener(LOST_EVENT, listener);
  return () => window.removeEventListener(LOST_EVENT, listener);
}

const announceSessionLost = () => {
  csrfToken = null;
  if (typeof window !== "undefined") window.dispatchEvent(new Event(LOST_EVENT));
};

// --- transport -------------------------------------------------------------

type Query = Record<string, string | number | boolean | null | undefined>;

type RequestOptions = {
  query?: Query;
  body?: unknown;
  signal?: AbortSignal;
  /** Login failures are the form's business, not a lost session. */
  quiet401?: boolean;
};

const toQueryString = (query?: Query) => {
  if (!query) return "";
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === null || value === undefined || value === "") continue;
    params.set(key, String(value));
  }
  const text = params.toString();
  return text ? `?${text}` : "";
};

const retryAfterOf = (res: Response, body: unknown): number | null => {
  const header = Number(res.headers.get("Retry-After"));
  if (Number.isFinite(header) && header > 0) return header;
  const value = Number((body as Record<string, unknown> | null)?.retry_after);
  return Number.isFinite(value) && value > 0 ? value : null;
};

async function send(method: string, path: string, options: RequestOptions): Promise<Response> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (options.body !== undefined) headers["Content-Type"] = "application/json";
  if (UNSAFE.has(method) && csrfToken) headers["X-CSRF-Token"] = csrfToken;

  return fetch(apiUrl(`${BASE}${path}${toQueryString(options.query)}`), {
    method,
    headers,
    credentials: "include",
    cache: "no-store",
    signal: options.signal,
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
  });
}

const isCsrfFailure = (res: Response, body: unknown) =>
  res.status === 403 && /csrf/i.test(String((body as Record<string, unknown> | null)?.detail ?? ""));

async function request(method: string, path: string, options: RequestOptions = {}): Promise<Response> {
  let res = await send(method, path, options);

  // A page that was open before a deploy (or a tab restored from sleep) can hold
  // a stale CSRF token while the session cookie is still good. Refresh it once
  // from /me and replay, instead of surfacing a confusing 403 to the operator.
  if (UNSAFE.has(method) && res.status === 403) {
    const body = await res.clone().json().catch(() => null);
    if (isCsrfFailure(res, body)) {
      const me = await auth.me();
      if (me.authenticated) res = await send(method, path, options);
    }
  }

  if (res.status === 401 && !options.quiet401) announceSessionLost();
  return res;
}

async function json<T>(method: string, path: string, options: RequestOptions = {}): Promise<T> {
  const res = await request(method, path, options);
  const body = res.status === 204 ? null : await res.json().catch(() => null);
  if (!res.ok) throw new ApiError(res.status, normaliseError(body), retryAfterOf(res, body));
  return body as T;
}

// FastAPI's 422 is {detail: [{loc, msg}, ...]}. Flatten it so ApiError.message
// reads as a sentence instead of "HTTP 422".
function normaliseError(body: unknown): unknown {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (!Array.isArray(detail)) return body;
  const text = detail
    .map((item: { loc?: (string | number)[]; msg?: string }) => {
      const field = item.loc?.filter((part) => part !== "body").join(".");
      return field ? `${field}: ${item.msg}` : item.msg;
    })
    .filter(Boolean)
    .join("; ");
  return { detail: text || "Invalid request." };
}

// --- endpoints -------------------------------------------------------------

export const auth = {
  async me(): Promise<Me> {
    const me = await json<Me>("GET", "/auth/me", { quiet401: true });
    setCsrfToken(me.csrf_token);
    return me;
  },

  async login(input: { email: string; password: string; totp_code?: string }): Promise<Me> {
    const me = await json<Me>("POST", "/auth/login", { body: input, quiet401: true });
    setCsrfToken(me.csrf_token);
    return me;
  },

  async logout(): Promise<void> {
    try {
      await json<void>("POST", "/auth/logout", { quiet401: true });
    } finally {
      setCsrfToken(null);
    }
  },

  logoutAll: () => json<void>("POST", "/auth/logout-all"),

  changePassword: (current_password: string, new_password: string) =>
    json<void>("POST", "/auth/change-password", { body: { current_password, new_password } }),

  sessions: () => json<AdminSession[]>("GET", "/auth/sessions"),
  revokeSession: (id: string) => json<void>("DELETE", `/auth/sessions/${encodeURIComponent(id)}`),

  totpSetup: () => json<TotpSetup>("POST", "/auth/totp/setup"),
  totpEnable: (code: string) => json<void>("POST", "/auth/totp/enable", { body: { code } }),
  totpDisable: (password: string, code: string) =>
    json<void>("POST", "/auth/totp/disable", { body: { password, code } }),
};

export const settings = {
  pricing: () => json<Pricing>("GET", "/settings/pricing"),

  /** Takes effect for checkout immediately; recorded in the audit log. */
  setPricing: (mode: PricingMode, reason?: string) =>
    json<Pricing>("PUT", "/settings/pricing", { body: { mode, reason: reason || null } }),
};

const resellerPath = (id: string) => `/resellers/${encodeURIComponent(id)}`;

export const resellers = {
  list: () => json<ResellerList>("GET", "/resellers"),
  get: (id: string) => json<ResellerDetail>("GET", resellerPath(id)),
  create: (input: ResellerInput) => json<ResellerCreated>("POST", "/resellers", { body: input }),
  update: (id: string, patch: ResellerPatch) => json<ResellerDetail>("PATCH", resellerPath(id), { body: patch }),

  /** Creates the Discord role and invite, or replaces the invite. */
  newInvite: (id: string) => json<ResellerDetail>("POST", `${resellerPath(id)}/invite`),
  /** The old private link stops working. The new one is returned only here. */
  newPortalLink: (id: string) => json<Schemas["PortalLinkOut"]>("POST", `${resellerPath(id)}/portal-key`),

  assignCustomer: (id: string, discord_id: string) =>
    json<ResellerDetail>("POST", `${resellerPath(id)}/referrals`, { body: { discord_id } }),
  creditSale: (id: string, reference_id: string) =>
    json<ResellerDetail>("POST", `${resellerPath(id)}/sales`, { body: { reference_id } }),
  removeSale: (id: string, saleId: number) => json<ResellerDetail>("DELETE", `${resellerPath(id)}/sales/${saleId}`),

  program: () => json<ResellerProgram>("GET", "/resellers/program"),
  setProgram: (input: Schemas["ProgramIn"]) => json<ResellerProgram>("PUT", "/resellers/program", { body: input }),
  sync: () => json<Schemas["SyncOut"]>("POST", "/resellers/sync"),

  payouts: (payout_status?: PayoutStatus) =>
    json<ResellerPayout[]>("GET", "/resellers/payouts", { query: { payout_status } }),
  openPayout: (id: string, method: PayoutMethod, address: string) =>
    json<Schemas["PayoutOut"]>("POST", `${resellerPath(id)}/payouts`, { body: { method, address } }),
  /** Records a payment you have already sent. It does not send crypto. */
  markPaid: (payoutId: number, tx_reference: string) =>
    json<Schemas["PayoutOut"]>("POST", `/resellers/payouts/${payoutId}/pay`, { body: { tx_reference } }),
  rejectPayout: (payoutId: number, reason: string) =>
    json<Schemas["PayoutOut"]>("POST", `/resellers/payouts/${payoutId}/reject`, { body: { reason } }),
};

export const transactions = {
  list: (query: TransactionQuery, signal?: AbortSignal) =>
    json<TransactionPage>("GET", "/transactions", { query: query as Query, signal }),

  get: (id: number) => json<Transaction>("GET", `/transactions/${id}`),

  add: (input: ManualTransactionInput) => json<Transaction>("POST", "/transactions", { body: input }),

  /** "Remove": the row is kept as `voided` so its reference cannot be replayed. */
  remove: (id: number, reason: string) => json<Transaction>("POST", `/transactions/${id}/void`, { body: { reason } }),

  restore: (id: number, reason: string) => json<Transaction>("POST", `/transactions/${id}/restore`, { body: { reason } }),

  /**
   * Downloads the filtered set as CSV. Done with fetch + a blob rather than an
   * <a download> link because the API is a different origin and the session
   * cookie only rides on credentialed fetches.
   */
  async exportCsv(query: Omit<TransactionQuery, "page" | "page_size">): Promise<{ blob: Blob; filename: string; rows: number }> {
    const res = await request("GET", "/transactions/export.csv", { query: query as Query });
    if (!res.ok) {
      const body = await res.json().catch(() => null);
      throw new ApiError(res.status, normaliseError(body), retryAfterOf(res, body));
    }
    const disposition = res.headers.get("Content-Disposition") ?? "";
    const filename = /filename="?([^";]+)"?/i.exec(disposition)?.[1] ?? "transactions.csv";
    return { blob: await res.blob(), filename, rows: Number(res.headers.get("X-Row-Count") ?? 0) };
  },
};

export const overview = {
  get: (period: OverviewPeriod, signal?: AbortSignal) =>
    json<Overview>("GET", "/overview", { query: { period }, signal }),
};

export const audit = {
  list: (query: { page?: number; page_size?: number; action?: string; entity_type?: string; entity_id?: string }, signal?: AbortSignal) =>
    json<AuditPage>("GET", "/audit", { query, signal }),
};

/** Save a Blob the client already holds. */
export function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
