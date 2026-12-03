"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { createClient } from "@/lib/supabase/client";
import type { CommittedReply } from "../voice/voice-conversation";

export type F04Message = {
  client_message_id?: string | null;
  role: "student" | "patient";
  content: string;
};

type F04PatientReply = {
  reply: string;
  client_message_id: string;
};

const apiBase = (
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000"
).replace(/\/+$/, "");

function describeApiError(body: unknown, status: number): string {
  if (status === 401) return "Your login has expired. Please sign in again.";
  if (body && typeof body === "object") {
    const data = body as Record<string, unknown>;
    if (typeof data.detail === "string") return data.detail;
    if (data.detail && typeof data.detail === "object") {
      const detail = data.detail as Record<string, unknown>;
      if (typeof detail.message === "string") {
        return typeof detail.code === "string"
          ? `${detail.code}: ${detail.message}`
          : detail.message;
      }
    }
  }
  return `Patient chat request failed (HTTP ${status}).`;
}

async function patientChatApi<T>(
  sessionId: string,
  method: "GET" | "POST",
  body?: { client_message_id: string; content: string },
  turnId?: string,
): Promise<T> {
  const supabase = createClient();
  const { data, error: authError } = await supabase.auth.getSession();
  if (authError || !data.session?.access_token) {
    throw new Error("Sign in again to use patient chat.");
  }

  const response = await fetch(
    `${apiBase}/api/v1/simulation/sessions/${encodeURIComponent(sessionId)}/messages`,
    {
      method,
      headers: {
        Authorization: `Bearer ${data.session.access_token}`,
        ...(body ? { "Content-Type": "application/json" } : {}),
        ...(turnId ? { "X-YADOK-Turn-ID": turnId } : {}),
      },
      ...(body ? { body: JSON.stringify(body) } : {}),
      cache: "no-store",
    },
  );

  const raw = await response.text();
  let parsed: unknown = null;
  try {
    parsed = raw ? JSON.parse(raw) : null;
  } catch {
    // Never display an HTML error page containing arbitrary server data.
  }
  if (!response.ok) throw new Error(describeApiError(parsed, response.status));
  return parsed as T;
}

