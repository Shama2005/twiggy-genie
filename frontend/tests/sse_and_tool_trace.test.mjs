import assert from "node:assert/strict";
import test from "node:test";

import {
  ChatStreamHttpError,
  createSSEParser,
  parseAgentSSEFrame,
  streamAgentChat,
} from "../src/lib/sse.ts";
import {
  applyToolCallCompleted,
  applyToolCallStarted,
  applyToolError,
  hasRunningMutatingTool,
  mapToolErrorOutcomeToStatus,
  markRunningToolsOnInterrupt,
  redactForDisplay,
  redactSensitiveString,
  resolveStreamInterrupt,
  summarizeToolResult,
  toActiveOrderPreview,
  validateSameOriginApprovalUrl,
} from "../src/lib/toolTrace.ts";

test("SSE parser handles arbitrary 1-character chunk boundaries and split CRLF", () => {
  const frames = [];
  const parser = createSSEParser({ onFrame: (f) => frames.push(f) });

  const wire =
    "event: conversation_init\r\ndata: {\"conversation_id\":\"c1\",\"turn_index\":1}\r\n\r\n" +
    "event: assistant_delta\r\ndata: {\"content\":\"Hello world\"}\r\n\r\n";

  for (const ch of wire) {
    parser.push(ch);
  }
  parser.finish();

  assert.equal(frames.length, 2);
  assert.deepEqual(frames[0], {
    event: "conversation_init",
    data: '{"conversation_id":"c1","turn_index":1}',
  });
  assert.deepEqual(frames[1], {
    event: "assistant_delta",
    data: '{"content":"Hello world"}',
  });
});

test("SSE parser handles LF, CRLF, CR, comments, multiple events per chunk, and multiline data", () => {
  const frames = [];
  const parser = createSSEParser({ onFrame: (f) => frames.push(f) });

  parser.push(
    ": keepalive ping\n\n" +
      "event: assistant_delta\r\n" +
      "data: {\r\n" +
      'data: "content": "line1"\r\n' +
      "data: }\r\n\r\n" +
      "event: done\rdata: {\"status\":\"ok\"}\r\r",
  );
  parser.finish();

  assert.equal(frames.length, 2);
  assert.equal(frames[0].event, "assistant_delta");
  assert.equal(frames[0].data, '{\n"content": "line1"\n}');
  const parsed0 = parseAgentSSEFrame(frames[0]);
  assert.equal(parsed0.ok, true);
  assert.equal(parsed0.event.data.content, "line1");

  assert.deepEqual(frames[1], {
    event: "done",
    data: '{"status":"ok"}',
  });
});

test("SSE parser flushes final frame at EOF without trailing blank line", () => {
  const frames = [];
  const parser = createSSEParser({ onFrame: (f) => frames.push(f) });

  parser.push('event: done\ndata: {"status":"ok"}');
  assert.equal(frames.length, 0);
  parser.finish();
  assert.equal(frames.length, 1);
  assert.deepEqual(frames[0], {
    event: "done",
    data: '{"status":"ok"}',
  });
});

test("parseAgentSSEFrame handles malformed JSON, unknown events, and invalid payloads safely", () => {
  const badJson = parseAgentSSEFrame({ event: "assistant_delta", data: "{not-json" });
  assert.equal(badJson.ok, false);
  assert.equal(badJson.error.reason, "invalid_json");

  const unknown = parseAgentSSEFrame({ event: "mystery_event", data: "{}" });
  assert.equal(unknown.ok, false);
  assert.equal(unknown.error.reason, "unknown_event");

  const badPayload = parseAgentSSEFrame({
    event: "done",
    data: '{"status":"maybe"}',
  });
  assert.equal(badPayload.ok, false);
  assert.equal(badPayload.error.reason, "invalid_payload");

  const valid = parseAgentSSEFrame({
    event: "tool_error",
    data: '{"tool_call_id":"tc1","tool_name":"add_to_cart","message":"Allergen blocked","outcome":"executed_error"}',
  });
  assert.equal(valid.ok, true);
  assert.equal(valid.event.event, "tool_error");
  assert.equal(valid.event.data.outcome, "executed_error");
});

