'use client';

import React, { useState, useEffect, useRef } from 'react';
import Image from 'next/image';
import Link from 'next/link';
import {
  ArrowLeft,
  ShieldCheck,
  BadgeCheck,
  CheckCircle2,
  Copy,
  Home,
  MessageCircle,
  Plus,
  Sparkles,
  UserRound,
  Wallet,
  Wrench,
} from 'lucide-react';
import { ENDPOINTS, apiUrl, discordCallbackUrl, discordLoginUrl } from '@/lib/api';
import {
  BINANCE_PAY_ID,
  CHECKOUT_ENABLED,
  CHECKOUT_MAINTENANCE_MESSAGE,
  LTC_ADDRESS,
  LTC_PAYMENT_ENABLED,
  MAX_GIFT_CARDS,
  PLAN_OPTIONS,
  USDT_TRX_ADDRESS,
  isOnSale,
} from '@/lib/payment/constants';
import {
  type StoredLicenseKey,
  clearLicenseKey,
  formatLicenseKeyExpiry,
  loadLicenseKey,
  saveLicenseKey,
} from '@/lib/payment/license-key-storage';

// --- HELPERS ---

const formatUsd = (amount: number) => `$${amount}`;
const normalizePlanToken = (value: string | null | undefined) =>
  (value ?? "").trim().toLowerCase().replace(/[^a-z0-9]/g, "");

const getStoredDiscordId = () =>
  typeof window !== "undefined" ? localStorage.getItem("discord_id") : null;
const getStoredDiscordName = () =>
  typeof window !== "undefined" ? localStorage.getItem("discord_name") : null;
const getStoredDiscordAvatar = () =>
  typeof window !== "undefined" ? localStorage.getItem("discord_avatar") : null;

const resolveDiscordRedirectUri = () => {
  if (typeof window === "undefined") return "";
  const configured = process.env.NEXT_PUBLIC_DISCORD_REDIRECT_URI;
  if (configured && configured.trim()) return configured.trim();
  if (window.location.hostname === "localhost") {
    return "https://harvestbot.org/payment";
  }
  return `${window.location.origin}/payment`;
};

const getCleanReturnUrl = () => {
  if (typeof window === "undefined") return "";
  const url = new URL(window.location.href);
  url.searchParams.delete("code");
  url.searchParams.delete("discord_id");
  url.searchParams.delete("discord_name");
  url.searchParams.delete("discord_avatar");
  url.searchParams.delete("state");
  return url.toString();
};

const isLocalOrigin = (url: URL) =>
  ["localhost", "127.0.0.1", "0.0.0.0"].includes(url.hostname);

const isAllowedReturnUrl = (url: URL) => {
  if (typeof window === "undefined") return false;
  if (url.origin === window.location.origin) return true;
  return isLocalOrigin(url) && url.pathname.replace(/\/$/, "") === "/payment";
};

