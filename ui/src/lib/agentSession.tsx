"use client";

import { createContext, useContext, useMemo, useState, type ReactNode } from "react";

import { useAgentStream } from "./streaming";
import type { ModelCapability } from "./types";

type AgentSession = ReturnType<typeof useAgentStream> & {
  /** What's typed in the message box but not sent. */
  draft: string;
  setDraft: (draft: string) => void;
  capability: ModelCapability;
  setCapability: (capability: ModelCapability) => void;
};

const AgentSessionContext = createContext<AgentSession | null>(null);

/**
 * The conversation with the agent, kept above the pages: a visit to another
 * page doesn't end it or lose what's typed, and an answer that is still being
 * written keeps arriving. It lives only in this tab.
 */
export function AgentSessionProvider({ children }: { children: ReactNode }) {
  const stream = useAgentStream(null);
  const [draft, setDraft] = useState("");
  const [capability, setCapability] = useState<ModelCapability>("FAST");
  const value = useMemo(
    () => ({ ...stream, draft, setDraft, capability, setCapability }),
    [stream, draft, capability]
  );
  return <AgentSessionContext.Provider value={value}>{children}</AgentSessionContext.Provider>;
}

export function useAgentSession(): AgentSession {
  const session = useContext(AgentSessionContext);
  if (!session) {
    throw new Error("useAgentSession needs an AgentSessionProvider above it.");
  }
  return session;
}