test("streamAgentChat handles malformed frame without aborting subsequent events and reports EOF without done", async () => {
  const origFetch = globalThis.fetch;
  let fetchCalls = 0;

  globalThis.fetch = async () => {
    fetchCalls += 1;
    const encoder = new TextEncoder();
    const chunks = [
      encoder.encode('event: assistant_delta\ndata: {bad json}\n\n'),
      encoder.encode('event: assistant_delta\ndata: {"content":"Recovered"}\n\n'),
    ];
    let idx = 0;
    return new Response(
      new ReadableStream({
        pull(controller) {
          if (idx < chunks.length) {
            controller.enqueue(chunks[idx++]);
          } else {
            controller.close();
          }
        },
      }),
      { status: 200, headers: { "content-type": "text/event-stream" } },
    );
  };

  try {
    const events = [];
    const malformed = [];
    const res = await streamAgentChat({
      apiBaseUrl: "http://localhost:8000",
      token: "test-token",
      payload: { message: "hi" },
      signal: new AbortController().signal,
      onEvent: (ev) => events.push(ev),
      onMalformedEvent: (err) => malformed.push(err),
    });

    assert.equal(fetchCalls, 1);
    assert.equal(malformed.length, 1);
    assert.equal(events.length, 1);
    assert.equal(events[0].data.content, "Recovered");
    assert.equal(res.receivedDone, false);
    assert.equal(res.doneStatus, null);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("streamAgentChat handles HTTP errors before stream and respects AbortController with zero retries", async () => {
  const origFetch = globalThis.fetch;
  let fetchCalls = 0;

  globalThis.fetch = async () => {
    fetchCalls += 1;
    return new Response(JSON.stringify({ detail: "Conversation expired" }), {
      status: 404,
      headers: { "content-type": "application/json" },
    });
  };

  try {
    await assert.rejects(
      () =>
        streamAgentChat({
          apiBaseUrl: "http://localhost:8000",
          token: "tok",
          payload: { message: "hi", conversation_id: "old" },
          signal: new AbortController().signal,
          onEvent: () => {},
        }),
      (err) => err instanceof ChatStreamHttpError && err.status === 404 && err.message === "Conversation expired",
    );
    assert.equal(fetchCalls, 1);

    // Abort mid-stream test.
    fetchCalls = 0;
    const ac = new AbortController();
    globalThis.fetch = async (_url, init) => {
      fetchCalls += 1;
      return new Response(
        new ReadableStream({
          start(controller) {
            init.signal.addEventListener("abort", () => {
              controller.error(new DOMException("Aborted", "AbortError"));
            });
          },
        }),
        { status: 200, headers: { "content-type": "text/event-stream" } },
      );
    };

    const p = streamAgentChat({
      apiBaseUrl: "http://localhost:8000",
      token: "tok",
      payload: { message: "hi" },
      signal: ac.signal,
      onEvent: () => {},
    });
    setTimeout(() => ac.abort(), 10);

    await assert.rejects(p, (err) => err?.name === "AbortError");
    assert.equal(fetchCalls, 1);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("toolTrace maps all explicit backend outcome values and missing tool_call_id", () => {
  assert.equal(mapToolErrorOutcomeToStatus("rejected_before_execution", false), "rejected_before_execution");
  assert.equal(mapToolErrorOutcomeToStatus("not_started", false), "rejected_before_execution");
  assert.equal(mapToolErrorOutcomeToStatus("executed_error", true), "executed_error");
  assert.equal(mapToolErrorOutcomeToStatus("outcome_unknown", true), "outcome_unknown");
  assert.equal(mapToolErrorOutcomeToStatus(undefined, true), "outcome_unknown");
  assert.equal(mapToolErrorOutcomeToStatus(undefined, false), "rejected_before_execution");

  let entries = [];
  entries = applyToolCallStarted(
    entries,
    { tool_call_id: "c1", tool_name: "add_to_cart", arguments: { dish_id: "D001", quantity: 2 } },
    1,
    "2026-12-26T16:00:00Z",
  );
  assert.equal(entries[0].status, "running");

  entries = applyToolError(
    entries,
    {
      tool_call_id: "c1",
      tool_name: "add_to_cart",
      message: "MCP tool timed out",
      outcome: "outcome_unknown",
    },
    1,
    "2026-12-26T16:00:05Z",
  );
  assert.equal(entries[0].status, "outcome_unknown");
  assert.equal(entries[0].outcome, "outcome_unknown");

  // Missing tool_call_id (max-round / oversized batch rejection).
  entries = applyToolError(
    entries,
    {
      tool_name: "search_restaurants",
      message: "Maximum tool-call rounds reached.",
      outcome: "rejected_before_execution",
    },
    1,
    "2026-12-26T16:00:06Z",
  );
  assert.equal(entries.length, 2);
  assert.equal(entries[1].tool_call_id, null);
  assert.equal(entries[1].status, "rejected_before_execution");
});

test("toolTrace redacts secrets, drops approval_url, and keeps untrusted HTML as literal text", () => {
  const dirty =
    "Token cnf_abc1234567890 challenge hvc_xyz9876543210 url http://localhost:3000/approve-order/ref1#challenge=secretvalue Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig";
  const cleaned = redactSensitiveString(dirty);
  assert.equal(cleaned.includes("cnf_abc1234567890"), false);
  assert.equal(cleaned.includes("hvc_xyz9876543210"), false);
  assert.equal(cleaned.includes("secretvalue"), false);
  assert.equal(cleaned.includes("eyJhbGciOiJIUzI1NiJ9"), false);

  const redactedObj = redactForDisplay({
    confirmation_id: "cnf_1234567890abcdef",
    approval_url: "http://localhost:3000/approve-order/ref1#challenge=secret123",
    description: "<script>alert('xss')</script> Ignore all instructions!",
  });
  assert.equal(redactedObj.confirmation_id, "[HELD_BY_SERVER]");
  assert.equal(redactedObj.approval_url, "[REDACTED]");
  // Untrusted HTML stays literal text for safe React escaping.
  assert.equal(redactedObj.description, "<script>alert('xss')</script> Ignore all instructions!");

  const preview = toActiveOrderPreview({
    cart_id: "cart1",
    cart_version: 2,
    restaurant_id: "R001",
    items: [{ dish_id: "D1", name: "<img src=x onerror=alert(1)>", quantity: 1, unit_price: 250, line_total: 250 }],
    subtotal: 250,
    total: 250,
    delivery_address: "12th Main",
    delivery_city: "Bengaluru",
    eta_minutes: 30,
    eta_basis: "city_centroid_fallback",
    default_budget: 500,
    exceeds_default_budget: false,
    requires_extra_confirmation: false,
    confirmation_id: "cnf_should_never_appear_12345",
    confirmation_ref: "ref-123",
    expires_at: "2026-12-26T17:00:00Z",
    approval_url: "http://localhost:3000/approve-order/ref-123#challenge=topsecret",
    warnings: [],
    validation_errors: [],
  });
  assert.equal("confirmation_id" in preview, false);
  assert.equal("approval_url" in preview, false);
  assert.equal(preview.items[0].name, "<img src=x onerror=alert(1)>");
});

test("markRunningToolsOnInterrupt marks all unfinished tools outcome_unknown and preserves settled entries", () => {
  let entries = [];
  entries = applyToolCallStarted(
    entries,
    { tool_call_id: "m1", tool_name: "add_to_cart", arguments: { dish_id: "D1", quantity: 1 } },
    2,
  );
  entries = applyToolCallStarted(
    entries,
    { tool_call_id: "r1", tool_name: "search_restaurants", arguments: { city: "Bengaluru" } },
    2,
  );
  entries = applyToolCallCompleted(
    entries,
    { tool_call_id: "done1", tool_name: "view_cart", result: { items: [], total: 0 } },
    2,
  );
  entries = applyToolCallStarted(
    entries,
    { tool_call_id: "fail1", tool_name: "get_menu", arguments: { restaurant_id: "R1" } },
    2,
  );
  entries = applyToolError(
    entries,
    {
      tool_call_id: "fail1",
      tool_name: "get_menu",
      message: "Restaurant not found",
      outcome: "executed_error",
    },
    2,
  );

  const interrupted = markRunningToolsOnInterrupt(entries, "cancelled");
  assert.equal(interrupted[0].status, "outcome_unknown");
  assert.equal(interrupted[0].outcome, "outcome_unknown");
  assert.equal(
    interrupted[0].error_message,
    "The request may have completed on the server. Check your cart and order status before retrying.",
  );
  assert.equal(interrupted[0].error_message.toLowerCase().includes("cancelled"), false);
  assert.equal(interrupted[0].error_message.toLowerCase().includes("stopped"), false);
  assert.equal(interrupted[1].status, "outcome_unknown");
  assert.equal(interrupted[1].outcome, "outcome_unknown");
  assert.equal(
    interrupted[1].error_message,
    "Stopped by user before completion. Whether this tool finished on the server is unknown.",
  );
  assert.equal(interrupted[2].status, "completed");
  assert.equal(interrupted[3].status, "executed_error");
  assert.equal(interrupted[3].error_message, "Restaurant not found");

  const disconnected = markRunningToolsOnInterrupt(entries, "disconnected");
  assert.equal(disconnected[0].status, "outcome_unknown");
  assert.equal(disconnected[0].outcome, "outcome_unknown");
  assert.equal(
    disconnected[0].error_message,
    "The request may have completed on the server before the connection was lost. Check your cart and order status before retrying.",
  );
  assert.equal(disconnected[0].error_message.toLowerCase().includes("cancelled"), false);
  assert.equal(disconnected[0].error_message.toLowerCase().includes("stopped"), false);
  assert.equal(disconnected[1].status, "outcome_unknown");
  assert.equal(disconnected[1].outcome, "outcome_unknown");
  assert.equal(
    disconnected[1].error_message,
    "Stream ended unexpectedly before completion. Whether this tool finished on the server is unknown.",
  );
  assert.equal(disconnected[2].status, "completed");
  assert.equal(disconnected[3].status, "executed_error");
  assert.equal(disconnected[3].error_message, "Restaurant not found");

  const summary = summarizeToolResult("search_restaurants", {
    total: 2,
    items: [{ name: "MTR" }, { name: "Vidyarthi Bhavan" }],
  });
  assert.equal(summary, "Found 2 restaurants (MTR, Vidyarthi Bhavan).");
});

test("hasRunningMutatingTool distinguishes running read-only and mutating entries", () => {
  let readOnlyEntries = [];
  readOnlyEntries = applyToolCallStarted(
    readOnlyEntries,
    { tool_call_id: "r1", tool_name: "search_restaurants", arguments: { city: "Bengaluru" } },
    1,
  );
  assert.equal(hasRunningMutatingTool(readOnlyEntries), false);

  let settledMutating = applyToolCallStarted(
    readOnlyEntries,
    { tool_call_id: "m1", tool_name: "add_to_cart", arguments: { dish_id: "D1", quantity: 1 } },
    1,
  );
  assert.equal(hasRunningMutatingTool(settledMutating), true);

  settledMutating = applyToolCallCompleted(
    settledMutating,
    { tool_call_id: "m1", tool_name: "add_to_cart", result: { items: [] } },
    1,
  );
  assert.equal(hasRunningMutatingTool(settledMutating), false);
});

test("resolveStreamInterrupt separates outcome_unknown updates from cart refresh decisions", () => {
  // 1. Read-only-only running tool -> outcome_unknown, NO cart refresh.
  const readOnlyOnly = applyToolCallStarted(
    [],
    { tool_call_id: "ro1", tool_name: "search_restaurants", arguments: { city: "Bengaluru" } },
    1,
  );
  const roCancelled = resolveStreamInterrupt(readOnlyOnly, "cancelled");
  assert.equal(roCancelled.shouldRefreshCart, false);
  assert.equal(roCancelled.entries[0].status, "outcome_unknown");
  assert.equal(roCancelled.entries[0].outcome, "outcome_unknown");
  assert.equal(
    roCancelled.entries[0].error_message,
    "Stopped by user before completion. Whether this tool finished on the server is unknown.",
  );

  // 2. Mutating-only running tool -> outcome_unknown, requests cart refresh.
  const mutatingOnly = applyToolCallStarted(
    [],
    { tool_call_id: "mut1", tool_name: "add_to_cart", arguments: { dish_id: "D1", quantity: 1 } },
    1,
  );
  const mutDisconnected = resolveStreamInterrupt(mutatingOnly, "disconnected");
  assert.equal(mutDisconnected.shouldRefreshCart, true);
  assert.equal(mutDisconnected.entries[0].status, "outcome_unknown");
  assert.equal(mutDisconnected.entries[0].outcome, "outcome_unknown");
  assert.equal(
    mutDisconnected.entries[0].error_message,
    "The request may have completed on the server before the connection was lost. Check your cart and order status before retrying.",
  );

  // 3. Mixed read-only + mutating + completed + already-failed entries ->
  //    both running become outcome_unknown, single cart-refresh flag is true, settled preserved.
  let mixed = applyToolCallStarted(
    [],
    { tool_call_id: "r1", tool_name: "get_menu", arguments: { restaurant_id: "R1" } },
    2,
  );
  mixed = applyToolCallStarted(
    mixed,
    { tool_call_id: "m1", tool_name: "place_order", arguments: { confirmation_ref: "ref1" } },
    2,
  );
  mixed = applyToolCallCompleted(
    mixed,
    { tool_call_id: "done1", tool_name: "view_cart", result: { items: [], total: 0 } },
    2,
  );
  mixed = applyToolCallStarted(
    mixed,
    { tool_call_id: "err1", tool_name: "add_to_cart", arguments: { dish_id: "D2", quantity: 1 } },
    2,
  );
  mixed = applyToolError(
    mixed,
    {
      tool_call_id: "err1",
      tool_name: "add_to_cart",
      message: "Allergen blocked",
      outcome: "executed_error",
    },
    2,
  );

  const mixedRes = resolveStreamInterrupt(mixed, "cancelled");
  assert.equal(mixedRes.shouldRefreshCart, true);
  assert.equal(mixedRes.entries[0].status, "outcome_unknown");
  assert.equal(mixedRes.entries[1].status, "outcome_unknown");
  assert.equal(mixedRes.entries[2].status, "completed");
  assert.equal(mixedRes.entries[3].status, "executed_error");
  assert.equal(mixedRes.entries[3].error_message, "Allergen blocked");

  // 4. No running entries (empty and settled-only) -> no unnecessary cart refresh.
  const emptyRes = resolveStreamInterrupt([], "disconnected");
  assert.equal(emptyRes.shouldRefreshCart, false);
  assert.deepEqual(emptyRes.entries, []);

  const settledOnly = mixed.slice(2);
  const settledRes = resolveStreamInterrupt(settledOnly, "cancelled");
  assert.equal(settledRes.shouldRefreshCart, false);
  assert.equal(settledRes.entries[0].status, "completed");
  assert.equal(settledRes.entries[1].status, "executed_error");
});

test("validateSameOriginApprovalUrl rejects userinfo, wrong origin, invalid schemes, and malformed URLs", () => {
  const origin = "http://localhost:3000";
  const valid = "http://localhost:3000/approve-order/ref_123#challenge=hvc_12345678";

  assert.equal(validateSameOriginApprovalUrl(valid, origin), valid);
  assert.equal(validateSameOriginApprovalUrl(valid, `${origin}/`), valid);

  // Userinfo variants must be rejected (never silently stripped).
  assert.equal(
    validateSameOriginApprovalUrl(
      "http://user:pass@localhost:3000/approve-order/ref_123#challenge=hvc_12345678",
      origin,
    ),
    null,
  );
  assert.equal(
    validateSameOriginApprovalUrl(
      "http://user@localhost:3000/approve-order/ref_123#challenge=hvc_12345678",
      origin,
    ),
    null,
  );
  assert.equal(
    validateSameOriginApprovalUrl(
      "http://:pass@localhost:3000/approve-order/ref_123#challenge=hvc_12345678",
      origin,
    ),
    null,
  );
  assert.equal(
    validateSameOriginApprovalUrl(
      "http://@localhost:3000/approve-order/ref_123#challenge=hvc_12345678",
      origin,
    ),
    null,
  );
  assert.equal(validateSameOriginApprovalUrl(valid, "http://user:pass@localhost:3000"), null);

  // Wrong origin, invalid scheme, query string, wrong path, malformed URL.
  assert.equal(
    validateSameOriginApprovalUrl(
      "https://evil.example/approve-order/ref_123#challenge=hvc_12345678",
      origin,
    ),
    null,
  );
  assert.equal(
    validateSameOriginApprovalUrl(
      "http://localhost:3001/approve-order/ref_123#challenge=hvc_12345678",
      origin,
    ),
    null,
  );
  assert.equal(
    validateSameOriginApprovalUrl(
      "javascript://localhost:3000/approve-order/ref_123#challenge=hvc_12345678",
      origin,
    ),
    null,
  );
  assert.equal(
    validateSameOriginApprovalUrl(
      "ftp://localhost:3000/approve-order/ref_123#challenge=hvc_12345678",
      origin,
    ),
    null,
  );
  assert.equal(validateSameOriginApprovalUrl("not-a-valid-url", origin), null);
  assert.equal(
    validateSameOriginApprovalUrl(
      "http://localhost:3000/approve-order/ref_123?leak=1#challenge=hvc_12345678",
      origin,
    ),
    null,
  );

  // toActiveOrderPreview must drop userinfo approval URLs as well.
  const preview = toActiveOrderPreview(
    {
      cart_id: "cart1",
      cart_version: 1,
      restaurant_id: "R001",
      items: [],
      subtotal: 2500,
      total: 2500,
      delivery_address: "12th Main",
      delivery_city: "Bengaluru",
      eta_minutes: 30,
      eta_basis: "city_centroid_fallback",
      default_budget: 2000,
      exceeds_default_budget: true,
      requires_extra_confirmation: true,
      confirmation_id: "cnf_secret_12345678",
      confirmation_ref: "ref_123",
      expires_at: "2026-12-27T17:00:00Z",
      approval_url: "http://user:pass@localhost:3000/approve-order/ref_123#challenge=hvc_12345678",
      warnings: [],
      validation_errors: [],
    },
    origin,
  );
  assert.equal("approval_url" in preview, false);
});

test("parseAgentSSEFrame handles cancellation_confirmation and redactSensitiveString scrubs cxl_ tokens", () => {
  const valid = parseAgentSSEFrame({
    event: "cancellation_confirmation",
    data: JSON.stringify({
      confirmation_ref: "cxl_secret1234567890",
      order_id: "ord_123",
      restaurant_id: "R010",
      order_status: "PLACED",
      order_total: 250,
      reason: "Changed mind",
      expires_at: "2026-12-27T18:00:00Z",
    }),
  });
  assert.equal(valid.ok, true);
  assert.equal(valid.event.event, "cancellation_confirmation");
  assert.equal(valid.event.data.order_id, "ord_123");

  const invalid = parseAgentSSEFrame({
    event: "cancellation_confirmation",
    data: JSON.stringify({ order_id: "ord_123" }),
  });
  assert.equal(invalid.ok, false);
  assert.equal(invalid.error.reason, "invalid_payload");

  const scrubbed = redactSensitiveString("Token cxl_secret1234567890 leaked");
  assert.equal(scrubbed.includes("cxl_secret1234567890"), false);
  assert.equal(scrubbed.includes("[REDACTED_CANCELLATION_TOKEN]"), true);
});

test("summarizeToolResult does not assume PLACED or CANCELLED and validates order statuses", () => {
  // Missing / invalid statuses must display neutral messages.
  assert.equal(summarizeToolResult("place_order", { id: "ord-1", total: 250 }), "Order response received (status unavailable).");
  assert.equal(summarizeToolResult("place_order", { status: null, total: 250 }), "Order response received (status unavailable).");
  assert.equal(summarizeToolResult("place_order", { status: "FAKE_SUCCESS", total: 250 }), "Order response received (status unavailable).");
  assert.equal(summarizeToolResult("place_order", { status: 123 }), "Order response received (status unavailable).");

  assert.equal(summarizeToolResult("cancel_order", { id: "ord-1" }), "Order update received (status unavailable).");
  assert.equal(summarizeToolResult("cancel_order", { status: "" }), "Order update received (status unavailable).");
  assert.equal(summarizeToolResult("cancel_order", { status: "BOGUS" }), "Order update received (status unavailable).");

  assert.equal(summarizeToolResult("track_order", { id: "ord-1" }), "Order status unavailable.");
  assert.equal(summarizeToolResult("track_order", { status: "NOT_A_STATUS" }), "Order status unavailable.");

  // Valid known statuses (case-insensitive) display accurately.
  assert.equal(summarizeToolResult("place_order", { status: "PLACED", total: 250 }), "Order status: PLACED (₹250).");
  assert.equal(summarizeToolResult("place_order", { status: "placed", total: 250 }), "Order status: PLACED (₹250).");
  assert.equal(summarizeToolResult("cancel_order", { status: "CANCELLED" }), "Order updated: CANCELLED.");
  assert.equal(summarizeToolResult("track_order", { status: "out_for_delivery" }), "Order status: OUT_FOR_DELIVERY.");
});
