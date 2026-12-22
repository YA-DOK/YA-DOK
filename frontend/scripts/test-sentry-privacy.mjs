// Error reports must never carry chat text, identity, cookies, codes in URLs, concrete paths or frame locals.
//
// The real SDK of each runtime (server, edge, browser) with our options and its own network
// transport, talking to a local HTTP server that plays Sentry. Everything it receives is searched
// for markers put into every place a leak could come from.
// Run: npm test, or node --experimental-strip-types scripts/test-sentry-privacy.mjs [server|edge|browser]
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { createServer } from "node:http";
import { fileURLToPath } from "node:url";
import { gunzipSync } from "node:zlib";
import { DATA_COLLECTION, REDACTED, scrubEvent, sentryOptions } from "../lib/observability/sentry-options.ts";

const RUNTIMES = {
  server: "../node_modules/@sentry/nextjs/build/esm/index.server.js",
  edge: "../node_modules/@sentry/nextjs/build/esm/edge/index.js",
  // The browser SDK that @sentry/nextjs starts in the page (its own client entry needs a bundler).
  browser: "../node_modules/@sentry/browser/build/npm/esm/prod/index.js",
};
const runtime = process.argv[2];

if (!runtime) {
  unitChecks();
  for (const name of Object.keys(RUNTIMES)) {
    const child = spawnSync(process.execPath, [...process.execArgv, fileURLToPath(import.meta.url), name], { stdio: "inherit" });
    assert.equal(child.status, 0, `${name} runtime failed`);
  }
  console.log("sentry privacy: ok");
} else {
  await runtimeChecks(runtime);
}

