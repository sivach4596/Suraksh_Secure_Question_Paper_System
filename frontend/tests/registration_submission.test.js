import test from "node:test";
import assert from "node:assert/strict";
import {
  CENTER_REGISTRATION_TIMEOUT_MS,
  centerRegistrationError,
  runSubmissionOnce,
} from "../src/registration_submission.js";

function loadingRecorder() {
  const states = [];
  return { states, setLoading: (value) => states.push(value) };
}

test("registration clears loading state after success", async () => {
  const ref = { current: false };
  const loading = loadingRecorder();
  const result = await runSubmissionOnce(ref, loading.setLoading, async () => "created");
  assert.deepEqual(result, { skipped: false, value: "created" });
  assert.deepEqual(loading.states, [true, false]);
  assert.equal(ref.current, false);
});

test("registration clears loading state after failure", async () => {
  const ref = { current: false };
  const loading = loadingRecorder();
  await assert.rejects(runSubmissionOnce(ref, loading.setLoading, async () => {
    throw new Error("fixture failure");
  }), /fixture failure/);
  assert.deepEqual(loading.states, [true, false]);
  assert.equal(ref.current, false);
});

test("duplicate registration submits are ignored while one request is pending", async () => {
  const ref = { current: false };
  const loading = loadingRecorder();
  let release;
  let calls = 0;
  const pending = runSubmissionOnce(ref, loading.setLoading, () => {
    calls += 1;
    return new Promise((resolve) => { release = resolve; });
  });
  const duplicate = await runSubmissionOnce(ref, loading.setLoading, async () => {
    calls += 1;
  });
  assert.deepEqual(duplicate, { skipped: true });
  assert.equal(calls, 1);
  release("complete");
  await pending;
  assert.deepEqual(loading.states, [true, false]);
});

test("registration has a bounded request timeout and a readable timeout message", () => {
  assert.equal(CENTER_REGISTRATION_TIMEOUT_MS, 90_000);
  assert.match(centerRegistrationError({ code: "ECONNABORTED" }, "http://127.0.0.1:8000"), /timed out/);
});
