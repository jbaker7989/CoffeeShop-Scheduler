import assert from "node:assert/strict";
import { test } from "node:test";
import { readAvailability, saveAvailability } from "../app/(employee)/availability/availability-api.ts";

// spec: F72.ac1 / F72.ac2 — the weekly form writes and reloads local-time windows.
test("availability form reads, saves, and reloads an overnight window", async (t) => {
  const start = "2027-01-04";
  const end = "2027-02-01";
  const draft = [
    { day: 0, start: "22:00", end: "24:00", available: true },
    { day: 1, start: "00:00", end: "02:00", available: true },
    { day: 2, start: "00:00", end: "24:00", available: false },
  ];
  let stored: unknown[] = [];
  const request = t.mock.method(globalThis, "fetch", async (path: string, init?: RequestInit) => {
    assert.equal(init?.credentials, "same-origin");
    if (init.method === "PUT") {
      assert.equal(path, "/api/me/availability");
      assert.deepEqual(init.headers, { "Content-Type": "application/json" });
      const body = JSON.parse(String(init.body));
      assert.deepEqual(body, {
        effective_from: start,
        effective_to: end,
        windows: [
          { day_of_week: 0, start_minute: 1320, end_minute: 1440, is_available: true },
          { day_of_week: 1, start_minute: 0, end_minute: 120, is_available: true },
          { day_of_week: 2, start_minute: 0, end_minute: 1440, is_available: false },
        ],
      });
      stored = body.windows.map((row: object) => ({ ...row, effective_from: start, effective_to: end }));
    } else {
      assert.equal(path, `/api/me/availability?effective_from=${start}`);
    }
    return Response.json({ windows: stored });
  });

  assert.deepEqual(await readAvailability(start), { end: "", rows: [] });
  assert.deepEqual(await saveAvailability(start, end, draft), { end, rows: draft });
  assert.deepEqual(await readAvailability(start), { end, rows: draft });
  assert.equal(request.mock.callCount(), 3);
});

// spec: F72.ac2 — invalid local times are rejected before sending a replacement.
test("availability form rejects an unsplit overnight window", async (t) => {
  const request = t.mock.method(globalThis, "fetch");
  await assert.rejects(
    saveAvailability("2027-01-04", "", [{ day: 0, start: "22:00", end: "02:00", available: true }]),
    /must end after/,
  );
  assert.equal(request.mock.callCount(), 0);
});