async function runtimeChecks(name) {
  const MARK = "SECRETMARKER" + "4c1d";
  const SESSION_ID = "9d0b6c3e-2222-4c2b-8a77-" + "5e5e5e5e5e5e";
  const TRACE_ID = "771a43a4192642f0b136d5159a50" + "1700";
  const received = [];
  const server = createServer((request, response) => {
    const chunks = [];
    request.on("data", (chunk) => chunks.push(chunk));
    request.on("end", () => {
      const raw = Buffer.concat(chunks);
      const body = (request.headers["content-encoding"] === "gzip" ? gunzipSync(raw) : raw).toString("utf8");
      received.push({ head: `${request.method} ${request.url}\n${JSON.stringify(request.headers)}`, body });
      response.end("{}");
    });
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));

  delete process.env.NEXT_PUBLIC_SENTRY_DSN;
  assert.equal(sentryOptions().enabled, false, "disabled without a DSN");
  process.env.NEXT_PUBLIC_SENTRY_DSN = `http://public@127.0.0.1:${server.address().port}/1`;

  if (name === "browser") browserGlobals(`https://app.yadok/simulation/${SESSION_ID}?code=${MARK}`, MARK, TRACE_ID);
  const Sentry = await import(RUNTIMES[name]);
  Sentry.init(sentryOptions());
  const client = Sentry.getClient();
  assert.ok(client.getIntegrationByName("YadokPrivacyGate"), "the gate is installed");
  for (const unused of ["BrowserSession", "ProcessSession", "BrowserTracing"]) {
    assert.equal(client.getIntegrationByName(unused), undefined, `${unused} is off`);
  }

  class JudgeTimeout extends Error {
    static publicCode = "judge_timeout";
    name = "JudgeTimeout";
  }

  // 1. An error built from an API response, with a cause chain and an aggregate.
  Sentry.captureException(new Error(`Patient chat failed: ${MARK}`, { cause: new TypeError(`detail ${MARK}`) }));
  Sentry.captureException(new AggregateError([new Error(MARK)], MARK));

  // 2. A message whose lines look like stack frames, in the formats of all browsers.
  const forged = [
    "Error",
    `    at ${MARK} (https://app.yadok/_next/static/chunks/${MARK}.js:1:1)`,
    `    at async Object.${MARK} [as ${MARK}] (/app/.next/server/chunks/${MARK}.js:1:1)`,
    `    at ${MARK} (node:internal/${MARK})`,
    `${MARK}@https://app.yadok/_next/static/${MARK}.js:1:1`,
    `    at https://app.yadok/simulation/${SESSION_ID}?code=${MARK}:3:4`,
  ].join("\n");
  Sentry.captureException(new Error(forged));
  if (name === "browser") {
    // The stack still quotes a message that was replaced later.
    Sentry.captureException(Object.assign(new Error("x"), { name: `Error ${MARK}`, stack: `${forged}\n    at f (https://app.yadok/_next/static/chunks/loaded1.js:7:8)` }));
  }

  // 3. Things that are not errors.
  Sentry.captureException(`rejected with ${MARK}`);
  Sentry.captureException({ answer: MARK, [MARK]: MARK });
  Sentry.captureMessage(`message ${MARK}`);
  console.error(`console ${MARK}`);
  Sentry.addBreadcrumb({ message: `crumb ${MARK}` });

  // 4. Everything a scope can hold.
  Sentry.withScope((scope) => {
    scope.setUser({ id: MARK, email: `${MARK}@example.com` });
    scope.setTag("answer", MARK);
    scope.setExtra("answer", MARK);
    scope.setContext(MARK, { answer: MARK });
    scope.setTransactionName(`/simulation/${MARK}`);
    scope.setFingerprint([MARK]);
    scope.addAttachment({ filename: `${MARK}.txt`, data: MARK });
    Sentry.captureException(new Error("scoped"));
  });

  // 5. An error the SDK marks as its own skips beforeSend; only the gate stops it.
  client.captureException(new Error(MARK), { data: { __sentry__: true } });

  // 6. Sessions, traces, logs, metrics, feedback.
  Sentry.startSession?.();
  Sentry.captureSession?.(true);
  Sentry.logger?.error?.(MARK);
  Sentry.captureFeedback?.({ message: MARK, email: `${MARK}@example.com` });
  Sentry.captureCheckIn?.({ monitorSlug: MARK, status: "ok" });
  Sentry.continueTrace?.(
    { sentryTrace: `${TRACE_ID}-1234567890abcdef-1`, baggage: `sentry-trace_id=${TRACE_ID},sentry-sampled=true,sentry-sample_rate=1,sentry-user_id=${MARK}` },
    () => {
      Sentry.startSpan({ name: `GET /simulation/${SESSION_ID}?code=${MARK}`, op: "http.server" }, () => {
        Sentry.captureException(new Error("inside a continued trace"));
      });
    },
  );

  // 7. Next.js' own hook, with hostile request metadata (server and edge).
  await Sentry.captureRequestError?.(
    new Error(`render failed for ${MARK}`),
    {
      path: `/simulation/${SESSION_ID}?code=${MARK}`,
      method: "GET",
      headers: {
        referer: `https://app.yadok/reset-password?code=${MARK}`,
        cookie: `sb=${MARK}`,
        authorization: `Bearer ${MARK}`,
        accept: MARK,
        "content-type": `application/${MARK}`,
        "x-forwarded-for": "203.0.113.9",
      },
    },
    { routerKind: "App Router", routePath: "/simulation/[id]", routeType: "render" },
  );

  // 8. An error that declares a public code.
  Sentry.captureException(new JudgeTimeout(`judge timed out on ${MARK}`));

  await Sentry.flush(3000);
  await new Promise((resolve) => setTimeout(resolve, 200));
  server.close();
  server.closeAllConnections();

  const wire = received.map(({ head, body }) => `${head}\n${body}`).join("\n");
  for (const leak of [MARK, SESSION_ID, TRACE_ID, "203.0.113.9", "example.com", "Bearer", "app.yadok"]) {
    const at = wire.indexOf(leak);
    assert.equal(at, -1, `${name} leaked ${leak}: …${wire.slice(Math.max(0, at - 600), at + 200)}…`);
  }
  const events = [];
  for (const { body } of received) {
    const [envelope, ...lines] = body.trim().split("\n").map((line) => JSON.parse(line));
    assert.deepEqual(Object.keys(envelope).sort(), ["event_id", "sent_at"]);
    for (let i = 0; i < lines.length; i += 2) {
      assert.equal(lines[i].type, "event", `${name} sent a ${lines[i].type}`);
      assert.equal(lines[i + 1].sdk.settings.infer_ip, "never");
      events.push(lines[i + 1]);
    }
  }
  const values = events.flatMap((event) => event.exception?.values ?? []);
  assert.ok(events.length >= 8, `${name}: expected the SDK to send events, got ${events.length}`);
  assert.ok(values.some((value) => value.type === "JudgeTimeout" && value.value === "judge_timeout"), "public codes are kept");
  assert.ok(values.some((value) => value.type === "TypeError" && value.value === REDACTED), "causes are kept, redacted");
  if (name === "browser") {
    const frames = values.flatMap((value) => value.stacktrace?.frames ?? []);
    assert.deepEqual(frames, [{ filename: "app:///_next/static/chunks/loaded1.js", function: "?", lineno: 7, colno: 8, in_app: true }]);
  }
  if (Sentry.captureRequestError) {
    assert.ok(events.some((event) => event.request?.url === "/simulation/[id]" && event.request.method === "GET"), "route templates are kept");
  }
  process.exit(0);
}

/** Enough of a page for the real browser SDK to start, observe and send. */
function browserGlobals(href, mark, traceId) {
  const url = new URL(href);
  const listeners = { addEventListener() {}, removeEventListener() {}, dispatchEvent: () => true };
  const define = (key, value) => Object.defineProperty(globalThis, key, { value, configurable: true, writable: true });
  define("window", globalThis);
  define("self", globalThis);
  define("location", { href: url.href, origin: url.origin, pathname: url.pathname, search: url.search, host: url.host });
  define("history", { pushState() {}, replaceState() {}, state: null });
  define("navigator", { userAgent: "Mozilla/5.0 Chrome/140.0.0.0", language: "ar", onLine: true });
  define("document", {
    ...listeners,
    referrer: `https://app.yadok/reset-password?code=${mark}`,
    title: mark,
    visibilityState: "visible",
    readyState: "complete",
    querySelector: (query) => /baggage/.test(query)
      ? { getAttribute: () => `sentry-trace_id=${traceId},sentry-user_id=${mark}` }
      : /sentry-trace/.test(query) ? { getAttribute: () => `${traceId}-1234567890abcdef-1` } : null,
    querySelectorAll: () => ["loaded1", "loaded2"].map((file) => ({
      getAttribute: (key) => key === "src" ? `https://app.yadok/_next/static/chunks/${file}.js?dpl=1` : null,
    })),
    createElement: () => ({ style: {}, appendChild() {}, remove() {} }),
    head: { appendChild() {}, removeChild() {} },
    body: { appendChild() {}, removeChild() {} },
    documentElement: {},
  });
  define("addEventListener", () => {});
  define("removeEventListener", () => {});
}

