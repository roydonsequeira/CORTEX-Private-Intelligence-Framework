import type { Metadata } from "next";

import { TrustPage } from "@/components/trust/TrustPage";

export const metadata: Metadata = { title: "Trust" };

export default function Trust() {
  return <TrustPage />;
}