// F04 reads and writes the *same pinned F03 session*; no parallel session is created.
export function useF04PatientChat(sessionId: string | undefined) {
  const [messages, setMessages] = useState<F04Message[]>([]);
  const [draft, setDraft] = useState("");
  const [loading, setLoading] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const sendingLock = useRef<object | null>(null);
  const sessionGeneration = useRef(0);
  // Reuse a message ID after an uncertain network failure to avoid double writes.
  const pending = useRef<{ sessionId: string; content: string; id: string } | null>(null);
  const currentSessionId = useRef(sessionId);
  currentSessionId.current = sessionId;


  const [historyError, setHistoryError] = useState("");
  const historyRevision = useRef(0);
  const historyLoadedFor = useRef<string | undefined>(undefined);

  const historyFlight = useRef<{
    sessionId: string;
    revision: number;
    promise: Promise<void>;
  } | null>(null);

  // Coalesce identical history requests and reject stale results.
  const refresh = useCallback((): Promise<void> => {
    if (
      !sessionId ||
      currentSessionId.current !== sessionId ||
      sendingLock.current
    ) {
      return Promise.resolve();
    }

    const revision = historyRevision.current;
    const active = historyFlight.current;

    if (
      active?.sessionId === sessionId &&
      active.revision === revision
    ) {
      return active.promise;
    }

    const isCurrent = () =>
      currentSessionId.current === sessionId &&
      historyRevision.current === revision;

    const flight = {
      sessionId,
      revision,
      promise: Promise.resolve(),
    };

    historyFlight.current = flight;
    setLoading(true);
    setHistoryError("");

    flight.promise = (async () => {
      try {
        const saved = await patientChatApi<F04Message[]>(
          sessionId,
          "GET"
        );

        if (!Array.isArray(saved)) {
          throw new Error("Invalid saved chat response.");
        }

        if (isCurrent() && !sendingLock.current) {
          setMessages(saved);
          historyLoadedFor.current = sessionId;
        }
      } catch (cause) {
        if (isCurrent()) {
          setHistoryError(
            cause instanceof Error
              ? cause.message
              : "Could not load saved messages."
          );
        }
      } finally {
        if (historyFlight.current === flight) {
          historyFlight.current = null;
        }

        if (isCurrent()) {
          setLoading(false);
        }
      }
    })();

    return flight.promise;
  }, [sessionId]);

  useEffect(() => {
    sessionGeneration.current += 1;
    sendingLock.current = null;
    historyRevision.current += 1;
    historyLoadedFor.current = undefined;

    setMessages([]);
    setDraft("");
    setError("");
    setHistoryError("");
    setLoading(false);
    setSending(false);

    pending.current = null;

    if (sessionId) {
      void refresh();
    }

    return () => {
      sessionGeneration.current += 1;
      sendingLock.current = null;
      historyRevision.current += 1;
    };
  }, [sessionId, refresh]);

  // The voice controller shares this exact send path and receives the canonical ID.
  const sendContent = useCallback(
    async (rawContent: string, canSend: boolean, turnId?: string): Promise<CommittedReply | null> => {
      const content = rawContent.trim();
      if (!sessionId || !content || content.length > 1000 || sendingLock.current || currentSessionId.current !== sessionId) return null;
      if (!canSend) {
        setError("Patient chat requires an active, unpaused session.");
        return null;
      }
      const lock = {};
      const generation = sessionGeneration.current;
      sendingLock.current = lock;
      const isCurrent = () => currentSessionId.current === sessionId && sessionGeneration.current === generation && sendingLock.current === lock;
      historyRevision.current += 1;
      setSending(true);
      setLoading(false);
      setError("");
      setHistoryError("");
      const retrying = pending.current?.sessionId === sessionId && pending.current?.content === content;
      if (!retrying) pending.current = { id: turnId ?? crypto.randomUUID(), content, sessionId };
      const messageId = pending.current!.id;
      const reconcile = historyLoadedFor.current !== sessionId || Boolean(retrying);
      let refreshAfterFailure = false;
      try {
        const result = await patientChatApi<F04PatientReply>(sessionId, "POST", {client_message_id:messageId, content}, turnId);
        if (typeof result?.reply !== "string" || !result.reply.trim() || result.client_message_id !== messageId) throw new Error("Invalid patient reply.");
        if (!isCurrent()) return null;
        pending.current = null;
        setDraft("");
        const committed: CommittedReply = {sessionId,client_message_id:messageId,content,reply:result.reply};
        const pair: F04Message[] = [{role:"student",content,client_message_id:messageId},{role:"patient",content:result.reply,client_message_id:messageId}];
        // Normal path: no extra GET. Uncertain retry or incomplete initial history:
        // reconcile while locked rather than append duplicates or race the next turn.
        if (!reconcile) setMessages(current => [...current,...pair]);
        else {
          try {
            const saved = await patientChatApi<F04Message[]>(sessionId,"GET");
            if (!Array.isArray(saved)) throw new Error("Invalid saved chat response.");
            if (!isCurrent()) return null;
            setMessages(saved);
            historyLoadedFor.current = sessionId;
          } catch {
            if (!isCurrent()) return null;
            historyLoadedFor.current = undefined;
            if (!retrying) setMessages(current => [...current,...pair]);
            setHistoryError("Reply saved. Refresh chat history to synchronize messages.");
          }
        }
        return committed;
      } catch (cause) {
        if (isCurrent()) {
          setError(cause instanceof Error ? cause.message : "Could not send the message.");
          // Preserve the voice transcript for manual retry using the same ID.
          setDraft(content);
          refreshAfterFailure = historyLoadedFor.current !== sessionId;
        }
        return null;
      } finally {
        if (isCurrent()) {
          sendingLock.current = null;
          setSending(false);
          if (refreshAfterFailure) void refresh();
        }
      }
    }, [sessionId, refresh]
  );
  const send = useCallback(async (canSend: boolean): Promise<boolean> => Boolean(await sendContent(draft, canSend)), [draft,sendContent]);
  const retryRefresh = refresh;
  const dismissSendError = useCallback(() => setError(""), []);
  return { messages, draft, setDraft, loading, sending, error: error || historyError, send, sendContent, retryRefresh, dismissSendError };
}
