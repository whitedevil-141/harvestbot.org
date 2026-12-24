// Remembers which reseller sent this visitor (harvestbot.org/?ref=code) until
// they pay. The API decides whether the code earns anything; the site only
// carries it.

const KEY = "hb_ref";
const KEEP_MS = 30 * 24 * 60 * 60 * 1000;

/** The most recent link wins, as visitors expect of the one they just clicked. */
export function captureReferral(): void {
  const code = new URLSearchParams(window.location.search).get("ref")?.trim().toLowerCase();
  if (!code || !/^[a-z0-9_-]{3,32}$/.test(code)) return;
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