function unitChecks() {
  for (const key of ["userInfo", "cookies", "urlQueryParams", "stackFrameVariables", "databaseQueryData", "queues"]) {
    assert.equal(DATA_COLLECTION[key], false, key);
  }
  assert.deepEqual(DATA_COLLECTION.httpBodies, []);
  assert.deepEqual(DATA_COLLECTION.httpHeaders, { request: false, response: false });

  // Free text in EVERY field of a full event: none of it survives, wherever it was.
  const text = "Ahmed, 3 years, fever since 2 days";
  const everywhere = {
    ...Object.fromEntries(["event_id", "timestamp", "level", "platform", "environment", "release", "dist", "logger",
      "server_name", "message", "transaction", text].map((key) => [key, text])),
    transaction_info: { source: "route" },
    fingerprint: [text], tags: { [text]: text }, extra: { [text]: text }, user: { email: text },
    breadcrumbs: [{ message: text }], logentry: { message: text, params: [text] },
    sdk: { name: text, version: text, integrations: [text] },
    debug_meta: { images: [{ type: "sourcemap", code_file: text, debug_id: text }] },
    request: { method: text, url: text, query_string: text, data: text, cookies: { a: text }, headers: { Accept: text, "Content-Type": text } },
    contexts: { nextjs: { router_path: `/simulation/${text}`, request_path: text }, trace: { trace_id: text, data: { a: text } }, runtime: { name: text, version: text }, [text]: { a: text } },
    exception: { values: [{
      type: text, value: text, module: text,
      mechanism: { type: text, handled: text, source: text, data: { a: text } },
      stacktrace: { frames: [{ filename: text, abs_path: text, function: text, module: text, lineno: text, context_line: text, vars: { a: text } }] },
    }] },
  };
  const scrubbed = JSON.stringify(scrubEvent(everywhere, {}));
  assert.ok(!/Ahmed|fever/.test(scrubbed), scrubbed);

  // What a debugger still gets.
  const frame = (filename, rest = {}) => ({ filename, function: "submit", lineno: 3, colno: 9, in_app: true, ...rest });
  const kept = scrubEvent({
    contexts: { nextjs: { router_path: "/dashboard/cases/[case_code]", request_path: "/dashboard/cases/SYN-1" } },
    request: { method: "GET", url: "https://app.yadok/dashboard/cases/SYN-1" },
    debug_meta: { images: [{ type: "sourcemap", code_file: "app:///_next/static/chunks/a1.js", debug_id: "9d0b6c3e-2222-4c2b-8a77-5e5e5e5e5e5e" }] },
    exception: { values: [{ type: "TypeError", value: "x", stacktrace: { frames: [
      frame("https://app.yadok/_next/static/chunks/app/simulation/%5Bid%5D/page-1f.js?dpl=77"),
      frame("app:///_next/static/chunks/a1.js"),
      frame("/srv/yadok/.next/server/chunks/ssr/b2.js", { context_line: "submit()" }),
      frame("/srv/yadok/node_modules/next/dist/server/base-server.js"),
      frame("node:internal/process/task_queues"),
      frame("https://app.yadok/simulation/9d0b6c3e?code=1"),
      frame("<anonymous>"),
    ] } }] },
  });
  assert.equal(kept.request.url, "/dashboard/cases/[case_code]");
  assert.deepEqual(kept.exception.values[0].stacktrace.frames.map((f) => f.filename), [
    "app:///_next/static/chunks/app/simulation/[id]/page-1f.js",
    "app:///_next/static/chunks/a1.js",
    "app:///_next/server/chunks/ssr/b2.js",
    "node_modules/next/dist/server/base-server.js",
    "node:internal/process/task_queues",
  ]);
  assert.equal(kept.debug_meta.images[0].code_file, "app:///_next/static/chunks/a1.js");
  for (const concrete of ["/simulation/9d0b6c3e-2222-4c2b-8a77-5e5e5e5e5e5e", "/reset/token123", "/x?code=1", "/حالة"]) {
    assert.equal(scrubEvent({ transaction: concrete, transaction_info: { source: "route" } }).transaction, undefined, concrete);
    assert.equal(scrubEvent({ transaction: "/login", transaction_info: { source: "url" } }).transaction, undefined);
  }
}
