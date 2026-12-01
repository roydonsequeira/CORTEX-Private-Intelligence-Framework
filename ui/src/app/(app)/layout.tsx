import { AppShell } from "@/components/AppShell";
import { AgentSessionProvider } from "@/lib/agentSession";

// The pages inside the shell. The conversation with the agent lives here, above
// the pages, so moving between them doesn't end it.
export default function AppLayout({ children }: { children: React.ReactNode }) {
  return (
    <AgentSessionProvider>
      <AppShell>{children}</AppShell>
    </AgentSessionProvider>
  );
}
