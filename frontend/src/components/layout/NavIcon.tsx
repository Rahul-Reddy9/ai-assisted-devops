import {
  Activity,
  AlertTriangle,
  BookOpen,
  Coins,
  GitBranch,
  LayoutDashboard,
  Plug,
  Settings,
} from "lucide-react";
import type { NavIconKey } from "../../types/navigation";

export function NavIcon({ name, className }: { name: NavIconKey; className?: string }) {
  switch (name) {
    case "overview":
      return <LayoutDashboard className={className} aria-hidden="true" />;
    case "observability":
      return <Activity className={className} aria-hidden="true" />;
    case "incidents":
      return <AlertTriangle className={className} aria-hidden="true" />;
    case "knowledge":
      return <BookOpen className={className} aria-hidden="true" />;
    case "finops":
      return <Coins className={className} aria-hidden="true" />;
    case "cicd":
      return <GitBranch className={className} aria-hidden="true" />;
    case "integrations":
      return <Plug className={className} aria-hidden="true" />;
    case "settings":
      return <Settings className={className} aria-hidden="true" />;
  }
}
