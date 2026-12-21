/**
 * Shared, privacy-first Sentry options for every Next.js runtime, built on allowlists.
 *
 * YA-DOK screens show student conversations about patients. Nothing is removed
 * from an outgoing report: every report is REBUILT from a short list of fields
 * known to be safe, and anything not on the list is never sent (also fields a
 * future SDK version adds).
 *
 * A report can carry: the error TYPE and a sanitised stack trace, the route
 * TEMPLATE (`/sessions/[id]`) when the SDK knows it, the HTTP method, three
 * harmless headers, runtime/browser versions, environment, release, trace ids.
 * Error messages are always replaced (API errors and our own strings can quote
 * patient text or codes). An Error subclass may opt in to a fixed public message
 * with a `static publicCode = "..."`.
 *
 * Never: page text, form values, bodies, cookies, Referer, query strings (OAuth
 * and password-recovery codes travel there), concrete URLs, user identity, IP
 * addresses, local variables, console output, breadcrumbs, Session Replay.
 * No performance tracing: our sampler returns 0 even when an incoming request
 * says "sampled", and any span that still appears keeps only its route template.
 * Disabled unless NEXT_PUBLIC_SENTRY_DSN is set.
 *
 * SDK 11 ignores the old `sendDefaultPii` flag; `dataCollection` is the switch.
 * It is typed as exhaustive, so an SDK update that adds a new kind of data
 * fails the build until we decide on it.
 */
import type {
  Breadcrumb,
  ErrorEvent,
  EventHint,
  Exception,
  ExhaustiveDataCollection,
  NodeOptions,
  StackFrame,
} from "@sentry/nextjs";

/** The span shape `beforeSendSpan` receives (span streaming, the SDK 11 default). */
type StreamedSpanJSON = Parameters<NonNullable<NodeOptions["beforeSendSpan"]>>[0];

export const REDACTED = "[redacted]";

const SAFE_HEADERS = ["content-type", "content-length", "accept"] as const;

export const DATA_COLLECTION: ExhaustiveDataCollection = {
  userInfo: false,
  cookies: false,
  httpHeaders: {
    request: { allow: [...SAFE_HEADERS] },
    response: false,
  },
  httpBodies: [],
  urlQueryParams: false,
  graphQL: { document: false, variables: false },
  genAI: { inputs: false, outputs: false },
  mcp: { inputs: false, outputs: false },
  databaseQueryData: false,
  queues: false,
  stackFrameVariables: false,
  frameContextLines: 5,
};

const EVENT_KEYS = [
  "event_id", "timestamp", "level", "platform", "environment", "release", "dist", "sdk", "fingerprint",
] as const;
const FRAME_KEYS = [
  "filename", "abs_path", "function", "module", "lineno", "colno", "in_app",
  "context_line", "pre_context", "post_context",
] as const;
const MECHANISM_KEYS = ["type", "handled", "synthetic", "exception_id", "parent_id", "is_exception_group", "source"] as const;
const CONTEXT_KEYS: Record<string, readonly string[]> = {
  runtime: ["name", "version"],
  os: ["name", "version"],
  browser: ["name", "version"],
  trace: ["trace_id", "span_id", "parent_span_id", "op", "status", "origin"],
};
// Names that are templates written in our code, never a concrete URL.
const SAFE_NAME_SOURCES = new Set(["route", "component", "task", "custom"]);
const SAFE_SPAN_ATTRIBUTES = new Set([
  "sentry.op", "sentry.origin", "sentry.source", "sentry.environment", "sentry.release",
  "sentry.sdk.name", "sentry.sdk.version", "sentry.segment.id",
  "http.request.method", "http.response.status_code", "http.route", "next.route",
]);

type Dict = Record<string, unknown>;

function pick<T extends object>(source: T | undefined, keys: readonly string[]): Partial<T> {
  const out: Dict = {};
  if (!source || typeof source !== "object") return out as Partial<T>;
  for (const key of keys) {
    if (key in source) out[key] = (source as Dict)[key];
  }
  return out as Partial<T>;
}

