// Remembers which reseller sent this visitor (harvestbot.org/?ref=code) until
// they pay. The API decides whether the code earns anything; the site only
// carries it.

import { ENDPOINTS, apiFetch } from "./api";

const KEY = "hb_ref";
const SEEN_KEY = "hb_ref_seen";
const KEEP_MS = 30 * 24 * 60 * 60 * 1000;

/** The code in this page's address, if it could be one. */
export function codeInAddress(): string | null {
  const code = new URLSearchParams(window.location.search).get("ref")?.trim().toLowerCase();
  return code && /^[a-z0-9_-]{3,32}$/.test(code) ? code : null;
}

/** The most recent link wins, as visitors expect of the one they just clicked. */
export function captureReferral(): void {
  const code = codeInAddress();
  if (!code) return;
  try {
    localStorage.setItem(KEY, JSON.stringify({ code, at: Date.now() }));
  } catch {
    // Storage blocked: the link still works for a purchase made on this page.
  }
}

export function getReferralCode(): string | null {
  try {
    captureReferral();
    const saved = JSON.parse(localStorage.getItem(KEY) ?? "null") as { code?: string; at?: number } | null;
    return saved?.code && Date.now() - (saved.at ?? 0) < KEEP_MS ? saved.code : null;
  } catch {
    return null;
  }
}

/** True the first time this browser opens this link today (UTC, like the API's days). */
function firstToday(link: string, code: string): boolean {
  const today = new Date().toISOString().slice(0, 10);
  const id = `${link}:${code}`;
  try {
    const seen = JSON.parse(localStorage.getItem(SEEN_KEY) ?? "null") as { day?: string; links?: string[] } | null;
    const links = seen?.day === today ? (seen.links ?? []) : [];
    if (links.includes(id)) return false;
    localStorage.setItem(SEEN_KEY, JSON.stringify({ day: today, links: [...links, id] }));
  } catch {
    // Storage blocked: every click looks like a new visitor.
  }
  return true;
}

/** Report a click on a reseller's link. Resolves to their Discord invite, or null for an unknown code. */
export async function reportClick(link: "website" | "discord", code: string): Promise<string | null> {
  const { invite_url } = await apiFetch<{ invite_url: string | null }>(ENDPOINTS.referralClick, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code, link, new_visitor: firstToday(link, code) }),
    keepalive: true, // still sent if the visitor moves on at once
  });
  return invite_url;
}
