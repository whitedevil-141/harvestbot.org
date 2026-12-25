"use client";

import { useEffect, useState } from "react";
import Image from "next/image";
import { codeInAddress, reportClick } from "@/lib/referral";

const PUBLIC_INVITE = "https://discord.com/invite/ymj4rEHpEV";

/** A reseller's Discord link: counts the click, then opens their invite. */
export function JoinPage() {
  const [invite, setInvite] = useState<string | null>(null);

  useEffect(() => {
    const open = (url: string) => {
      setInvite(url);
      window.location.replace(url);
    };
    const code = codeInAddress();
    // With no usable invite there is still a server to join, so nobody hits a dead end.
    (code ? reportClick("discord", code) : Promise.resolve(null)).then(
      (url) => open(url ?? PUBLIC_INVITE),
      () => open(PUBLIC_INVITE),
    );
  }, []);

  return (
    <main className="flex min-h-dvh flex-col items-center justify-center gap-5 bg-black px-6 text-center text-white">
      <Image src="/logo.png" alt="" width={56} height={56} className="rounded-xl" priority />
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Opening Discord…</h1>
        <p className="mt-2 text-sm text-neutral-400">You are joining the Harvest Bot server.</p>
      </div>
      {/* Browsers inside other apps can block the automatic step. */}
      {invite && (
        <a
          href={invite}
          className="rounded-full bg-[#23f8ff] px-6 py-3 text-sm font-semibold text-black transition-opacity hover:opacity-90"
        >
          Open Discord
        </a>
      )}
    </main>
  );
}
