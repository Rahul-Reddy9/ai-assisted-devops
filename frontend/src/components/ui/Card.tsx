import type { ReactNode } from "react";
import { cn } from "../../utils/cn";

export function Card({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <section
      className={cn(
        "rounded-lg border border-slate-800 bg-slate-900/80 shadow-sm",
        className,
      )}
    >
      {children}
    </section>
  );
}
