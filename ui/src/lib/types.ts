export type ModelCapability = "FAST" | "REASONING";

export type AgentEvent =
  // "user" is a client-only event: the message the operator sent, and the model
  // choice it was sent with. The server never emits it; the streaming hook
  // inserts it so the transcript can show both sides of the conversation.
  | { type: "user"; value: string; capability: ModelCapability }
  | { type: "session_id"; value: string }
  | { type: "plan"; steps: string[] }
  | { type: "step_start"; step: number; description: string }
  | { type: "tool_call"; tool: string; args: Record<string, unknown> }
  | { type: "tool_result"; tool?: string; success: boolean; output: string; error?: string | null }
  | { type: "token"; value: string }
  // Text streamed before a tool call was preamble, not the answer: discard it.
  | { type: "token_reset" }
  | { type: "done"; steps_taken: number }
  | { type: "error"; message: string };

/** An agent event tagged with the client-side time (ms) it arrived. */
export type TimedEvent = AgentEvent & { at: number };

export interface AgentState {
  session_id: string;
  user_input: string;
  plan: string[];
  steps_taken: number;
  final_answer: string | null;
  status: "planning" | "executing" | "reflecting" | "complete" | "failed";
}

export interface ToolSchema {
  name: string;
  description: string;
  parameters: Record<string, unknown>;
}

/** GET /health: whether the model server answers, and the model behind each choice. */
export interface HealthResponse {
  status: "healthy" | "degraded" | "unhealthy";
  model_server: boolean;
  model: string | null;
  // Older servers don't send it; the Reasoning choice then uses the chat model.
  reasoning_model?: string | null;
  missing_models: string[];
}

export interface MemorySearchResult {
  id: string;
  content: string;
  metadata: Record<string, unknown>;
  timestamp: string;
  memory_type: string;
}
