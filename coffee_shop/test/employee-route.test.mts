import assert from "node:assert/strict";
import { test } from "node:test";
import { landingPathForRole, redirectForArea } from "../app/auth-route.ts";

// spec: F71.ac6 — signed-in roles land in, and are guarded by, their own route group.
test("staff land at /me/schedule and owners and managers land at /dashboard", () => {
  assert.equal(landingPathForRole({ role: "staff", employee_id: 7 }), "/me/schedule");
  for (const role of ["owner", "manager"]) {
    assert.equal(landingPathForRole({ role }), "/dashboard");
  }
  assert.equal(landingPathForRole({ role: "staff" }), "/login");
  assert.equal(landingPathForRole({ role: "read_only" }), "/login");
});

test("only the matching area renders for an authorized identity", () => {
  const staff = { role: "staff", employee_id: 7 };
  const manager = { role: "manager" };
  assert.equal(redirectForArea(staff, "employee"), null);
  assert.equal(redirectForArea(staff, "manager"), "/me/schedule");
  assert.equal(redirectForArea(manager, "manager"), null);
  assert.equal(redirectForArea(manager, "employee"), "/dashboard");
  assert.equal(redirectForArea({ role: "staff" }, "employee"), "/login");
});
