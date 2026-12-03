import { FileQuestion } from "lucide-react";
import { Link } from "react-router-dom";
import { EmptyState } from "../components/ui/EmptyState";

export function NotFoundPage() {
  return (
    <EmptyState
      icon={<FileQuestion className="h-5 w-5" aria-hidden="true" />}
      title="Page not found"
      description="The requested dashboard route does not exist in this application."
      action={
        <Link
          to="/overview"
          className="inline-flex min-h-9 items-center rounded-md border border-indigo-500/50 bg-indigo-600 px-3.5 py-2 text-sm font-medium text-white hover:bg-indigo-500"
        >
          Return to Overview
        </Link>
      }
    />
  );
}
