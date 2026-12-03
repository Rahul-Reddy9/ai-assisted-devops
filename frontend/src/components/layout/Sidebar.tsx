import { PanelLeftClose, PanelLeftOpen, ShieldCheck } from "lucide-react";
import { NavLink } from "react-router-dom";
import { NAV_ROUTES } from "../../routes/navigation";
import { cn } from "../../utils/cn";
import { NavIcon } from "./NavIcon";

export function Sidebar({
  collapsed,
  onToggleCollapse,
}: {
  collapsed: boolean;
  onToggleCollapse: () => void;
}) {
  return (
    <aside
      aria-label="Sidebar navigation"
      className={cn(
        "hidden shrink-0 flex-col border-r border-slate-800 bg-slate-900/95 transition-[width] duration-150 lg:flex",
        collapsed ? "w-[72px]" : "w-64",
      )}
    >
      <div className="flex h-14 items-center justify-between border-b border-slate-800 px-3">
        <div className="flex min-w-0 items-center gap-2.5">
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-indigo-600 text-white">
            <ShieldCheck className="h-4 w-4" aria-hidden="true" />
          </div>
          {!collapsed && (
            <div className="min-w-0">
              <p className="truncate text-sm font-semibold tracking-tight text-slate-100">
                DevOps AI
              </p>
              <p className="truncate text-[11px] text-slate-400">Control Plane</p>
            </div>
          )}
        </div>
        <button
          type="button"
          onClick={onToggleCollapse}
          aria-expanded={!collapsed}
          aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          className="inline-flex min-h-8 min-w-8 items-center justify-center rounded-md text-slate-400 hover:bg-slate-800 hover:text-slate-100"
        >
          {collapsed ? (
            <PanelLeftOpen className="h-4 w-4" aria-hidden="true" />
          ) : (
            <PanelLeftClose className="h-4 w-4" aria-hidden="true" />
          )}
        </button>
      </div>

      <nav aria-label="Primary navigation" className="flex-1 space-y-1 p-2.5">
        {NAV_ROUTES.map((item) => (
          <NavLink
            key={item.path}
            to={item.path}
            title={collapsed ? item.label : undefined}
            className={({ isActive }) =>
              cn(
                "flex min-h-10 items-center gap-3 rounded-md px-3 py-2 text-sm font-medium transition-colors",
                collapsed && "justify-center px-2",
                isActive
                  ? "bg-indigo-600/20 text-indigo-200 ring-1 ring-inset ring-indigo-500/40"
                  : "text-slate-300 hover:bg-slate-800/80 hover:text-slate-100",
              )
            }
          >
            <NavIcon name={item.icon} className="h-4 w-4 shrink-0" />
            <span className={collapsed ? "sr-only" : "truncate"}>{item.label}</span>
          </NavLink>
        ))}
      </nav>

      {!collapsed && (
        <div className="border-t border-slate-800 p-3 text-xs text-slate-500">
          Stage 9.4.2.2 · Observability
        </div>
      )}
    </aside>
  );
}
