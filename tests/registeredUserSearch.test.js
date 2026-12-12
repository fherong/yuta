import assert from "node:assert/strict";
import test from "node:test";

import { filterRegisteredUsers } from "../src/utils/registeredUserSearch.js";

const users = [
  { id: "EMP-2026-014", employeeId: "EMP-2026-014", fullname: "Ari Tech" },
  { id: "EMP-2026-015", employeeId: "EMP-2026-015", fullname: "Jo Operator" },
];

test("filters registered users by a case-insensitive partial employee ID", () => {
  assert.deepEqual(
    filterRegisteredUsers(users, "emp-2026-014"),
    [users[0]],
  );
});

test("filters registered users by name and shows all when the query is blank", () => {
  assert.deepEqual(filterRegisteredUsers(users, "jo op"), [users[1]]);
  assert.equal(filterRegisteredUsers(users, "  "), users);
});
