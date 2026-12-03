import { ShieldCheck, X } from "lucide-react";
import { useEffect, useRef, type RefObject } from "react";
import { NavLink } from "react-router-dom";
import { NAV_ROUTES } from "../../routes/navigation";
import { cn } from "../../utils/cn";
import { NavIcon } from "./NavIcon";

export function MobileNavDrawer({
  open,
  onClose,
  returnFocusRef,
}: {
  open: boolean;
  onClose: () => void;
  returnFocusRef?: RefObject<HTMLButtonElement | null>;
}) {
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const wasOpenRef = useRef(false);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) {
      return;
    }

    if (open) {
      wasOpenRef.current = true;
      if (typeof dialog.showModal === "function") {
        if (!dialog.open) {
          dialog.showModal();
        }
      } else {
        dialog.setAttribute("open", "");
      }
      closeButtonRef.current?.focus();
      return;
    }

    if (wasOpenRef.current) {
      wasOpenRef.current = false;
      if (typeof dialog.close === "function") {
        if (dialog.open) {
          dialog.close();
        }
      } else {
        dialog.removeAttribute("open");
      }
      const trigger = returnFocusRef?.current;
      if (trigger && document.activeElement !== trigger) {
        trigger.focus();
      }
    }
  }, [open, returnFocusRef]);

  return (
    <dialog
      ref={dialogRef}
      id="mobile-navigation-drawer"
      aria-label="Mobile navigation"
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      onClose={() => {
        if (open) {
          onClose();
        }
      }}
      onKeyDown={(event) => {
        if (event.key === "Escape") {
          event.preventDefault();
          onClose();
        }
      }}
      onClick={(event) => {
        if (event.target === dialogRef.current) {
          onClose();
        }
      }}
      className={cn(
        "mobile-nav-dialog fixed inset-0 m-0 h-full max-h-none w-72 max-w-[85vw] border-r border-slate-800 bg-slate-900 p-0 text-slate-100",
        !open && "hidden",
      )}
    >
      {open && (
        <div className="flex h-full flex-col">
          <div className="flex h-14 items-center justify-between border-b border-slate-800 px-4">
            <div className="flex items-center gap-2.5">
              <div className="flex h-8 w-8 items-center justify-center rounded-md bg-indigo-600 text-white">
                <ShieldCheck className="h-4 w-4" aria-hidden="true" />
              </div>
              <span className="text-sm font-semibold text-slate-100">DevOps AI</span>
            </div>
            <button
              ref={closeButtonRef}
              type="button"
              autoFocus
              onClick={onClose}
              aria-label="Close navigation menu"
              className="inline-flex min-h-9 min-w-9 items-center justify-center rounded-md text-slate-400 hover:bg-slate-800 hover:text-slate-100"
            >
              <X className="h-4 w-4" aria-hidden="true" />
            </button>
          </div>

          <nav aria-label="Mobile primary navigation" className="flex-1 space-y-1 p-3">
            {NAV_ROUTES.map((item) => (
              <NavLink
                key={item.path}
                to={item.path}
                onClick={onClose}
                className={({ isActive }) =>
                  cn(
                    "flex min-h-10 items-center gap-3 rounded-md px-3 py-2 text-sm font-medium transition-colors",
                    isActive
                      ? "bg-indigo-600/20 text-indigo-200 ring-1 ring-inset ring-indigo-500/40"
                      : "text-slate-300 hover:bg-slate-800/80 hover:text-slate-100",
                  )
                }
              >
                <NavIcon name={item.icon} className="h-4 w-4 shrink-0" />
                <span>{item.label}</span>
              </NavLink>
            ))}
          </nav>
        </div>
      )}
    </dialog>
  );
}
