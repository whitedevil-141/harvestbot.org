"use client";

import { useEffect } from "react";
import { captureReferral } from "@/lib/referral";

/** Mounted once in the root layout, so a ?ref= link counts on any page. */
export function ReferralCapture() {
  useEffect(captureReferral, []);
  return null;
}
