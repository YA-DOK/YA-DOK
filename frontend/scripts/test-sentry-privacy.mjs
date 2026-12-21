// Error reports must never carry chat text, identity, cookies, codes in URLs or frame locals.
// Run: node --experimental-strip-types scripts/test-sentry-privacy.mjs
import assert from "node:assert/strict";
import { DATA_COLLECTION, scrubEvent, sentryOptions } from "../lib/observability/sentry-options.ts";

const secret = "my child has a fever";
const event = {
  user: { id: "u1", email: "s@example.com", ip_address: "1.2.3.4" },
  extra: { payload: secret },
  breadcrumbs: [{ category: "console", message: secret }],
  transaction: "/reset-password?code=abc",
  tags: { url: "/auth/callback?code=abc" },
  request: {
    url: "https://app.yadok/auth/callback?code=abc#t",
    query_string: "code=abc",
    data: { content: secret },
    cookies: { "yadok-recovery": "uuid" },
    headers: { cookie: "sb=1", authorization: "Bearer x", "x-forwarded-for": "1.2.3.4", "content-type": "application/json" },
  },
  contexts: { nextjs: { request_path: "/reset-password?code=abc", router_kind: "App Router" } },
  exception: { values: [{ type: "Error", value: "boom", stacktrace: { frames: [{ function: "f", vars: { text: secret } }] } }] },
};

const out = JSON.stringify(scrubEvent(structuredClone(event)));
for (const leak of [secret, "code=abc", "s@example.com", "1.2.3.4", "Bearer", "uuid", "sb=1"]) {
  assert.ok(!out.includes(leak), `leaked ${leak}: ${out}`);
}
assert.ok(out.includes("/auth/callback") && out.includes("application/json") && out.includes("boom"));

assert.equal(DATA_COLLECTION.userInfo, false);
assert.equal(DATA_COLLECTION.cookies, false);
assert.equal(DATA_COLLECTION.urlQueryParams, false);
assert.equal(DATA_COLLECTION.stackFrameVariables, false);
assert.deepEqual(DATA_COLLECTION.httpBodies, []);
const options = sentryOptions();
assert.equal(options.tracesSampleRate, 0);
assert.equal(options.enabled, Boolean(process.env.NEXT_PUBLIC_SENTRY_DSN));
console.log("sentry privacy: ok");
