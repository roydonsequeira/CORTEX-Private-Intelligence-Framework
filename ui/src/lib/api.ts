import type { Connections, ConnectionTotals } from "./connections";
import type { BreachList, MailMessage, Mailbox, Newsletters, Organisations, Risky, Waiting } from "./mail";
import type { AgentState, HealthResponse, MemorySearchResult, ToolSchema } from "./types";

// NEXT_PUBLIC_CORTEX_API_URL is the name from before the rename to Quietpost.
const API_URL =
  process.env.NEXT_PUBLIC_QUIETPOST_API_URL ??
  process.env.NEXT_PUBLIC_CORTEX_API_URL ??
  "http://localhost:8000";

/** An answer that isn't a success. Its message is what the API says to do, when it says. */
export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_URL}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {})
    }
  });
  if (!response.ok) {
    const text = await response.text();
    throw new ApiError(response.status, detailOf(text) || `Request failed: ${response.status}`);
  }
  return (response.status === 204 ? undefined : await response.json()) as T;
}

/** The API's errors are JSON with a sentence in "detail". */
function detailOf(text: string): string {
  try {
    const detail: unknown = (JSON.parse(text) as { detail?: unknown }).detail;
    return typeof detail === "string" ? detail : text;
  } catch {
    return text;
  }
}

export const api = {
  chatMessage(message: string, sessionId: string | null): Promise<AgentState> {
    return request<AgentState>("/chat/message", {
      method: "POST",
      body: JSON.stringify({ message, session_id: sessionId })
    });
  },

  health(): Promise<HealthResponse> {
    return request<HealthResponse>("/health");
  },

  listTools(): Promise<ToolSchema[]> {
    return request<ToolSchema[]>("/tools");
  },

  async searchMemory(query: string): Promise<MemorySearchResult[]> {
    const data = await request<{ results: MemorySearchResult[] }>(
      `/memory/search?q=${encodeURIComponent(query)}&types=semantic,episodic&top_k=8`
    );
    return data.results;
  },

  async listSessions(): Promise<string[]> {
    const data = await request<{ sessions: string[] }>("/memory/sessions");
    return data.sessions;
  },

  /** The record of connections, the newest first, from before the entry `before`. */
  connections: (limit: number, before?: number) =>
    request<Connections>(`/connections?limit=${limit}${before === undefined ? "" : `&before=${before}`}`),
  connectionTotals: () => request<ConnectionTotals>("/connections/totals"),

  mailbox: () => request<Mailbox>("/inbox"),
  waiting: () => request<Waiting>("/inbox/waiting"),
  newsletters: () => request<Newsletters>("/inbox/newsletters"),
  organisations: () => request<Organisations>("/inbox/organisations"),
  risky: () => request<Risky>("/inbox/risky"),
  mailMessage: (id: number) => request<MailMessage>(`/inbox/messages/${id}`),

  setDismissed(id: number, dismissed: boolean): Promise<void> {
    return request<void>(`/inbox/waiting/${id}/dismissed`, { method: dismissed ? "PUT" : "DELETE" });
  },

  /** The one request that makes Quietpost connect to another computer. */
  downloadBreachList: () => request<BreachList>("/inbox/breach-list", { method: "POST" })
};

export { API_URL };
