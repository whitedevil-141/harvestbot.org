import type { Metadata } from "next";
import { JoinPage } from "@/components/JoinPage";

const title = "Join Harvest Bot on Discord";
const description = "Get Harvest Bot, support and updates in our Discord server.";

export const metadata: Metadata = {
  title,
  description,
  openGraph: { title, description, images: ["/og.png"] },
  robots: { index: false, follow: false },
};

export default function Page() {
  return <JoinPage />;
}
