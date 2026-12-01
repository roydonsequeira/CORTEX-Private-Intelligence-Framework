"use client";

import { useCallback, useRef, useState } from "react";

import { API_URL } from "./api";
import type { AgentEvent, ModelCapability, TimedEvent } from "./types";

interface StreamState {
  events: TimedEvent[];
  isStreaming: boolean;
  error: string | null;
  sessionId: string | null;
  sendMessage: (message: string, capability: ModelCapability) => Promise<void>;
  reset: () => void;
}

export function useAgentStream(initialSessionId: string | null = null): StreamState {
  const [events, setEvents] = useState<TimedEvent[]>([]);
  const [isStreaming, setIsStreaming] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sessionId, setSessionId] = useState<string | null>(initialSessionId);
  const abortRef = useRef<AbortController | null>(null);

  const append = useCallback((event: AgentEvent) => {
    setEvents((prev) => [...prev, { ...event, at: performance.now() }]);
  }, []);

  const reset = useCallback(() => {
    abortRef.current?.abort();
    setEvents([]);
    setError(null);
    setIsStreaming(false);
  }, []);

  const sendMessage = useCallback(
    async (message: string, capability: ModelCapability) => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      setIsStreaming(true);
      setError(null);
      append({ type: "user", value: message, capability });
      let received = false;
      let finished = false;

      try {
        const response = await fetch(`${API_URL}/chat/stream`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            message,
            session_id: sessionId,
            model_capability: capability
          }),
          signal: controller.signal
        });
        if (!response.ok || !response.body) {
          throw new Error(httpErrorMessage(response.status));
        }
        await parseSse(response.body, (event) => {
          received = true;
          if (event.type === "done" || event.type === "error") {
            finished = true;
          }
          append(event);
          if (event.type === "session_id") {
            setSessionId(event.value);
          }
          if (event.type === "error") {
            setError(event.message);
          }
        });
        if (!finished) {
          throw new Error(
            "The connection to Quietpost closed before the answer finished. " +
              "Check that the API is still running, then try again."
          );
        }
      } catch (exc) {
        if ((exc as Error).name !== "AbortError") {
          const message = describeFailure(exc as Error, received);
          setError(message);
          append({ type: "error", message });
        }
      } finally {
        setIsStreaming(false);
      }
    },
    [append, sessionId]
  );

  return { events, isStreaming, error, sessionId, sendMessage, reset };
}

// fetch() rejects with a bare TypeError ("Failed to fetch") when the API is
// down or the stream breaks; say what that means instead.
function describeFailure(exc: Error, received: boolean): string {
  if (exc.name !== "TypeError") {
    return exc.message;
  }
  return received
    ? "The connection to Quietpost was lost before the answer finished. Try again."
    : // The bundled UI has no API address of its own: it calls the server it came from.
      `Can't reach the Quietpost API at ${API_URL || window.location.origin}. Is "quietpost serve" running?`;
}

function httpErrorMessage(status: number): string {
  switch (status) {
    case 422:
      return "Quietpost could not accept that message: it must be 1 to 8,192 characters.";
    case 429:
      return "Too many requests. Wait a few seconds and try again.";
    case 401:
    case 403:
      return "The Quietpost API refused the request (API key or origin not allowed).";
    case 503:
      return "Quietpost is busy or restarting. Try again in a moment.";
    default:
      return `The Quietpost API returned an error (HTTP ${status}).`;
  }
}

async function parseSse(
  body: ReadableStream<Uint8Array>,
  onEvent: (event: AgentEvent) => void
): Promise<void> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  const emit = (frame: string) => {
    const line = frame.split("\n").find((item) => item.startsWith("data: "));
    if (line) {
      onEvent(JSON.parse(line.slice(6)) as AgentEvent);
    }
  };

  while (true) {
    const { value, done } = await reader.read();
    if (done) {
      break;
    }
    buffer += decoder.decode(value, { stream: true });
    const frames = buffer.split("\n\n");
    buffer = frames.pop() ?? "";
    frames.forEach(emit);
  }
  // A final event without the trailing blank line is still an event.
  buffer += decoder.decode();
  if (buffer.trim()) {
    emit(buffer);
  }
}
