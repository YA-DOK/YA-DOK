import { createClient } from "@/lib/supabase/client";
import type { CommittedReply } from "./voice-conversation";
import { VoiceRequestError } from "./voice-realtime";
const apiBase = (process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000").replace(/\/+$/, "");

async function request(sessionId: string, endpoint: "transcribe" | "speak" | "realtime-token", body: BodyInit | null, mime: string, signal: AbortSignal, turnId: string) {
  const {data, error} = await createClient().auth.getSession();
  signal.throwIfAborted();
  if (error || !data.session?.access_token) throw new VoiceRequestError(401, "Sign in again to use voice.");
  const res = await fetch(`${apiBase}/api/v1/simulation/sessions/${encodeURIComponent(sessionId)}/voice/${endpoint}${endpoint === "speak" ? "?stream_audio=true" : ""}`, {
    method:"POST", body, signal, cache:"no-store",
    headers:{Authorization:`Bearer ${data.session.access_token}`, "Content-Type":mime, "X-YADOK-Voice-Consent":"1", "X-YADOK-Turn-ID":turnId},
  });
  if (!res.ok) {
    let detail: unknown;
    try { detail=(await res.json()).detail; } catch { /* no HTML or raw provider body */ }
    const message = typeof detail === "object" && detail && "message" in detail ? detail.message : detail;
    throw new VoiceRequestError(res.status, typeof message === "string" ? message : `Voice request failed (HTTP ${res.status}).`);
  }
  return res;
}
export async function realtimeToken(sessionId: string, signal: AbortSignal, turnId: string): Promise<string> {
  const res = await request(sessionId, "realtime-token", null, "application/json", signal, turnId);
  const data = await res.json();
  if (typeof data?.token !== "string" || !data.token) throw new Error("Realtime recognition unavailable.");
  return data.token;
}
export async function transcribeVoice(sessionId: string, wav: ArrayBuffer, signal: AbortSignal, turnId: string, diagnose?: (field:string, value:string)=>void): Promise<string> {
  const res=await request(sessionId,"transcribe",wav,"audio/wav",signal,turnId);
  const data: unknown=await res.json();
  if (!data || typeof data!=="object" || !("text" in data) || typeof data.text!=="string") throw new Error("Invalid transcript response.");
  diagnose?.("batch model reported by backend", "model" in data && data.model === "scribe_v2_medical" ? data.model : "unreported/unknown");
  return data.text;
}
export async function synthesizeVoice(reply: CommittedReply, signal: AbortSignal, turnId: string): Promise<ReadableStream<Uint8Array>> {
  const res=await request(reply.sessionId,"speak",JSON.stringify({client_message_id:reply.client_message_id,content:reply.content}),"application/json",signal,turnId);
  if (res.headers.get("content-type")?.split(";")[0].trim().toLowerCase()!=="audio/mpeg") throw new Error("Invalid audio format.");
  if (!res.body) throw new Error("Streaming audio response is unavailable.");
  return res.body;
}
