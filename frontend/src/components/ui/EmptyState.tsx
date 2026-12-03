import type { ReactNode } from "react";
import { Card } from "./Card";

export function EmptyState({
  icon,
  title,
  description,
  action,
}: {
  icon?: ReactNode;
  title: string;
  description: string;
  action?: ReactNode;
}) {
  return (
    <Card className="flex flex-col items-start gap-3 p-6">
      {icon && (
        <div className="flex h-10 w-10 items-center justify-center rounded-md border border-slate-700 bg-slate-800/80 text-slate-300">
          {icon}
        </div>
      )}
      <div className="space-y-1">
        <h2 className="text-base font-semibold text-slate-100">{title}</h2>
        <p className="max-w-2xl text-sm leading-relaxed text-slate-400">{description}</p>
      </div>
      {action && <div className="pt-1">{action}</div>}
    </Card>
  );
}
