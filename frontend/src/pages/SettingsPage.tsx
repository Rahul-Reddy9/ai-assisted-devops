import { Badge } from "../components/ui/Badge";
import { Card } from "../components/ui/Card";
import { PageHeader } from "../components/ui/PageHeader";
import { PlaceholderNotice } from "../components/ui/PlaceholderNotice";
import { useAuth } from "../hooks/useAuth";
import { findNavRoute } from "../routes/navigation";
import { roleBadgeLabel } from "../utils/permissions";

export function SettingsPage() {
  const { session } = useAuth();
  const meta = findNavRoute("/settings");

  return (
    <div className="space-y-6">
      <PageHeader
        title={meta?.label ?? "Settings"}
        description={
          meta?.shortDescription ?? "Session identity, RBAC permissions, and administration controls."
        }
      />

      {session && (
        <Card className="space-y-4 p-6">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-100">Active Session Identity</h2>
            <Badge variant="accent">{roleBadgeLabel(session.user.role)}</Badge>
          </div>

          <dl className="grid gap-4 text-sm sm:grid-cols-2">
            <div>
              <dt className="text-xs font-medium uppercase tracking-wider text-slate-400">
                Username
              </dt>
              <dd className="mt-1 font-medium text-slate-100">{session.user.username}</dd>
            </div>
            <div>
              <dt className="text-xs font-medium uppercase tracking-wider text-slate-400">
                Session Expires
              </dt>
              <dd className="mt-1 font-mono text-xs text-slate-300">{session.expiresAt}</dd>
            </div>
            <div className="sm:col-span-2">
              <dt className="text-xs font-medium uppercase tracking-wider text-slate-400">
                Granted RBAC Permissions ({session.user.permissions.length})
              </dt>
              <dd className="mt-2 flex flex-wrap gap-1.5">
                {session.user.permissions.map((perm) => (
                  <Badge key={perm} variant="neutral" className="font-mono text-[11px]">
                    {perm}
                  </Badge>
                ))}
              </dd>
            </div>
          </dl>
        </Card>
      )}

      <PlaceholderNotice
        sectionTitle="User Management & Audit Controls"
        stageTarget={meta?.stageLabel ?? "Stage 9.4.6"}
        summary="Administrative user creation, security audit log inspection, and platform runtime settings forms are not implemented in Stage 9.4.2.1."
        plannedEndpoints={meta?.plannedEndpoints ?? []}
      />
    </div>
  );
}
