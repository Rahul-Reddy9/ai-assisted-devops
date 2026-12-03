import { ChevronRight } from "lucide-react";
import { useLocation } from "react-router-dom";
import { findNavRoute } from "../../routes/navigation";

export function Breadcrumbs() {
  const { pathname } = useLocation();
  const current = findNavRoute(pathname);

  return (
    <nav aria-label="Breadcrumb" className="flex items-center gap-1.5 text-sm">
      <span className="text-slate-400">DevOps AI</span>
      {current && (
        <>
          <ChevronRight className="h-3.5 w-3.5 text-slate-600" aria-hidden="true" />
          <span className="font-medium text-slate-100">{current.label}</span>
        </>
      )}
    </nav>
  );
}
