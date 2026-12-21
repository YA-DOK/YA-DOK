/**
 * Shared, privacy-first Sentry options for every Next.js runtime (server, edge,
 * browser), built on allowlists.
 *
 * YA-DOK screens show student conversations about patients. Nothing is removed
 * from an outgoing report: every report is REBUILT from a short list of fields,
 * each checked against the only shape it may have. No free text is sent at all.
 *
 * What a report carries: the error TYPE and a stack trace (file and position, for
 * built chunks, packages and Node itself; Sentry maps them back to our source), the
 * route TEMPLATE (`/sessions/[id]`), the HTTP method, runtime versions,
 * environment, release. Messages are always replaced; an Error subclass may opt
 * in to a fixed public one with a `static publicCode = "judge_timeout"`.
 *
 * Never: page text, form values, bodies, cookies, headers, query strings (OAuth
 * and password-recovery codes travel there), concrete URLs, user identity,
 * local variables, console output, breadcrumbs, sessions, traces, Session Replay.
 *
 * Two layers: `scrubEvent` builds the report, and the privacy gate is the last
 * stop before the network. The gate sends only reports built by `scrubEvent`:
 * the SDK skips `beforeSend` for errors it marks as its own, which can quote
 * anything. Disabled unless NEXT_PUBLIC_SENTRY_DSN is set.
 *
 * `dataCollection` is typed as exhaustive, so an SDK update that adds a new kind
 * of data fails the build until we decide on it.
 */
import type {
  ErrorEvent,
  EventHint,
  Exception,
  ExhaustiveDataCollection,
  StackFrame,
  addIntegration,
} from "@sentry/nextjs";

type Integration = Parameters<typeof addIntegration>[0];

export const REDACTED = "[redacted]";

