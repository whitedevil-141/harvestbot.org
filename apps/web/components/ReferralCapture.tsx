"use client";

import { useEffect } from "react";
import { captureReferral, codeInAddress, reportClick } from "@/lib/referral";

/** Reloading or going back to a page is not another click on the link. */
function openedByLink(): boolean {
  const [entry] = performance.getEntriesByType("navigation") as PerformanceNavigationTiming[];
  return !entry || entry.type === "navigate";
}

/** Mounted once in the root layout, so a ?ref= link counts on any page. */
export function ReferralCapture() {
  useEffect(() => {
    captureReferral();
    const code = codeInAddress();
    // /join reports its own clicks, as Discord ones.
    if (code && !window.location.pathname.startsWith("/join") && openedByLink()) {
      reportClick("website", code).catch(() => {}); // a lost count is not the visitor's problem
    }
  }, []);
  return null;
}
