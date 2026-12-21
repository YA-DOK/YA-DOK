/**
 * Shared, privacy-first Sentry options for every Next.js runtime.
 *
 * YA-DOK screens show student conversations about patients, so error reports
 * carry stack traces and the route only: no page text, form values, request
 * bodies, cookies, headers beyond a short allowlist, query strings (OAuth and
 * password-recovery codes travel there), user identity, IP addresses, local
 * variables or console output. No Session Replay. No performance tracing.
 * Disabled unless NEXT_PUBLIC_SENTRY_DSN is set.
 *
 * SDK 11 ignores the old `sendDefaultPii` flag; `dataCollection` is the switch.
 * It is typed as exhaustive, so an SDK update that adds a new kind of data
 * fails the build until we decide on it.
 */
import type { Breadcrumb, ErrorEvent, ExhaustiveDataCollection } from "@sentry/nextjs";

export const DATA_COLLECTION: ExhaustiveDataCollection = {
  userInfo: false,
  cookies: false,
  httpHeaders: {
    request: { allow: ["content-type", "content-length", "accept", "user-agent"] },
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

const SAFE_HEADER = /^(content-type|content-length|accept|user-agent)$/i;

/** Drop "?query" and "#fragment" from anything that looks like a URL or path. */
export function stripQuery<T>(value: T): T {
  if (typeof value !== "string") return value;
  return value.split("#", 1)[0].split("?", 1)[0] as T;
}

export function scrubEvent(event: ErrorEvent): ErrorEvent {
  delete event.user;
  delete event.extra;
  delete event.breadcrumbs;
  if (event.request) {
    delete event.request.data;
    delete event.request.cookies;
    delete event.request.query_string;
    delete event.request.env;
    event.request.url = stripQuery(event.request.url);
    const headers = event.request.headers;
    if (headers) {
      for (const name of Object.keys(headers)) {
        if (!SAFE_HEADER.test(name)) delete headers[name];
      }
    }
  }
  if (event.transaction) event.transaction = stripQuery(event.transaction);
  const nextjs = event.contexts?.nextjs as Record<string, unknown> | undefined;
  if (nextjs) {
    for (const key of Object.keys(nextjs)) {
      if (/request|path|url|route/i.test(key)) nextjs[key] = stripQuery(nextjs[key]);
    }
  }
  if (event.tags) {
    for (const key of Object.keys(event.tags)) {
      event.tags[key] = stripQuery(event.tags[key]);
    }
  }
  for (const exception of event.exception?.values ?? []) {
    for (const frame of exception.stacktrace?.frames ?? []) {
      delete frame.vars;
    }
  }
  return event;
}

/** Breadcrumbs are dropped from events anyway; this keeps them from holding data in memory. */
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
    // Errors only: spans carry URLs and request metadata outside beforeSend.
    tracesSampleRate: 0,
    beforeSend: scrubEvent,
    beforeBreadcrumb: scrubBreadcrumb,
  };
}
