const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "..", "google_apps_script.gs"), "utf8");
const context = { URL };
vm.runInNewContext(source, context);

test("uses the automatically collected respondent email", () => {
  assert.equal(context.recipientFromForm_({ "Email Address": ["person@example.com"] }), "person@example.com");
});

test("keeps compatibility with the explicit recipient question and prioritizes it", () => {
  assert.equal(context.recipientFromForm_({
    "Recipient Email Address": ["reports@example.com"],
    "Email Address": ["respondent@example.com"],
  }), "reports@example.com");
});

test("accepts the alternate email header capitalization", () => {
  assert.equal(context.recipientFromForm_({ "Email address": ["person@example.com"] }), "person@example.com");
});

test("accepts a Amazon product listing URL as the product identifier", () => {
  assert.equal(context.validProductUrl_("https://www.amazon.in/boAt-Airdopes/dp/B0BXYZ1234"), true);
});

test("rejects an empty product URL", () => {
  assert.equal(context.validProductUrl_(""), false);
});

test("builds string-only workflow inputs with the product URL and no separate product name", () => {
  const inputs = context.buildWorkflowInputs_({
    requestId: "REQ-20261102-001",
    productUrl: "https://www.amazon.in/boAt-Airdopes/dp/B0BXYZ1234",
    duration: 2,
    durationUnit: "weeks",
    recipientEmail: "person@example.com",
    startDate: "2026-10-19",
    endDate: "2026-11-02",
  });
  assert.deepEqual(Object.keys(inputs).sort(), [
    "APPEND", "DURATION", "DURATION_UNIT", "END_DATE", "PRODUCT_URL", "RECIPIENT_EMAIL", "REQUEST_ID", "START_DATE",
  ]);
  assert.equal(inputs.APPEND, "false");
  assert.ok(Object.values(inputs).every((v) => typeof v === "string"));
  assert.equal(inputs.DURATION, "2");
  assert.equal(inputs.PRODUCT_URL, "https://www.amazon.in/boAt-Airdopes/dp/B0BXYZ1234");
  assert.equal(inputs.PRODUCT_NAME, undefined);
});

test("dispatches the workflow through the GitHub API with a bearer token", () => {
  const props = { GITHUB_REPOSITORY: "owner/repo", GITHUB_TOKEN: "tok" };
  let call;
  const ctx = {
    URL,
    PropertiesService: { getScriptProperties: () => ({ getProperty: (k) => props[k] || null }) },
    UrlFetchApp: { fetch: (url, opts) => { call = { url, opts }; return { getResponseCode: () => 204, getContentText: () => "" }; } },
  };
  vm.runInNewContext(source, ctx);
  ctx.dispatchWorkflow_({ REQUEST_ID: "REQ-20261102-001" });
  assert.equal(call.url, "https://api.github.com/repos/owner/repo/actions/workflows/amazon-request.yml/dispatches");
  assert.equal(call.opts.headers.Authorization, "Bearer tok");
  assert.deepEqual(JSON.parse(call.opts.payload), { ref: "main", inputs: { REQUEST_ID: "REQ-20261102-001" } });
});

test("a non-204 GitHub response is reported as a failure without the token", () => {
  const props = { GITHUB_REPOSITORY: "owner/repo", GITHUB_TOKEN: "secret-token" };
  const ctx = {
    URL,
    PropertiesService: { getScriptProperties: () => ({ getProperty: (k) => props[k] || null }) },
    UrlFetchApp: { fetch: () => ({ getResponseCode: () => 404, getContentText: () => "Not Found" }) },
  };
  vm.runInNewContext(source, ctx);
  assert.throws(() => ctx.dispatchWorkflow_({}), (err) => /HTTP 404/.test(err.message) && !/secret-token/.test(err.message));
});

test("accepts Amazon marketplaces and short links, rejects look-alike hosts", () => {
  assert.equal(context.validProductUrl_("https://www.amazon.com/x/dp/B0BXYZ1234?th=1"), true);
  assert.equal(context.validProductUrl_("https://amzn.in/d/abc123"), true);
  assert.equal(context.validProductUrl_("https://www.amazon.in/gp/product/B0BXYZ1234"), true);
  assert.equal(context.validProductUrl_("https://www.amazon.in/s?k=earbuds"), false);
  assert.equal(context.validProductUrl_("https://evil-amazon.in.example.com/dp/B0BXYZ1234"), false);
  assert.equal(context.validProductUrl_("http://www.amazon.in/dp/B0BXYZ1234"), false);
});

test("the Append checkbox is passed on as a string", () => {
  assert.equal(context.appendFlag_("Yes"), "true");
  assert.equal(context.appendFlag_(""), "false");
  const inputs = context.buildWorkflowInputs_({
    requestId: "REQ-20261102-001", productUrl: "https://www.amazon.in/x/dp/B0BXYZ1234", duration: 2,
    durationUnit: "weeks", recipientEmail: "person@example.com", startDate: "2026-10-19", endDate: "2026-11-02",
    append: "true",
  });
  assert.equal(inputs.APPEND, "true");
});

test("workflow inputs are rebuilt from a sheet row, including Append", () => {
  const headers = ["Timestamp", "Email Address", "Amazon Product URL", "Duration", "Duration Unit", "Append",
    "Request ID", "Start Date", "End Date"];
  const row = [new Date(), "me@x.com", "https://www.amazon.in/x/dp/B0BXYZ1234", "2 Weeks", "Weeks", "Yes",
    "REQ-20261206-001", "2026-11-22", "2026-12-06"];
  const got = context.inputsFromRow_(headers, row, { "Request ID": 7, "Start Date": 8, "End Date": 9 }, "Asia/Kolkata");
  assert.equal(got.APPEND, "true");
  assert.equal(got.DURATION, "2");
  assert.equal(got.DURATION_UNIT, "weeks");
});

test("amazon product names come from the link when the page cannot be read", () => {
  assert.equal(context.productNameFromSlug_("https://www.amazon.in/dp/B0BXYZ1234"), "Amazon B0BXYZ1234");
  assert.equal(context.productNameFromSlug_("https://amzn.in/d/abc123"), "Amazon product");
});
