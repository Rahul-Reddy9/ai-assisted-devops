import { describe, expect, it } from "vitest";
import type { UserProfile } from "../types/api";
import { hasPermission, hasRole, roleBadgeLabel } from "./permissions";

const SAMPLE_OPERATOR: UserProfile = {
  id: "u-op",
  username: "op1",
  role: "operator",
  permissions: ["health:read", "metrics:read", "jobs:cancel"],
  is_active: true,
};

describe("permissions helpers", () => {
  it("checks user roles safely including null user", () => {
    expect(hasRole(null, "admin")).toBe(false);
    expect(hasRole(SAMPLE_OPERATOR, "admin")).toBe(false);
    expect(hasRole(SAMPLE_OPERATOR, "operator", "admin")).toBe(true);
  });

  it("checks exact backend permission strings safely", () => {
    expect(hasPermission(null, "health:read")).toBe(false);
    expect(hasPermission(SAMPLE_OPERATOR, "health:read")).toBe(true);
    expect(hasPermission(SAMPLE_OPERATOR, "users:write")).toBe(false);
  });

  it("formats display labels for all backend RBAC roles", () => {
    expect(roleBadgeLabel("admin")).toBe("Admin");
    expect(roleBadgeLabel("operator")).toBe("Operator");
    expect(roleBadgeLabel("viewer")).toBe("Viewer");
  });
});
