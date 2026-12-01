import type { Metadata } from "next";

import { AgentPage } from "@/components/agent/AgentPage";

export const metadata: Metadata = { title: "Agent" };

export default function Agent() {
  return <AgentPage />;
}