const resolveReturnUrl = () => {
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

const setOptionalStorageValue = (key: string, value: string | null) => {
  if (!value) {
    localStorage.removeItem(key);
    return;
  }
  localStorage.setItem(key, value);
};

const buildDiscordReturnUrl = (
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

const finishDiscordCallback = (
  returnUrl: string,
  identity?: { id?: string; name?: string; avatar?: string }
) => {
  sessionStorage.removeItem("discord_redirect_uri");
  sessionStorage.removeItem("discord_return_url");

  const targetUrl = buildDiscordReturnUrl(returnUrl, identity);
  if (!targetUrl) {
    window.history.replaceState({}, document.title, window.location.pathname);
    return;
  }

  const target = new URL(targetUrl, window.location.origin);
  if (target.origin !== window.location.origin) {
    window.location.replace(target.toString());
    return;
  }

  window.history.replaceState({}, document.title, target.toString());
};

const getNumeric = (value: unknown): number | null => {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string") {
    const parsed = Number(value.trim());
    if (Number.isFinite(parsed)) return parsed;
  }
  return null;
};

const formatLtc = (value: number) => {
  const trimmed = value.toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
  return trimmed || value.toFixed(6);
};

const extractLtcQuote = (data: unknown) => {
  const record = (data ?? {}) as Record<string, unknown>;
  const candidates = [
    record.ltc_amount,
    record.ltcAmount,
    record.ltc_value,
    record.ltcValue,
    record.ltc,
    record.amount,
    record.value,
    record.result,
  ];
  for (const entry of candidates) {
    const numeric = getNumeric(entry);
    if (numeric !== null) return formatLtc(numeric);
    if (typeof entry === "string" && entry.trim()) return entry.trim();
  }
  return null;
};

// --- CHECKOUT PAGE COMPONENT ---

function CheckoutContent() {
  const [selectedPlanId, setSelectedPlanId] = useState<string>(() => {
    if (typeof window === "undefined") return PLAN_OPTIONS[0].id;
    const params = new URLSearchParams(window.location.search);
    const planParam = params.get("plan");
    const amountParam = getNumeric(params.get("amount"));
    const normalizedPlanParam = normalizePlanToken(planParam);
    const matched = PLAN_OPTIONS.find((p) => {
      const matchesAmount = amountParam !== null && amountParam === p.price;
      const matchesAlias =
        normalizedPlanParam &&
        (normalizePlanToken(p.label) === normalizedPlanParam ||
          p.aliases.some((alias) => normalizePlanToken(alias) === normalizedPlanParam));
      return matchesAmount || matchesAlias;
    });
    return matched?.id ?? PLAN_OPTIONS[0].id;
  });
  
  const [method, setMethod] = useState<"binance_pay" | "gift_card" | "crypto">(() => {
    if (typeof window === "undefined") return "binance_pay";
    const params = new URLSearchParams(window.location.search);
    const paymentParam = params.get("payment");
    if (["binance_pay", "gift_card"].includes(paymentParam ?? "")) {
      return paymentParam as "binance_pay" | "gift_card";
    }
    if (["USDT", "LTC"].includes(paymentParam ?? "")) {
      return "crypto";
    }
    return "binance_pay";
  });
  
  const [coin, setCoin] = useState<"USDT" | "LTC">(() => {
    if (typeof window === "undefined") return "USDT";
    const params = new URLSearchParams(window.location.search);
    const paymentParam = params.get("payment");
    if (paymentParam === "LTC" && LTC_PAYMENT_ENABLED) return "LTC";
    if (paymentParam === "USDT") return "USDT";
    return "USDT";
  });
  
  const [discordId, setDiscordId] = useState<string | null>(() => getStoredDiscordId());
  const [discordName, setDiscordName] = useState<string | null>(() => getStoredDiscordName());
  const [discordAvatar, setDiscordAvatar] = useState<string | null>(() => getStoredDiscordAvatar());
  const [orderId, setOrderId] = useState("");
  const [redeemCodes, setRedeemCodes] = useState<string[]>([""]);
  const [txId, setTxId] = useState("");
  const [existingUsername, setExistingUsername] = useState("");
  const [copiedTarget, setCopiedTarget] = useState<string | null>(null);
  const [ltcQuote, setLtcQuote] = useState<string | null>(null);
  const [quoteStatus, setQuoteStatus] = useState<"idle" | "loading" | "error">("idle");
  const [verifyState, setVerifyState] = useState<{
    status: "idle" | "loading" | "success" | "error";
    message?: string;
    key?: string;
    alreadyVerified?: boolean;
    isExistingUser?: boolean;
  }>({ status: "idle" });
  const [storedKey, setStoredKey] = useState<StoredLicenseKey | null>(null);
  const displayKey = verifyState.key ?? storedKey?.key;
  const copyTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const selectedPlan = PLAN_OPTIONS.find((p) => p.id === selectedPlanId) ?? PLAN_OPTIONS[0];
  const discordAvatarUrl =
    discordId && discordAvatar
      ? `https://cdn.discordapp.com/avatars/${discordId}/${discordAvatar}.png?size=96`
      : null;
  const discordInitial = discordName?.trim().charAt(0).toUpperCase() ?? "D";
  const isDiscordLinked = Boolean(discordId);

  const buildReturnUrl = () => {
    if (typeof window === "undefined") return "";
    const baseUrl = getCleanReturnUrl();
    let url;
    try {
      url = new URL(baseUrl || `${window.location.origin}/payment`);
    } catch {
      url = new URL(`${window.location.origin}/payment`);
    }
    if (!url.searchParams.has("plan")) url.searchParams.set("plan", selectedPlan.label);
    return url.toString();
  };

  // Handle Discord OAuth callback (?code=) or ?discord_id= directly.
  useEffect(() => {
    if (typeof window === "undefined") return;
    const params = new URLSearchParams(window.location.search);

    const discordParam = params.get("discord_id");
    if (discordParam) {
      const discordNameParam = params.get("discord_name");
      const discordAvatarParam = params.get("discord_avatar");
      const storedId = getStoredDiscordId();
      if (storedId && storedId !== discordParam) {
        localStorage.removeItem("discord_name");
        localStorage.removeItem("discord_avatar");
      }
      localStorage.setItem("discord_id", discordParam);
      setOptionalStorageValue("discord_name", discordNameParam);
      setOptionalStorageValue("discord_avatar", discordAvatarParam);
      queueMicrotask(() => {
        setDiscordId(discordParam);
        setDiscordName(discordNameParam || null);
        setDiscordAvatar(discordAvatarParam || null);
      });
      const returnUrl = resolveReturnUrl();
      finishDiscordCallback(returnUrl);
      return;
    }

    const codeParam = params.get("code");
    if (!codeParam) return;

    const redirectUri = resolveDiscordRedirectUri();
    if (!redirectUri) return;
    const callbackUrl = discordCallbackUrl({
      code: codeParam,
      redirectUri,
      returnUrl: resolveReturnUrl(),
    });

    let active = true;
    fetch(callbackUrl.toString())
      .then((res) => res.json())
      .then((data) => {
        if (!active) return;
        const receivedId = data?.discord_id ? String(data.discord_id) : "";
        if (receivedId) {
          localStorage.setItem("discord_id", receivedId);
          setDiscordId(receivedId);

          const receivedName = data?.name ? String(data.name) : "";
          const receivedAvatar = data?.avatar ? String(data.avatar) : "";

          if (receivedName) {
            localStorage.setItem("discord_name", receivedName);
            setDiscordName(receivedName);
          } else {
            localStorage.removeItem("discord_name");
            setDiscordName(null);
          }

          if (receivedAvatar) {
            localStorage.setItem("discord_avatar", receivedAvatar);
            setDiscordAvatar(receivedAvatar);
          } else {
            localStorage.removeItem("discord_avatar");
            setDiscordAvatar(null);
          }
        }
        const returnUrl = resolveReturnUrl();
        finishDiscordCallback(returnUrl, {
          id: receivedId,
          name: data?.name ? String(data.name) : "",
          avatar: data?.avatar ? String(data.avatar) : "",
        });
      })
      .catch(() => {
        if (!active) return;
        const returnUrl = resolveReturnUrl();
        finishDiscordCallback(returnUrl);
      });

    return () => {
      active = false;
    };
  }, []);

  // Reset verify state when changes alter the payment context.
  useEffect(() => {
    queueMicrotask(() => setVerifyState({ status: "idle" }));
  }, [method, coin, selectedPlanId]);

  const updateRedeemCode = (index: number, value: string) =>
    setRedeemCodes((codes) => codes.map((code, i) => (i === index ? value : code)));
  const addRedeemCode = () =>
    setRedeemCodes((codes) => (codes.length < MAX_GIFT_CARDS ? [...codes, ""] : codes));
  const removeRedeemCode = (index: number) =>
    setRedeemCodes((codes) => (codes.length > 1 ? codes.filter((_, i) => i !== index) : codes));

  // Restore a recently issued license key (1h) after a page refresh.
  useEffect(() => {
    queueMicrotask(() => setStoredKey(loadLicenseKey()));
  }, []);

  useEffect(() => {
    if (!storedKey) return;
    const timer = setTimeout(() => {
      clearLicenseKey();
      setStoredKey(null);
    }, Math.max(storedKey.expiresAt - Date.now(), 0));
    return () => clearTimeout(timer);
  }, [storedKey]);

  // Live LTC quote when crypto + LTC.
  useEffect(() => {
    if (method !== "crypto" || coin !== "LTC") {
      queueMicrotask(() => {
        setLtcQuote(null);
        setQuoteStatus("idle");
      });
      return;
    }
    let active = true;
    queueMicrotask(() => {
      if (active) setQuoteStatus("loading");
    });

    fetch(apiUrl(ENDPOINTS.paymentsUsdtToLtc), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ amount: selectedPlan.price }),
    })
      .then((res) => res.json())
      .then((data) => {
        if (!active) return;
        const quote = extractLtcQuote(data);
        if (quote) {
          setLtcQuote(quote);
          setQuoteStatus("idle");
          return;
        }
        setLtcQuote(null);
        setQuoteStatus("error");
      })
      .catch(() => {
        if (!active) return;
        setLtcQuote(null);
        setQuoteStatus("error");
      });

    return () => {
      active = false;
    };
  }, [method, coin, selectedPlan.price]);

  // Sync URL whenever plan, method, or coin changes
  useEffect(() => {
    if (typeof window === "undefined") return;
    
    const paymentParam = method === "crypto" ? coin : method;
    const url = new URL(window.location.href);
    url.searchParams.set("plan", selectedPlan.label.toLowerCase());
    url.searchParams.set("payment", paymentParam);
    window.history.replaceState({}, document.title, url.toString());
  }, [selectedPlanId, method, coin, selectedPlan.label]);

  useEffect(() => {
    return () => {
      if (copyTimer.current) clearTimeout(copyTimer.current);
    };
  }, []);

  const copyToClipboard = async (value: string, label: string) => {
    try {
      await navigator.clipboard.writeText(value);
      setCopiedTarget(label);
      if (copyTimer.current) clearTimeout(copyTimer.current);
      copyTimer.current = setTimeout(() => setCopiedTarget(null), 1500);
    } catch {
      setCopiedTarget(null);
    }
  };

  const startDiscordLogin = async () => {
    const redirectUri = resolveDiscordRedirectUri();
    if (!redirectUri) return;
    const loginUrl = discordLoginUrl();
    const returnUrl = buildReturnUrl();
    if (!returnUrl) return;

    sessionStorage.setItem("discord_return_url", returnUrl);

    try {
      const res = await fetch(loginUrl.toString());
      const data = await res.json().catch(() => ({}));
      const target = typeof data?.url === "string" ? data.url.trim() : "";
      if (!target) return;
      const authUrl = new URL(target);
      authUrl.searchParams.set("redirect_uri", redirectUri);
      authUrl.searchParams.set("state", returnUrl);
      window.location.href = authUrl.toString();
    } catch {
      // Ignore login errors for now.
    }
  };

  const handleDiscordLogout = () => {
    localStorage.removeItem("discord_id");
    localStorage.removeItem("discord_name");
    localStorage.removeItem("discord_avatar");
    clearLicenseKey();
    setStoredKey(null);
    setDiscordId(null);
    setDiscordName(null);
    setDiscordAvatar(null);
  };

  const handleVerify = async () => {
    const storedDiscordId = discordId ?? getStoredDiscordId();
    if (!storedDiscordId) {
      alert("Connect Discord before payment");
      return;
    }

    setVerifyState({ status: "loading" });

    const trimmedExistingUsername = existingUsername.trim();
    const isExistingUser = Boolean(trimmedExistingUsername);
    const payload: Record<string, string | string[]> = {};

    if (trimmedExistingUsername) {
      payload.existing_username = trimmedExistingUsername;
    }

    if (method === "binance_pay") {
      if (!orderId.trim()) {
        setVerifyState({
          status: "error",
          message: "Enter your Binance Pay order ID to continue.",
        });
        return;
      }
      payload.order_id = orderId.trim();
    } else if (method === "gift_card") {
      const codes = redeemCodes.map((code) => code.trim()).filter(Boolean);
      if (codes.length === 0) {
        setVerifyState({
          status: "error",
          message: "Enter your Binance gift card redeem code.",
        });
        return;
      }
      if (new Set(codes.map((code) => code.toLowerCase())).size !== codes.length) {
        setVerifyState({
          status: "error",
          message: "Each gift card code can only be entered once.",
        });
        return;
      }
      payload.redeem_codes = codes;
    } else {
      if (!txId.trim()) {
        setVerifyState({
          status: "error",
          message: "Enter the transaction hash to verify crypto payments.",
        });
        return;
      }
      payload.coin = coin;
      payload.tx_id = txId.trim();
    }

    try {
      const res = await fetch(apiUrl(ENDPOINTS.paymentsVerify), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(() => ({}));
      const verifiedRaw = data?.verified;
      const verified =
        typeof verifiedRaw === "string"
          ? verifiedRaw.trim().toLowerCase() === "true"
          : Boolean(verifiedRaw);
      const statusText = String(data?.status ?? "").toLowerCase();
      const isSuccess = (statusText === "success" && verified) || Boolean(data?.success);
      const alreadyVerified =
        res.status === 409 &&
        typeof data?.detail === "string" &&
        data.detail.toLowerCase().includes("already verified");

      if (isSuccess || alreadyVerified) {
        const webhookRes = await fetch(apiUrl(ENDPOINTS.paymentWebhook), {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ discord_id: storedDiscordId }),
        });

        if (!webhookRes.ok) {
          const webhookData = await webhookRes.json().catch(() => ({}));
          setVerifyState({
            status: "error",
            message:
              webhookData?.detail ||
              "Payment verified, but role assignment failed. Contact support.",
          });
          return;
        }

        const webhookData = await webhookRes.json().catch(() => ({}));
        const roleStatus = webhookData?.status ? String(webhookData.status) : "";
        const baseMessage = isExistingUser
          ? "Extension applied. Your access has been extended."
          : alreadyVerified
            ? "Transaction already verified. Your access is active."
            : "Payment verified. Access is being delivered.";

        const licenseKey = isExistingUser ? undefined : data?.key ? String(data.key) : undefined;
        if (licenseKey) setStoredKey(saveLicenseKey(licenseKey));

        setVerifyState({
          status: "success",
          message: isExistingUser
            ? baseMessage
            : roleStatus
              ? `${baseMessage} ${roleStatus}.`
              : baseMessage,
          key: licenseKey,
          alreadyVerified,
          isExistingUser,
        });
        return;
      }

      setVerifyState({
        status: "error",
        message:
          data?.message ||
          data?.detail ||
          "Verification failed. Double-check the details and try again.",
      });
    } catch {
      setVerifyState({
        status: "error",
        message: "Network error. Please try again in a moment.",
      });
    }
  };

  const amountLabel = (() => {
    if (method === "crypto") {
      if (coin === "USDT") return `${selectedPlan.price} USDT`;
      if (ltcQuote) return `${ltcQuote} LTC`;
      if (quoteStatus === "error") return "Check current LTC rate";
      if (quoteStatus === "loading") return "Fetching LTC quote...";
      return "LTC estimate pending";
    }
    return `${formatUsd(selectedPlan.price)} USDT`;
  })();

  const isVerifyDisabled = isDiscordLinked && verifyState.status === "loading";
  const verifyButtonLabel = !isDiscordLinked
    ? "Connect Discord to continue"
    : verifyState.status === "loading"
      ? "Verifying..."
      : "Verify payment";
  const handlePrimaryAction = isDiscordLinked ? handleVerify : startDiscordLogin;

  const methodLabel =
    method === "binance_pay" ? "Binance Pay" : method === "gift_card" ? "Binance Gift Card" : `Crypto (${coin})`;

  const handleBack = () => {
    window.history.back();
  };

  return (
    <div className="min-h-screen bg-[#0a0a0a] text-neutral-200 font-sans relative selection:bg-[#23f8ff]/30">
      {/* Ambient glow */}
      <div className="absolute inset-0 pointer-events-none overflow-hidden">
        <div className="absolute -top-32 right-[-10%] w-72 h-72 md:w-md md:h-112 bg-[#23f8ff]/10 rounded-full blur-[120px]" />
        <div className="absolute bottom-[-20%] left-[-10%] w-72 h-72 md:w-md md:h-112 bg-purple-500/10 rounded-full blur-[140px]" />
        <div className="absolute top-16 left-1/2 h-52 w-52 -translate-x-1/2 rounded-full bg-[#23f8ff]/5 blur-[120px]" />
      </div>

      <div className="relative z-10">
        {/* Header */}
        <header className="max-w-6xl mx-auto px-4 sm:px-6 lg:px-8 pt-8 lg:pt-10 pb-6 lg:pb-9">
          <div className="flex flex-col gap-5 lg:flex-row lg:items-center lg:justify-between">
            <div>
              <button
                onClick={handleBack}
                className="group inline-flex items-center gap-1.5 text-[11px] sm:text-xs font-bold uppercase tracking-[0.2em] text-neutral-500 hover:text-[#23f8ff] transition-colors"
              >
                <ArrowLeft className="w-3.5 h-3.5 group-hover:-translate-x-1 transition-transform" />
                Back to HarvestBot
              </button>
              <h1 className="mt-3 text-3xl sm:text-4xl md:text-5xl font-bold tracking-tight text-white">
                Payment Gateway
              </h1>
              <p className="mt-3 max-w-xl text-sm sm:text-base text-neutral-400">
                Pick your plan, pay with your preferred method, then verify to unlock access.
              </p>
            </div>
            <div className="flex items-center gap-3 rounded-2xl bg-neutral-900/60 backdrop-blur border border-white/5 px-4 py-2.5 self-start lg:self-auto">
              <ShieldCheck className="h-5 w-5 text-[#23f8ff]" />
              <div>
                <p className="text-sm font-semibold text-white">Secure checkout</p>
                <p className="text-xs text-neutral-500">Your information is encrypted and secure</p>
              </div>
            </div>
          </div>
        </header>

        <main className="max-w-6xl mx-auto px-4 sm:px-6 lg:px-8 pb-14 grid gap-6 lg:gap-9 lg:grid-cols-[1.1fr_0.9fr] items-start">
          {/* LEFT: Plan + Payment method */}
          <section className="space-y-6 lg:space-y-8">
            {/* Step 1 — Plan */}
            <div className="rounded-2xl border border-white/5 bg-neutral-900/40 backdrop-blur px-5 py-5 sm:px-6 sm:py-6">
              <div className="flex items-start justify-between gap-4">
                <div>
                  <p className="text-[10px] sm:text-xs uppercase tracking-[0.2em] text-[#23f8ff] font-bold">
                    Step 1 — Choose plan
                  </p>
                  <h2 className="mt-1.5 text-xl sm:text-2xl font-bold text-white">Access duration</h2>
                </div>
                <Sparkles className="h-5 w-5 text-[#23f8ff] shrink-0 mt-1" />
              </div>
              <div className="mt-5 grid gap-3 sm:grid-cols-2">
                {PLAN_OPTIONS.map((plan) => {
                  const isSelected = selectedPlanId === plan.id;
                  return (
                    <button
                      key={plan.id}
                      type="button"
                      onClick={() => setSelectedPlanId(plan.id)}
                      aria-pressed={isSelected}
                      className={`relative rounded-xl border px-4 py-4 sm:px-5 sm:py-4 text-left transition-all ${
                        isSelected
                          ? "border-[#23f8ff]/50 bg-[#23f8ff]/5 shadow-[0_0_30px_rgba(35,248,255,0.08)]"
                          : "border-white/5 bg-neutral-950/60 hover:border-white/10 hover:bg-white/2"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-3">
                        <div>
                          <p className="text-base sm:text-lg font-bold text-white">{plan.label}</p>
                          <p className="text-xs sm:text-sm text-neutral-500">{plan.days} days access</p>
                        </div>
                        <div className="text-right">
                          <p className={`text-xl sm:text-2xl font-bold ${isSelected ? "text-[#23f8ff]" : "text-white"}`}>
                            {isOnSale(plan) && (
                              <span className="mr-1.5 text-xs sm:text-sm font-medium text-neutral-500 line-through">
                                {formatUsd(plan.originalPrice)}
                              </span>
                            )}
                            {formatUsd(plan.price)}
                          </p>
                          <p className="text-[10px] sm:text-xs text-neutral-500">one time</p>
                        </div>
                      </div>
                      <p className="mt-3 text-xs sm:text-sm text-neutral-400">{plan.tagline}</p>
                      {isSelected && (
                        <div className="mt-3 inline-flex items-center gap-1.5 text-xs sm:text-sm font-semibold text-[#23f8ff]">
                          <CheckCircle2 className="h-3.5 w-3.5 sm:h-4 sm:w-4" />
                          Selected
                        </div>
                      )}
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Step 2 — Payment method */}
            <div className="rounded-2xl border border-white/5 bg-neutral-900/40 backdrop-blur px-5 py-5 sm:px-6 sm:py-6">
              <div className="flex items-start justify-between gap-4">
                <div>
                  <p className="text-[10px] sm:text-xs uppercase tracking-[0.2em] text-[#23f8ff] font-bold">
                    Step 2 — Payment method
                  </p>
                  <h2 className="mt-1.5 text-xl sm:text-2xl font-bold text-white">Select how you want to pay</h2>
                </div>
                <Wallet className="h-5 w-5 text-[#23f8ff] shrink-0 mt-1" />
              </div>

              <div className="mt-5 grid gap-3 md:grid-cols-3">
                {[
                  { id: "binance_pay" as const, title: "Binance Pay", desc: "Send to ID and verify order" },
                  { id: "gift_card" as const, title: "Binance Gift Card", desc: "Redeem code verification" },
                  { id: "crypto" as const, title: "Crypto", desc: "USDT (TRX) or LTC transfer" },
                ].map((option) => {
                  const isSelected = method === option.id;
                  return (
                    <button
                      key={option.id}
                      type="button"
                      onClick={() => setMethod(option.id)}
                      aria-pressed={isSelected}
                      className={`rounded-xl border px-4 py-4 text-left transition-all ${
                        isSelected
                          ? "border-[#23f8ff]/50 bg-[#23f8ff]/5 shadow-[0_0_20px_rgba(35,248,255,0.08)]"
                          : "border-white/5 bg-neutral-950/60 hover:border-white/10 hover:bg-white/2"
                      }`}
                    >
                      <p className={`text-sm font-bold ${isSelected ? "text-white" : "text-neutral-200"}`}>{option.title}</p>
                      <p className="mt-2 text-xs text-neutral-500">{option.desc}</p>
                    </button>
                  );
                })}
              </div>

              <div className="mt-5 rounded-xl border border-white/5 bg-[#050505] px-4 py-4 sm:px-5 sm:py-5">
                {method === "binance_pay" && (
                  <div className="space-y-4">
                    <div className="flex items-center justify-between gap-3">
                      <div>
                        <p className="text-sm font-semibold text-white">Binance Pay ID</p>
                        <p className="text-xs text-neutral-500">Send payment to the ID below.</p>
                      </div>
                      <button
                        type="button"
                        onClick={() => copyToClipboard(BINANCE_PAY_ID, "binance")}
                        className="inline-flex items-center gap-1.5 rounded-full border border-white/10 bg-white/5 hover:bg-white/10 px-3 py-1 text-[11px] font-semibold text-neutral-200 transition-colors"
                      >
                        <Copy className="h-3.5 w-3.5" />
                        {copiedTarget === "binance" ? "Copied" : "Copy"}
                      </button>
                    </div>
                    <div className="rounded-lg border border-white/10 bg-neutral-950/60 px-4 py-2.5 font-mono text-base sm:text-lg font-bold text-[#23f8ff] tracking-wider">
                      {BINANCE_PAY_ID}
                    </div>
                    <ol className="list-decimal pl-5 text-xs sm:text-sm text-neutral-400 space-y-1.5">
                      <li>Open Binance Pay and send {formatUsd(selectedPlan.price)}.</li>
                      <li>Grab the Binance order ID after payment.</li>
                      <li>Paste the order ID in the verification panel.</li>
                    </ol>
                  </div>
                )}

                {method === "gift_card" && (
                  <div className="space-y-4">
                    <div>
                      <p className="text-sm font-semibold text-white">Binance Gift Card</p>
                      <p className="text-xs text-neutral-500">
                        Pay with one or more Binance gift cards and verify the redeem codes.
                      </p>
                    </div>
                    <ol className="list-decimal pl-5 text-xs sm:text-sm text-neutral-400 space-y-1.5">
                      <li>
                        Buy Binance USDT gift cards totaling {formatUsd(selectedPlan.price)}. Use up
                        to {MAX_GIFT_CARDS} cards of any amount, for example{" "}
                        {formatUsd(Math.ceil(selectedPlan.price * 0.3))} +{" "}
                        {formatUsd(selectedPlan.price - Math.ceil(selectedPlan.price * 0.3))}.
                      </li>
                      <li>Locate the redeem code provided by Binance for each card.</li>
                      <li>Paste the redeem codes in the verification panel.</li>
                    </ol>
                  </div>
                )}

                {method === "crypto" && (
                  <div className="space-y-4">
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        onClick={() => setCoin("USDT")}
                        className={`rounded-full border px-4 py-1.5 text-[11px] font-bold transition-all ${
                          coin === "USDT"
                            ? "border-[#23f8ff]/50 bg-[#23f8ff]/5 text-[#23f8ff]"
                            : "border-white/10 bg-neutral-950 text-neutral-500 hover:text-neutral-300"
                        }`}
                      >
                        USDT (TRX)
                      </button>
                      {!LTC_PAYMENT_ENABLED && (
                        <p className="basis-full text-xs font-semibold text-amber-300">
                          LTC temporary disabled
                        </p>
                      )}
                      {LTC_PAYMENT_ENABLED && (
                        <button
                          type="button"
                          onClick={() => setCoin("LTC")}
                          className={`rounded-full border px-4 py-1.5 text-[11px] font-bold transition-all ${
                            coin === "LTC"
                              ? "border-[#23f8ff]/50 bg-[#23f8ff]/5 text-[#23f8ff]"
                              : "border-white/10 bg-neutral-950 text-neutral-500 hover:text-neutral-300"
                          }`}
                        >
                          LTC
                        </button>
                      )}
                    </div>

                    {coin === "USDT" && (
                      <div className="space-y-3">
                        <div className="flex items-center justify-between gap-3">
                          <div>
                            <p className="text-sm font-semibold text-white">USDT (TRX) address</p>
                            <p className="text-xs text-neutral-500">Network: TRON (TRX)</p>
                          </div>
                          <button
                            type="button"
                            onClick={() => copyToClipboard(USDT_TRX_ADDRESS, "usdt")}
                            className="inline-flex items-center gap-1.5 rounded-full border border-white/10 bg-white/5 hover:bg-white/10 px-3 py-1 text-[11px] font-semibold text-neutral-200 transition-colors"
                          >
                            <Copy className="h-3.5 w-3.5" />
                            {copiedTarget === "usdt" ? "Copied" : "Copy"}
                          </button>
                        </div>
                        <div className="rounded-lg border border-white/10 bg-neutral-950/60 px-4 py-2.5 font-mono text-xs sm:text-sm font-semibold text-[#23f8ff] break-all">
                          {USDT_TRX_ADDRESS}
                        </div>
                        <p className="text-xs sm:text-sm text-neutral-400">
                          Send exactly {selectedPlan.price} USDT using TRON (TRX).
                        </p>
                      </div>
                    )}

                    {coin === "LTC" && (
                      <div className="space-y-3">
                        <div className="flex items-center justify-between gap-3">
                          <div>
                            <p className="text-sm font-semibold text-white">LTC address</p>
                            <p className="text-xs text-neutral-500">Network: Litecoin (LTC)</p>
                          </div>
                          <button
                            type="button"
                            onClick={() => copyToClipboard(LTC_ADDRESS, "ltc")}
                            className="inline-flex items-center gap-1.5 rounded-full border border-white/10 bg-white/5 hover:bg-white/10 px-3 py-1 text-[11px] font-semibold text-neutral-200 transition-colors"
                          >
                            <Copy className="h-3.5 w-3.5" />
                            {copiedTarget === "ltc" ? "Copied" : "Copy"}
                          </button>
                        </div>
                        <div className="rounded-lg border border-white/10 bg-neutral-950/60 px-4 py-2.5 font-mono text-xs sm:text-sm font-semibold text-[#23f8ff] break-all">
                          {LTC_ADDRESS}
                        </div>
                        <p className="text-xs sm:text-sm text-neutral-400">
                          Send the LTC equivalent of {formatUsd(selectedPlan.price)}.
                        </p>
                      </div>
                    )}

                    <ol className="list-decimal pl-5 text-xs sm:text-sm text-neutral-400 space-y-1.5">
                      <li>Send the payment on the selected network.</li>
                      <li>Wait for confirmations (usually a few minutes).</li>
                      <li>Paste the transaction hash in the verification panel.</li>
                    </ol>
                  </div>
                )}
              </div>
            </div>
          </section>

          {/* RIGHT: Discord + Summary + Verification */}
          <aside className="space-y-5 lg:space-y-6">
            {/* Step 3 — Discord */}
            <div className="rounded-2xl border border-white/5 bg-neutral-900/60 backdrop-blur px-5 py-5 sm:px-6 sm:py-6">
              <div className="flex items-start justify-between gap-4">
                <div>
                  <p className="text-[10px] sm:text-xs uppercase tracking-[0.2em] text-[#23f8ff] font-bold">
                    Step 3 — Connect Discord
                  </p>
                  <h2 className="mt-1.5 text-xl sm:text-2xl font-bold text-white">Discord access</h2>
                </div>
                <UserRound className="h-5 w-5 text-[#23f8ff] shrink-0 mt-1" />
              </div>
              <p className="mt-3 text-xs sm:text-sm text-neutral-400">
                Link your Discord so we can deliver roles and verification updates.
              </p>
              <div className="mt-4 rounded-xl border border-white/5 bg-[#050505] px-4 py-3">
                <div className="flex flex-wrap items-center gap-3">
                  <div className="flex min-w-0 flex-1 items-center gap-3">
                    {isDiscordLinked ? (
                      <div className="flex items-center gap-2.5 rounded-xl border border-white/5 bg-neutral-950/60 px-3 py-2 text-xs text-neutral-200 min-w-0">
                        {discordAvatarUrl ? (
                          <Image
                            src={discordAvatarUrl}
                            alt="Discord avatar"
                            width={32}
                            height={32}
                            unoptimized
                            className="h-8 w-8 rounded-full border border-white/10 object-cover shrink-0"
                          />
                        ) : (
                          <div className="flex h-8 w-8 items-center justify-center rounded-full border border-white/10 bg-neutral-900 text-[11px] font-bold uppercase text-neutral-300 shrink-0">
                            {discordInitial}
                          </div>
                        )}
                        <div className="min-w-0">
                          <p className="text-[10px] uppercase tracking-[0.2em] text-[#23f8ff] font-bold">
                            Connected
                          </p>
                          <p className="text-sm font-semibold text-white truncate">
                            {discordName ?? "Discord connected"}
                          </p>
                        </div>
                      </div>
                    ) : (
                      <p className="text-xs sm:text-sm text-neutral-400">No Discord linked yet.</p>
                    )}
                  </div>
                  <div className="ml-auto flex shrink-0 items-center gap-2">
                    {!isDiscordLinked && (
                      <button
                        type="button"
                        onClick={startDiscordLogin}
                        className="rounded-full bg-[#23f8ff] hover:bg-[#1edce3] px-4 py-2 text-xs font-bold text-neutral-950 shadow-[0_0_18px_rgba(35,248,255,0.25)] transition-colors"
                      >
                        Connect Discord
                      </button>
                    )}
                    {isDiscordLinked && (
                      <button
                        type="button"
                        onClick={handleDiscordLogout}
                        className="rounded-full border border-white/10 bg-neutral-950 hover:border-red-400/40 hover:text-red-200 px-3 py-2 text-[11px] font-semibold text-neutral-400 transition-colors"
                      >
                        Log out
                      </button>
                    )}
                  </div>
                </div>
              </div>
            </div>

            {/* Step 4 — Payment summary */}
            <div className="rounded-2xl border border-white/5 bg-neutral-900/60 backdrop-blur px-5 py-5 sm:px-6 sm:py-6">
              <div className="flex items-start justify-between gap-4">
                <div>
                  <p className="text-[10px] sm:text-xs uppercase tracking-[0.2em] text-[#23f8ff] font-bold">
                    Step 4 — Verify
                  </p>
                  <h2 className="mt-1.5 text-xl sm:text-2xl font-bold text-white">Payment summary</h2>
                </div>
                <BadgeCheck className="h-5 w-5 text-[#23f8ff] shrink-0 mt-1" />
              </div>

              <div className="mt-5 space-y-3">
                <div className="flex items-center justify-between text-sm">
                  <span className="text-neutral-500">Plan</span>
                  <span className="font-semibold text-white">{selectedPlan.label}</span>
                </div>
                <div className="flex items-center justify-between text-sm">
                  <span className="text-neutral-500">Duration</span>
                  <span className="font-semibold text-white">{selectedPlan.days} days</span>
                </div>
                <div className="flex items-center justify-between text-sm">
                  <span className="text-neutral-500">Payment method</span>
                  <span className="font-semibold text-white">{methodLabel}</span>
                </div>
                <div className="flex items-center justify-between text-sm pt-3 border-t border-white/5">
                  <span className="text-neutral-500">Amount to send</span>
                  <span className="font-bold text-base sm:text-lg text-white">{amountLabel}</span>
                </div>

                {method === "crypto" && coin === "LTC" && (
                  <div className="rounded-lg border border-amber-400/30 bg-amber-500/10 px-3 py-2.5 text-[11px] sm:text-xs text-amber-200 leading-relaxed">
                    {quoteStatus === "loading" && "Fetching live LTC quote..."}
                    {quoteStatus === "error" &&
                      "Live conversion unavailable. Send the current LTC equivalent of the USD price."}
                    {quoteStatus === "idle" && ltcQuote &&
                      "Always send the exact amount of LTC required. Current amount already includes network fees. Sending more or less may result in failed verification."}
                  </div>
                )}
              </div>
            </div>

            {/* Verification details */}
            <div className="rounded-2xl border border-white/5 bg-neutral-900/60 backdrop-blur px-5 py-5 sm:px-6 sm:py-6">
              <h3 className="text-base sm:text-lg font-bold text-white">Verification details</h3>
              <p className="mt-2 text-xs sm:text-sm text-neutral-400">
                Submit the payment details properly to ensure smooth and quick verification.
              </p>

              <div className="mt-4 space-y-3.5">
                <div>
                  <label className="text-xs sm:text-sm font-semibold text-white" htmlFor="existing-username">
                    Existing username <span className="text-neutral-500 font-normal">(optional)</span>
                  </label>
                  <input
                    id="existing-username"
                    type="text"
                    value={existingUsername}
                    onChange={(e) => setExistingUsername(e.target.value)}
                    placeholder="Harvest Bot username to extend"
                    className="mt-2 w-full rounded-lg border border-white/10 bg-[#050505] px-3 py-2.5 text-xs sm:text-sm text-white outline-none placeholder:text-neutral-600 focus:border-[#23f8ff]/50 focus:ring-1 focus:ring-[#23f8ff]/30 transition-all"
                  />
                </div>

                {method === "binance_pay" && (
                  <div>
                    <label className="text-xs sm:text-sm font-semibold text-white" htmlFor="order-id">
                      Binance Pay order ID
                    </label>
                    <input
                      id="order-id"
                      type="text"
                      value={orderId}
                      onChange={(e) => setOrderId(e.target.value)}
                      placeholder="Order ID from Binance Pay"
                      className="mt-2 w-full rounded-lg border border-white/10 bg-[#050505] px-3 py-2.5 text-xs sm:text-sm text-white outline-none placeholder:text-neutral-600 focus:border-[#23f8ff]/50 focus:ring-1 focus:ring-[#23f8ff]/30 transition-all font-mono"
                    />
                  </div>
                )}

                {method === "gift_card" && (
                  <div className="space-y-3">
                    {redeemCodes.map((code, index) => (
                      <div key={index}>
                        <div className="flex items-center justify-between">
                          <label
                            className="text-xs sm:text-sm font-semibold text-white"
                            htmlFor={`redeem-code-${index}`}
                          >
                            {redeemCodes.length > 1
                              ? `Gift card ${index + 1} redeem code`
                              : "Gift card redeem code"}
                          </label>
                          {redeemCodes.length > 1 && (
                            <button
                              type="button"
                              onClick={() => removeRedeemCode(index)}
                              className="text-xs font-semibold text-neutral-400 hover:text-red-300"
                            >
                              Remove
                            </button>
                          )}
                        </div>
                        <input
                          id={`redeem-code-${index}`}
                          type="text"
                          value={code}
                          onChange={(e) => updateRedeemCode(index, e.target.value)}
                          placeholder="Binance gift card code (e.g. A1B2C3D4E5F6G7H8)"
                          className="mt-2 w-full rounded-lg border border-white/10 bg-[#050505] px-3 py-2.5 text-xs sm:text-sm text-white outline-none placeholder:text-neutral-600 focus:border-[#23f8ff]/50 focus:ring-1 focus:ring-[#23f8ff]/30 transition-all font-mono"
                        />
                      </div>
                    ))}
                    {redeemCodes.length < MAX_GIFT_CARDS && (
                      <button
                        type="button"
                        onClick={addRedeemCode}
                        className="inline-flex items-center gap-2 rounded-full border border-white/10 bg-[#050505] px-3 py-1 text-xs font-semibold text-neutral-200 hover:border-[#23f8ff]/40"
                      >
                        <Plus className="h-3.5 w-3.5" />
                        Add another gift card ({redeemCodes.length}/{MAX_GIFT_CARDS})
                      </button>
                    )}
                    <p className="text-xs text-neutral-500">
                      Cards are redeemed as soon as you verify, so their total must reach{" "}
                      {formatUsd(selectedPlan.price)}. Enter all cards at once.
                    </p>
                  </div>
                )}

                {method === "crypto" && (
                  <div>
                    <label className="text-xs sm:text-sm font-semibold text-white" htmlFor="tx-id">
                      Transaction hash (txId)
                    </label>
                    <input
                      id="tx-id"
                      type="text"
                      value={txId}
                      onChange={(e) => setTxId(e.target.value)}
                      placeholder="Paste blockchain transaction hash"
                      className="mt-2 w-full rounded-lg border border-white/10 bg-[#050505] px-3 py-2.5 text-xs sm:text-sm text-white outline-none placeholder:text-neutral-600 focus:border-[#23f8ff]/50 focus:ring-1 focus:ring-[#23f8ff]/30 transition-all font-mono"
                    />
                  </div>
                )}

                <button
                  type="button"
                  onClick={handlePrimaryAction}
                  disabled={isVerifyDisabled}
                  className="w-full rounded-lg bg-[#23f8ff] hover:bg-[#1edce3] px-4 py-3 text-sm font-bold text-neutral-950 transition-all hover:shadow-[0_0_24px_rgba(35,248,255,0.35)] disabled:cursor-not-allowed disabled:opacity-60 disabled:hover:shadow-none"
                >
                  {verifyButtonLabel}
                </button>

                {verifyState.status !== "idle" && verifyState.message && (
                  <div
                    className={`rounded-lg px-4 py-2.5 text-xs sm:text-sm ${
                      verifyState.status === "success"
                        ? "border border-[#23f8ff]/40 bg-[#23f8ff]/10 text-[#9fefff]"
                        : "border border-red-500/40 bg-red-500/10 text-red-200"
                    }`}
                  >
                    {verifyState.message}
                  </div>
                )}

                {!verifyState.isExistingUser && displayKey && (
                    <div className="rounded-lg border border-white/10 bg-[#050505] px-4 py-3">
                      <p className="text-[10px] font-bold uppercase tracking-[0.2em] text-neutral-500">
                        License key
                      </p>
                      <p className="mt-2 break-all font-mono text-xs sm:text-sm text-white">{displayKey}</p>
                      {storedKey && (
                        <p className="mt-1 text-[11px] text-neutral-500">
                          Saved on this device until {formatLicenseKeyExpiry(storedKey.expiresAt)}.
                        </p>
                      )}
                      <button
                        type="button"
                        onClick={() => copyToClipboard(displayKey, "key")}
                        className="mt-3 inline-flex items-center gap-1.5 rounded-full border border-white/10 bg-white/5 hover:bg-white/10 px-3 py-1 text-[11px] font-semibold text-neutral-200 transition-colors"
                      >
                        <Copy className="h-3.5 w-3.5" />
                        {copiedTarget === "key" ? "Copied" : "Copy key"}
                      </button>
                    </div>
                  )}

                {!verifyState.isExistingUser &&
                  (verifyState.status === "success" || Boolean(storedKey)) && (
                  <div className="rounded-lg border border-white/10 bg-[#050505] px-4 py-3 text-xs sm:text-sm text-neutral-300">
                    <p className="text-[10px] font-bold uppercase tracking-[0.2em] text-neutral-500">
                      Setup guide
                    </p>
                    <ol className="mt-2 list-decimal pl-5 space-y-1.5">
                      <li>
                        Download the bot from the home page or{" "}
                        <a
                          href="https://harvestbot.org/download/setup.exe"
                          className="text-[#23f8ff] hover:underline"
                          target="_blank"
                          rel="noreferrer"
                        >
                          https://harvestbot.org/download/setup.exe
                        </a>
                        .
                      </li>
                      <li>
                        Follow the setup tutorial in Discord:{" "}
                        <a
                          href="https://discord.com/channels/1436624981038727281/1475260520386007070"
                          className="text-[#23f8ff] hover:underline"
                          target="_blank"
                          rel="noreferrer"
                        >
                          setup-tutorial channel
                        </a>
                        .
                      </li>
                    </ol>
                  </div>
                )}
              </div>
            </div>

            <div className="rounded-2xl border border-white/5 bg-neutral-900/40 backdrop-blur px-5 py-4 text-xs sm:text-sm text-neutral-400">
              Need help? Message support on Discord with your transaction details.
            </div>
          </aside>
        </main>
      </div>
    </div>
  );
}

function CheckoutMaintenanceScreen() {
  return (
    <main className="relative flex min-h-screen items-center justify-center overflow-hidden bg-[#080a0a] px-5 py-12 text-neutral-100 selection:bg-[#23f8ff]/25">
      <div className="pointer-events-none absolute inset-0">
        <div className="absolute inset-0 opacity-35 [background-image:linear-gradient(rgba(35,248,255,0.035)_1px,transparent_1px),linear-gradient(90deg,rgba(35,248,255,0.035)_1px,transparent_1px)] [background-size:42px_42px]" />
        <div className="absolute left-1/2 top-1/2 h-120 w-120 -translate-x-1/2 -translate-y-1/2 rounded-full bg-[#23f8ff]/8 blur-[150px]" />
        <div className="absolute -bottom-40 -right-28 h-96 w-96 rounded-full bg-amber-400/5 blur-[130px]" />
      </div>

      <section
        role="alert"
        aria-live="polite"
        className="relative z-10 w-full max-w-2xl overflow-hidden rounded-[2rem] border border-white/8 bg-[#0d1010]/90 shadow-[0_30px_100px_rgba(0,0,0,0.65)] backdrop-blur-xl"
      >
        <div className="h-px w-full bg-linear-to-r from-transparent via-[#23f8ff]/70 to-transparent" />
        <div className="px-6 py-8 sm:px-10 sm:py-10">
          <div className="flex items-center justify-between gap-4">
            <Link href="/" className="inline-flex items-center gap-2.5 text-sm font-bold tracking-tight text-white">
              <Image src="/logo.png" alt="" width={28} height={28} className="rounded-lg" priority />
              Harvest<span className="-ml-2.5 text-[#23f8ff]">Bot</span>
            </Link>
            <span className="hidden rounded-full border border-white/8 bg-white/4 px-3 py-1 text-[10px] font-bold uppercase tracking-[0.22em] text-neutral-500 sm:inline-flex">
              Checkout status
            </span>
          </div>

          <div className="mt-12 sm:mt-16">
            <div className="relative flex h-20 w-20 items-center justify-center rounded-2xl border border-[#23f8ff]/20 bg-[#23f8ff]/6 text-[#23f8ff] shadow-[0_0_40px_rgba(35,248,255,0.09)]">
              <span className="absolute -right-1.5 -top-1.5 h-3 w-3 rounded-full border-2 border-[#0d1010] bg-amber-300 shadow-[0_0_12px_rgba(252,211,77,0.7)]" />
              <Wrench className="h-8 w-8" strokeWidth={1.7} />
            </div>

            <p className="mt-8 text-[11px] font-bold uppercase tracking-[0.24em] text-[#23f8ff]">
              Scheduled service pause
            </p>
            <h1 className="mt-3 max-w-xl text-3xl font-bold tracking-[-0.035em] text-white sm:text-5xl">
              Checkout is under maintenance
            </h1>
            <p className="mt-5 max-w-xl text-sm leading-7 text-neutral-400 sm:text-base">
              {CHECKOUT_MAINTENANCE_MESSAGE}
            </p>

            <div className="mt-9 flex flex-col gap-3 sm:flex-row">
              <Link
                href="/"
                className="inline-flex h-11 items-center justify-center gap-2 rounded-xl border border-white/10 bg-white/4 px-5 text-sm font-bold text-neutral-200 transition hover:border-white/20 hover:bg-white/8 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#23f8ff]/50"
              >
                <Home className="h-4 w-4" /> Back to home
              </Link>
              <a
                href="https://discord.com/invite/ymj4rEHpEV"
                target="_blank"
                rel="noreferrer"
                className="inline-flex h-11 items-center justify-center gap-2 rounded-xl border border-white/10 px-5 text-sm font-bold text-neutral-400 transition hover:border-[#23f8ff]/25 hover:text-[#23f8ff] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#23f8ff]/50"
              >
                <MessageCircle className="h-4 w-4" /> Discord support
              </a>
            </div>
          </div>

          <div className="mt-12 flex items-center gap-3 border-t border-white/6 pt-5 text-[11px] uppercase tracking-[0.18em] text-neutral-600 sm:mt-16">
            <span className="h-1.5 w-1.5 rounded-full bg-amber-300" />
            Payment details remain protected
          </div>
        </div>
      </section>
    </main>
  );
}

function CheckoutPage() {
  if (!CHECKOUT_ENABLED) return <CheckoutMaintenanceScreen />;
  return <CheckoutContent />;
}

export default CheckoutPage;