/** Fixed public messages, by error name, for every error in the cause chain that declares one. */
function publicCodes(hint: EventHint | undefined): Map<string, string> {
  const codes = new Map<string, string>();
  const seen = new Set<unknown>();
  let error: unknown = hint?.originalException;
  while (error instanceof Error && !seen.has(error)) {
    seen.add(error);
    const own = Object.prototype.hasOwnProperty.call(error.constructor, "publicCode")
      ? (error.constructor as unknown as { publicCode?: unknown }).publicCode
      : undefined;
    if (typeof own === "string") codes.set(error.name || error.constructor.name, own);
    error = (error as Error & { cause?: unknown }).cause;
  }
  return codes;
}

function cleanException(exception: Exception, codes: Map<string, string>): Exception {
  const type = typeof exception.type === "string" ? exception.type : "Error";
  const clean: Exception = { type, value: codes.get(type) ?? REDACTED };
  if (exception.stacktrace) {
    clean.stacktrace = {
      frames: (exception.stacktrace.frames ?? []).map((frame) => pick<StackFrame>(frame, FRAME_KEYS) as StackFrame),
    };
  }
  if (exception.mechanism) {
    clean.mechanism = pick(exception.mechanism, MECHANISM_KEYS) as Exception["mechanism"];
  }
  return clean;
}

function safeTransaction(event: ErrorEvent): string | undefined {
  const source = event.transaction_info?.source;
  if (typeof event.transaction === "string" && source && SAFE_NAME_SOURCES.has(source)) {
    return event.transaction;
  }
  return undefined;
}

/** Rebuild an error event from the allowlist. Nothing outside it is ever sent. */
export function scrubEvent(event: ErrorEvent, hint?: EventHint): ErrorEvent {
  const clean = pick(event, EVENT_KEYS) as ErrorEvent;
  clean.type = undefined;
  const codes = publicCodes(hint);
  if (event.exception?.values) {
    clean.exception = { values: event.exception.values.map((exception) => cleanException(exception, codes)) };
  }
  const transaction = safeTransaction(event);
  if (transaction) {
    clean.transaction = transaction;
    clean.transaction_info = event.transaction_info?.source ? { source: event.transaction_info.source } : undefined;
  }
  if (event.request) {
    const headers: Record<string, string> = {};
    for (const [name, value] of Object.entries(event.request.headers ?? {})) {
      if ((SAFE_HEADERS as readonly string[]).includes(name.toLowerCase())) headers[name] = value;
    }
    clean.request = { method: event.request.method, headers, ...(transaction ? { url: transaction } : {}) };
  }
  if (event.contexts) {
    const contexts: Dict = {};
    for (const [name, keys] of Object.entries(CONTEXT_KEYS)) {
      const context = event.contexts[name];
      if (context && typeof context === "object") contexts[name] = pick(context, keys);
    }
    clean.contexts = contexts as ErrorEvent["contexts"];
  }
  return clean;
}

/** Spans are not sampled (see tracesSampler); if one ever is, only its route template survives. */
export function scrubSpan(span: StreamedSpanJSON): StreamedSpanJSON {
  const attributes: Dict = {};
  for (const [key, value] of Object.entries(span.attributes ?? {})) {
    if (SAFE_SPAN_ATTRIBUTES.has(key)) attributes[key] = value;
  }
  const route = attributes["http.route"] ?? attributes["next.route"];
  const op = attributes["sentry.op"];
  const name = typeof route === "string" ? route : typeof op === "string" ? op : "span";
  return { ...span, name, attributes: attributes as StreamedSpanJSON["attributes"], links: undefined };
}

/** Our decision, not the caller's: an incoming "sampled" trace never switches tracing on. */
export function tracesSampler(): number {
  return 0;
}

/** Breadcrumbs are never sent; this keeps them from holding data in memory. */
export function scrubBreadcrumb(): Breadcrumb | null {
  return null;
}

export function sentryOptions() {
  const dsn = process.env.NEXT_PUBLIC_SENTRY_DSN || "";
  return {
    dsn,
    enabled: dsn.length > 0,
    environment: process.env.NEXT_PUBLIC_SENTRY_ENVIRONMENT || process.env.NODE_ENV,
    dataCollection: DATA_COLLECTION,
    tracesSampler,
    // Our trace ids are never attached to requests to other origins.
    tracePropagationTargets: [],
    sendClientReports: false,
    enableLogs: false,
    beforeSend: scrubEvent,
    beforeSendSpan: scrubSpan,
    beforeBreadcrumb: scrubBreadcrumb,
    beforeSendLog: () => null,
    beforeSendMetric: () => null,
  };
}