export const DATA_COLLECTION: ExhaustiveDataCollection = {
  userInfo: false,
  cookies: false,
  httpHeaders: { request: false, response: false },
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

// The only shape each text field may have. None of them admits a sentence, an e-mail
// address, a UUID or non-ASCII text; a value of another shape is left out.
const TYPE_NAME = /^[A-Za-z_$][\w$]{0,79}$/;
const MECHANISM = /^[a-z][\w.]{0,79}$/;
const PUBLIC_CODE = /^[a-z][a-z0-9_]{0,63}$/;
const VERSION = /^[\w.+@/ -]{1,100}$/;
const EVENT_ID = /^[0-9a-f]{32}$/;
const DEBUG_ID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
// `/simulation/[id]`, `/(auth)/login`, `/docs/[...slug]`: words or parameters, never a value.
const ROUTE = /^\/$|^(?:\/(?:[a-z]+(?:[-_][a-z]+)*|\([a-z-]+\)|\[{1,2}(?:\.{3})?[A-Za-z_]+\]{1,2}))+$/;
const BUILT_FILE = /[/.]_?next\/((?:static|server)\/(?:[\w.~()[\]@-]+\/)*[\w.~()[\]@-]+\.m?js)$/;
const PACKAGE_FILE = /\/(node_modules\/(?:[\w.@+-]+\/)+[\w.-]+\.[cm]?js)$/;
const NODE_FILE = /^node:[a-z_/]{1,80}$/;
const METHODS = new Set(["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]);
const LEVELS = new Set(["fatal", "error", "warning", "log", "info", "debug"]);
const SENT_KEYS = [
  "event_id", "timestamp", "level", "platform", "environment", "release", "exception", "message",
  "transaction", "transaction_info", "request", "contexts", "debug_meta",
] as const;

/** Reports built by `scrubEvent`; the gate sends nothing else. */
const CLEAN = new WeakSet<object>();

type Dict = Record<string, unknown>;

function shaped(value: unknown, shape: RegExp): string | undefined {
  return typeof value === "string" && shape.test(value) ? value : undefined;
}

function withoutUndefined<T extends object>(value: T): T {
  return Object.fromEntries(Object.entries(value).filter(([, item]) => item !== undefined)) as T;
}

/** A file we recognise, without host, server path or query string. */
function safeFile(raw: unknown): string | undefined {
  if (typeof raw !== "string" || raw.length > 1000) return undefined;
  if (NODE_FILE.test(raw)) return raw;
  const path = raw.split(/[?#]/, 1)[0].replaceAll("\\", "/").replace(/%5B/gi, "[").replace(/%5D/gi, "]");
  const built = BUILT_FILE.exec(path);
  if (built) return `app:///_next/${built[1]}`;
  return PACKAGE_FILE.exec(path)?.[1];
}

/** Every error in the chain: causes and aggregated errors. */
function errorChain(root: unknown): Error[] {
  const chain: Error[] = [];
  const queue: unknown[] = [root];
  while (queue.length > 0 && chain.length < 50) {
    const error = queue.shift();
    if (!(error instanceof Error) || chain.includes(error)) continue;
    chain.push(error);
    queue.push(error.cause);
    const nested = (error as Error & { errors?: unknown }).errors;
    if (Array.isArray(nested)) queue.push(...nested);
  }
  return chain;
}

function publicCodes(chain: Error[]): Map<string, string> {
  const codes = new Map<string, string>();
  for (const error of chain) {
    const own = Object.hasOwn(error.constructor, "publicCode")
      ? shaped((error.constructor as unknown as { publicCode?: unknown }).publicCode, PUBLIC_CODE)
      : undefined;
    if (own) codes.set(error.name || error.constructor.name, own);
  }
  return codes;
}

/** Files the page really loaded; undefined where there is no page (server, edge). */
function loadedFiles(): Set<string | undefined> | undefined {
  if (typeof document === "undefined") return undefined;
  return new Set(Array.from(document.querySelectorAll("script[src], link[href]"), (element) =>
    safeFile(element.getAttribute("src") ?? element.getAttribute("href"))));
}

/**
 * Where the error happened: recognised files and positions, nothing else.
 *
 * Browsers put the message at the top of `error.stack` and the SDK reads frames from every
 * line of it, so a message with a line like "at PATIENT (https://…/PATIENT.js:1:1)" becomes
 * a frame. Hence: no function names (Sentry restores them from uploaded source maps; without
 * maps they are minified), only files the page loaded, and none that a message quotes.
 */
function cleanFrames(frames: StackFrame[], messages: string): StackFrame[] {
  const loaded = loadedFiles();
  const clean: StackFrame[] = [];
  for (const frame of frames) {
    const filename = safeFile(frame.filename);
    if (!filename || messages.includes(filename.slice(filename.lastIndexOf("/") + 1))) continue;
    if (loaded && !loaded.has(filename)) continue;
    clean.push(withoutUndefined<StackFrame>({
      filename,
      function: "?",
      lineno: position(frame.lineno),
      colno: position(frame.colno),
      in_app: typeof frame.in_app === "boolean" ? frame.in_app : undefined,
      // Lines the server SDK read from the file named above: code, not data.
      context_line: frame.context_line,
      pre_context: frame.pre_context,
      post_context: frame.post_context,
    }));
  }
  return clean;
}

function position(value: unknown): number | undefined {
  return typeof value === "number" && Number.isInteger(value) && value >= 0 && value < 1e7 ? value : undefined;
}

function cleanException(exception: Exception, codes: Map<string, string>, messages: string): Exception {
  const type = shaped(exception.type, TYPE_NAME) ?? "Error";
  const clean: Exception = { type, value: codes.get(type) ?? REDACTED };
  if (exception.stacktrace) {
    clean.stacktrace = { frames: cleanFrames(exception.stacktrace.frames ?? [], messages) };
  }
  if (exception.mechanism) {
    const { type: mechanism, handled, exception_id, parent_id, is_exception_group } = exception.mechanism;
    clean.mechanism = withoutUndefined({
      type: shaped(mechanism, MECHANISM) ?? "generic",
      handled: typeof handled === "boolean" ? handled : undefined,
      exception_id: typeof exception_id === "number" ? exception_id : undefined,
      parent_id: typeof parent_id === "number" ? parent_id : undefined,
      is_exception_group: typeof is_exception_group === "boolean" ? is_exception_group : undefined,
    });
  }
  return clean;
}

/** The route template, from the two places where the SDK puts a template and not a URL. */
function routeTemplate(event: ErrorEvent): string | undefined {
  const fromNext = shaped((event.contexts?.nextjs as Dict | undefined)?.router_path, ROUTE);
  if (fromNext) return fromNext;
  return event.transaction_info?.source === "route" ? shaped(event.transaction, ROUTE) : undefined;
}

/** Build the report from the allowlist. If this throws, the gate lets nothing through. */
export function scrubEvent(event: ErrorEvent, hint?: EventHint): ErrorEvent {
  const chain = errorChain(hint?.originalException);
  const exceptions = event.exception?.values ?? [];
  const messages = [...chain.map((error) => error.message), ...exceptions.map((item) => item.value ?? "")].join("\n");
  const codes = publicCodes(chain);
  const route = routeTemplate(event);
  const method = event.request?.method;
  const images = (event.debug_meta?.images ?? []).flatMap((image) => {
    const code_file = safeFile((image as { code_file?: unknown }).code_file);
    const debug_id = shaped((image as { debug_id?: unknown }).debug_id, DEBUG_ID);
    // Lets Sentry match uploaded source maps; says nothing about the user.
    return image.type === "sourcemap" && code_file && debug_id ? [{ type: "sourcemap" as const, code_file, debug_id }] : [];
  });

  const contexts: Dict = {};
  for (const name of ["runtime", "os"]) {
    const context = event.contexts?.[name] as Dict | undefined;
    if (context) contexts[name] = withoutUndefined({ name: shaped(context.name, VERSION), version: shaped(context.version, VERSION) });
  }

  const clean = withoutUndefined<ErrorEvent>({
    type: undefined,
    event_id: shaped(event.event_id, EVENT_ID),
    timestamp: typeof event.timestamp === "number" ? event.timestamp : undefined,
    level: event.level && LEVELS.has(event.level) ? event.level : undefined,
    platform: event.platform === "node" ? "node" : "javascript",
    environment: shaped(event.environment, VERSION),
    release: shaped(event.release, VERSION),
    exception: event.exception ? { values: exceptions.map((item) => cleanException(item, codes, messages)) } : undefined,
    message: event.message || event.logentry ? REDACTED : undefined,
    transaction: route,
    transaction_info: route ? { source: "route" } : undefined,
    request: event.request
      ? withoutUndefined({ method: method && METHODS.has(method) ? method : undefined, url: route })
      : undefined,
    contexts: contexts as ErrorEvent["contexts"],
    debug_meta: images.length > 0 ? { images } : undefined,
  });
  CLEAN.add(clean);
  return clean;
}

/** The last stop: only clean error reports, in an envelope with our own headers. */
export function privacyGate(): Integration {
  return {
    name: "YadokPrivacyGate",
    setup(client) {
      client.on("beforeEnvelope", (envelope) => {
        const mutable = envelope as unknown as [Dict, Array<[Dict, unknown]>];
        const events = mutable[1].flatMap(([header, payload]): Array<[Dict, unknown]> => {
          if (header.type !== "event" || typeof payload !== "object" || payload === null || !CLEAN.has(payload)) return [];
          const event = Object.fromEntries(SENT_KEYS.filter((key) => key in payload).map((key) => [key, (payload as Dict)[key]]));
          // The SDK's own metadata is dropped; what matters is that Sentry must not store the sender's IP address.
          event.sdk = { name: "sentry.javascript.nextjs", settings: { infer_ip: "never" } };
          return [[{ type: "event" }, event]];
        });
        // An SDK header can repeat an incoming `baggage` header. An envelope without items is not sent.
        mutable[0] = withoutUndefined({ event_id: shaped(mutable[0].event_id, EVENT_ID), sent_at: new Date().toISOString() });
        mutable[1] = events;
      });
    },
  };
}

// Not needed, so not even collected: sessions (sent on every page view), traces, page and console history.
const UNUSED_INTEGRATIONS = new Set([
  "BrowserSession", "ProcessSession", "BrowserTracing", "Breadcrumbs", "Console", "HttpContext", "CultureContext",
]);

/** Our decision, not the caller's: an incoming "sampled" trace never switches tracing on. */
export function tracesSampler(): number {
  return 0;
}

export function sentryOptions() {
  const dsn = process.env.NEXT_PUBLIC_SENTRY_DSN || "";
  return {
    dsn,
    enabled: dsn.length > 0,
    environment: process.env.NEXT_PUBLIC_SENTRY_ENVIRONMENT || process.env.NODE_ENV,
    dataCollection: DATA_COLLECTION,
    integrations: (defaults: Integration[]) => [
      ...defaults.filter((integration) => !UNUSED_INTEGRATIONS.has(integration.name)),
      privacyGate(),
    ],
    tracesSampler,
    // Our trace ids are never attached to requests to other origins.
    tracePropagationTargets: [],
    sendClientReports: false,
    enableLogs: false,
    beforeSend: scrubEvent,
    beforeBreadcrumb: () => null,
    beforeSendLog: () => null,
    beforeSendMetric: () => null,
  };
}
