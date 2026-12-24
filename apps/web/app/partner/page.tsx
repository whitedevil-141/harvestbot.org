import type { Metadata } from "next";
import { PartnerPage } from "@/components/partner/PartnerPage";

export const metadata: Metadata = {
  title: "Partner page – Harvest Bot",
  robots: { index: false, follow: false },
  // The private key is in the address: never pass it on to other sites.
  referrer: "no-referrer",
};

export default function Page() {
  return <PartnerPage />;
}
