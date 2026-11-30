import type { Metadata } from "next";

import { AgentPage } from "@/components/agent/AgentPage";

// The agent is the start page until Today is built.
export const metadata: Metadata = { title: "Agent" };

export default function Home() {
  return <AgentPage />;
}
