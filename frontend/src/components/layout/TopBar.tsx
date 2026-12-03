import { LogOut, Menu, User } from "lucide-react";
import { useState, type RefObject } from "react";
import { useAuth } from "../../hooks/useAuth";
import { roleBadgeLabel } from "../../utils/permissions";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Breadcrumbs } from "./Breadcrumbs";

export function TopBar({
  mobileMenuOpen,
  onOpenMobileMenu,
  menuButtonRef,
}: {
  mobileMenuOpen: boolean;
  onOpenMobileMenu: () => void;
  menuButtonRef?: RefObject<HTMLButtonElement | null>;
}) {
  const { session, logout } = useAuth();
  const [signingOut, setSigningOut] = useState(false);

  const handleLogout = async () => {
    setSigningOut(true);
    try {
      await logout();
    } finally {
      setSigningOut(false);
    }
  };

  return (
    <header className="sticky top-0 z-20 flex h-14 shrink-0 items-center justify-between gap-4 border-b border-slate-800 bg-slate-950/95 px-4 backdrop-blur sm:px-6">
      <div className="flex min-w-0 items-center gap-3">
        <button
          ref={menuButtonRef}
          type="button"
          onClick={onOpenMobileMenu}
          aria-expanded={mobileMenuOpen}
          aria-controls="mobile-navigation-drawer"
          aria-label="Open navigation menu"
          className="inline-flex min-h-9 min-w-9 items-center justify-center rounded-md border border-slate-800 bg-slate-900 text-slate-300 hover:bg-slate-800 hover:text-slate-100 lg:hidden"
        >
          <Menu className="h-4 w-4" aria-hidden="true" />
        </button>
        <Breadcrumbs />
      </div>

      {session && (
        <div className="flex items-center gap-2.5 sm:gap-3">
          <div className="hidden items-center gap-2 rounded-md border border-slate-800 bg-slate-900 px-2.5 py-1 sm:flex">
            <User className="h-3.5 w-3.5 text-slate-400" aria-hidden="true" />
            <span className="text-xs font-medium text-slate-200">{session.user.username}</span>
            <Badge variant="accent">{roleBadgeLabel(session.user.role)}</Badge>
          </div>
          <Button
            variant="ghost"
            isLoading={signingOut}
            onClick={() => void handleLogout()}
            aria-label="Sign out"
            className="border border-slate-800 text-xs sm:text-sm"
          >
            <LogOut className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{signingOut ? "Signing out..." : "Sign out"}</span>
          </Button>
        </div>
      )}
    </header>
  );
}
