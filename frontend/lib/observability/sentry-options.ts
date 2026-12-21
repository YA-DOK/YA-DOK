/**
 * Shared, privacy-first Sentry options for every Next.js runtime.
 *
 * YA-DOK screens show student conversations about patients, so error reports
 * carry stack traces and the route only: no page text, form values, request
 * bodies, cookies, auth headers or user identity. No Session Replay.
 * Disabled unless NEXT_PUBLIC_SENTRY_DSN is set.
 */
import type { ErrorEvent } from "@sentry/nextjs";

const SENSITIVE_HEADER = /authorization|cookie|apikey|api-key|forwarded|x-real-ip|x-yadok/i;

export function scrubEvent(event: ErrorEvent): ErrorEvent {
  delete event.user;
  if (event.request) {
    delete event.request.data;
    delete event.request.cookies;
    delete event.request.query_string;
    const headers = event.request.headers;
    if (headers) {
      for (const name of Object.keys(headers)) {
        if (SENSITIVE_HEADER.test(name)) delete headers[name];
      }
    }
  }
  return event;
}

export function sentryOptions() {
  const dsn = process.env.NEXT_PUBLIC_SENTRY_DSN || "";
  return {
    dsn,
    enabled: dsn.length > 0,
    environment: process.env.NEXT_PUBLIC_SENTRY_ENVIRONMENT || process.env.NODE_ENV,
    sendDefaultPii: false,
    tracesSampleRate: 0.1,
    beforeSend: scrubEvent,
  };
}
