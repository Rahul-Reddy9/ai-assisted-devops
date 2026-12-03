import type { UserProfile, UserRole } from "../types/api";

export function hasRole(user: UserProfile | null, ...roles: UserRole[]): boolean {
  if (!user) {
    return false;
  }
  return roles.includes(user.role);
}

export function hasPermission(user: UserProfile | null, permission: string): boolean {
  if (!user) {
    return false;
  }
  return user.permissions.includes(permission);
}

export function roleBadgeLabel(role: UserRole): string {
  switch (role) {
    case "admin":
      return "Admin";
    case "operator":
      return "Operator";
    case "viewer":
      return "Viewer";
  }
}
