"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { Spinner } from "./ui";

/** Static export has no server redirects; old bookmarks are forwarded client side. */
export function Redirect({ to }: { to: string }) {
  const router = useRouter();
  useEffect(() => router.replace(to), [router, to]);
  return (
    <div className="flex items-center justify-center gap-2 py-20 text-[13px] text-adm-mute">
      <Spinner /> Redirecting…
    </div>
  );
}
