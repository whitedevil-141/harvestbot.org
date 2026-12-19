// Discord OAuth return-trip helpers shared by /payment and /verify.
//
// These were duplicated, byte for byte apart from finishDiscordCallback, in both
// checkout pages. The security-relevant part is isAllowedReturnUrl: a return URL
// is only followed when it is on this origin or a local dev origin pointing at
// /payment, so a crafted ?state= cannot bounce a buyer (with their Discord id in
// the query string) to an arbitrary site.


export const getStoredDiscordId = () =>
  typeof window !== "undefined" ? localStorage.getItem("discord_id") : null;
export const getStoredDiscordName = () =>
  typeof window !== "undefined" ? localStorage.getItem("discord_name") : null;
export const getStoredDiscordAvatar = () =>
  typeof window !== "undefined" ? localStorage.getItem("discord_avatar") : null;

export const resolveDiscordRedirectUri = () => {
  if (typeof window === "undefined") return "";
  const configured = process.env.NEXT_PUBLIC_DISCORD_REDIRECT_URI;
  if (configured && configured.trim()) return configured.trim();
  if (window.location.hostname === "localhost") {
    return "https://harvestbot.org/payment";
  }
  return `${window.location.origin}/payment`;
};

export const getCleanReturnUrl = () => {
  if (typeof window === "undefined") return "";
  const url = new URL(window.location.href);
  url.searchParams.delete("code");
  url.searchParams.delete("discord_id");
  url.searchParams.delete("discord_name");
  url.searchParams.delete("discord_avatar");
  url.searchParams.delete("state");
  return url.toString();
};

export const isLocalOrigin = (url: URL) =>
  ["localhost", "127.0.0.1", "0.0.0.0"].includes(url.hostname);

export const isAllowedReturnUrl = (url: URL) => {
  if (typeof window === "undefined") return false;
  if (url.origin === window.location.origin) return true;
  return isLocalOrigin(url) && url.pathname.replace(/\/$/, "") === "/payment";
};

export const resolveReturnUrl = () => {
  if (typeof window === "undefined") return "";
  const params = new URLSearchParams(window.location.search);
  const stateParam = params.get("state");
  if (stateParam) {
    try {
      const stateUrl = new URL(stateParam, window.location.origin);
      if (isAllowedReturnUrl(stateUrl)) {
        const hasPlan = stateUrl.searchParams.has("plan");
        const hasAmount = stateUrl.searchParams.has("amount");
        if (hasPlan || hasAmount) return stateUrl.toString();
      }
    } catch {
      // Ignore invalid state values.
    }
  }

  const sessionValue = sessionStorage.getItem("discord_return_url");
  if (sessionValue) {
    try {
      const sessionUrl = new URL(sessionValue, window.location.origin);
      if (isAllowedReturnUrl(sessionUrl)) return sessionUrl.toString();
    } catch {
      // Ignore invalid session values.
    }
  }

  return getCleanReturnUrl();
};

export const setOptionalStorageValue = (key: string, value: string | null) => {
  if (!value) {
    localStorage.removeItem(key);
    return;
  }
  localStorage.setItem(key, value);
};

export const buildDiscordReturnUrl = (
  returnUrl: string,
  identity?: { id?: string; name?: string; avatar?: string }
) => {
  if (!returnUrl) return "";
  try {
    const target = new URL(returnUrl, window.location.origin);
    if (!isAllowedReturnUrl(target)) return "";

    if (target.origin !== window.location.origin && identity?.id) {
      target.searchParams.set("discord_id", identity.id);
      if (identity.name) target.searchParams.set("discord_name", identity.name);
      if (identity.avatar) target.searchParams.set("discord_avatar", identity.avatar);
    }

    return target.toString();
  } catch {
    return "";
  }
};

/**
 * Finish an OAuth round trip: clear the one-shot session keys, then either clean
 * the query string in place or send the browser back to where checkout started.
 *
 * `navigateOnPathChange` is the one behavioural difference between the two
 * checkout pages. /verify must hop to a different path on the same origin (it can
 * be entered from a /payment return URL); /payment only leaves for another origin.
 */
export const finishDiscordCallback = (
  returnUrl: string,
  identity?: { id?: string; name?: string; avatar?: string },
  options: { navigateOnPathChange?: boolean } = {}
) => {
  sessionStorage.removeItem("discord_redirect_uri");
  sessionStorage.removeItem("discord_return_url");

  const targetUrl = buildDiscordReturnUrl(returnUrl, identity);
  if (!targetUrl) {
    window.history.replaceState({}, document.title, window.location.pathname);
    return;
  }

  const target = new URL(targetUrl, window.location.origin);
  const leaves =
    target.origin !== window.location.origin ||
    (options.navigateOnPathChange === true && target.pathname !== window.location.pathname);
  if (leaves) {
    window.location.replace(target.toString());
    return;
  }

  window.history.replaceState({}, document.title, target.toString());
};
