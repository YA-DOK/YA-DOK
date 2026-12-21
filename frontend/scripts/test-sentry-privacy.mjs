// Error reports must never carry chat text, identity, cookies, codes in URLs, concrete paths or frame locals.
// Real SDK: @sentry/nextjs (server runtime) with our options and an in-memory transport; every byte
// the SDK tries to send is searched for markers.
// Run: node --experimental-strip-types scripts/test-sentry-privacy.mjs
import assert from "node:assert/strict";
import * as Sentry from "@sentry/nextjs";
import { DATA_COLLECTION, REDACTED, scrubEvent, scrubSpan, sentryOptions } from "../lib/observability/sentry-options.ts";

const MARK = "SECRET-MARKER-" + "4c1d";
const SESSION_ID = "9d0b6c3e-2222-4c2b-8a77-" + "5e5e5e5e5e5e";

// --- options ------------------------------------------------------------------------------
delete process.env.NEXT_PUBLIC_SENTRY_DSN;
assert.equal(sentryOptions().enabled, false, "disabled without a DSN");
assert.equal(DATA_COLLECTION.userInfo, false);
assert.equal(DATA_COLLECTION.cookies, false);
assert.equal(DATA_COLLECTION.urlQueryParams, false);
assert.equal(DATA_COLLECTION.stackFrameVariables, false);
assert.deepEqual(DATA_COLLECTION.httpBodies, []);

// --- real SDK, in-memory transport ----------------------------------------------------------
process.env.NEXT_PUBLIC_SENTRY_DSN = "https://public@o1.ingest.sentry.io/1";
const sent = [];
const decoder = new TextDecoder();
Sentry.init({
  ...sentryOptions(),
  transport: (options) =>
    Sentry.createTransport(options, async (request) => {
      sent.push(typeof request.body === "string" ? request.body : decoder.decode(request.body));
      return { statusCode: 200 };
    }),
});

class JudgeTimeout extends Error {
  static publicCode = "judge_timeout";
  name = "JudgeTimeout";
}

// 1. An error built from an API response (what the patient-chat client does), with a cause chain.
const apiError = new Error(`Patient chat failed: ${MARK}`, { cause: new TypeError(`detail ${MARK}`) });
Sentry.captureException(apiError);

// 2. Server Component / route handler error through Next.js' own hook, hostile request metadata.
await Sentry.captureRequestError(
  new Error(`render failed for ${MARK}`),
  {
    path: `/simulation/${SESSION_ID}?code=${MARK}`,
    method: "GET",
    headers: {
      referer: `https://app.yadok/reset-password?code=${MARK}`,
      cookie: `sb=${MARK}`,
      authorization: `Bearer ${MARK}`,
      "x-email": `${MARK}@example.com`,
      "x-forwarded-for": "203.0.113.9",
      "content-type": "application/json",
    },
  },
  { routerKind: "App Router", routePath: "/simulation/[id]", routeType: "render" },
);

// 3. A message, console noise and a breadcrumb.
console.error(`console ${MARK}`);
Sentry.addBreadcrumb({ message: `crumb ${MARK}` });
Sentry.captureMessage(`message ${MARK}`);

// 4. An error that declares a public code.
Sentry.captureException(new JudgeTimeout(`judge timed out on ${MARK}`));

// 5. An incoming request that says "sampled": tracing must stay off.
Sentry.continueTrace(
  { sentryTrace: "771a43a4192642f0b136d5159a501700-1234567890abcdef-1", baggage: "sentry-sampled=true,sentry-sample_rate=1" },
  () => Sentry.startSpan({ name: `GET /simulation/${SESSION_ID}?code=${MARK}`, op: "http.server" }, () => undefined),
);

await Sentry.flush(3000);
const wire = sent.join("\n");
assert.ok(sent.length > 0, "expected the SDK to send events");
for (const leak of [MARK, SESSION_ID, "203.0.113.9", "example.com", "Bearer"]) {
  assert.ok(!wire.includes(leak), `leaked ${leak}:\n${wire.slice(0, 3000)}`);
}
assert.ok(!/"type":"span"|"type":"transaction"/.test(wire), "tracing data was sent with tracing off");
assert.ok(wire.includes("judge_timeout"), "public codes are kept");
assert.ok(wire.includes(REDACTED), "other messages are replaced");

// --- unit: what a debugger still gets ---------------------------------------------------------
const kept = scrubEvent(
  {
    transaction: "/simulation/[id]",
    transaction_info: { source: "route" },
    request: { method: "GET", url: `https://app.yadok/simulation/${SESSION_ID}`, headers: { "Content-Type": "application/json", Referer: MARK } },
    exception: { values: [{ type: "Error", value: MARK, stacktrace: { frames: [{ function: "submit", lineno: 3, vars: { text: MARK } }] } }] },
    user: { email: MARK },
    extra: { MARK },
  },
  {},
);
assert.equal(kept.request.url, "/simulation/[id]");
assert.deepEqual(kept.request.headers, { "Content-Type": "application/json" });
assert.equal(kept.exception.values[0].value, REDACTED);
assert.deepEqual(kept.exception.values[0].stacktrace.frames, [{ function: "submit", lineno: 3 }]);
assert.ok(!JSON.stringify(kept).includes(MARK));

const span = scrubSpan({
  trace_id: "t", span_id: "s", name: `GET /simulation/${SESSION_ID}`, start_timestamp: 1, status: "ok", is_segment: true,
  attributes: { "http.route": "/simulation/[id]", "url.full": MARK, "http.request.header.referer": MARK },
});
assert.equal(span.name, "/simulation/[id]");
assert.deepEqual(span.attributes, { "http.route": "/simulation/[id]" });

console.log("sentry privacy (real SDK transport): ok");
