import { Component, type ReactNode } from "react";
import { Button } from "../components/ui/Button";
import { Card } from "../components/ui/Card";

interface ErrorBoundaryProps {
  children: ReactNode;
}

interface ErrorBoundaryState {
  hasError: boolean;
}

export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  state: ErrorBoundaryState = { hasError: false };

  static getDerivedStateFromError(): ErrorBoundaryState {
    return { hasError: true };
  }

  private handleReset = (): void => {
    this.setState({ hasError: false });
  };

  render(): ReactNode {
    if (this.state.hasError) {
      return (
        <div className="flex min-h-screen items-center justify-center bg-slate-950 p-6">
          <Card className="w-full max-w-md space-y-4 p-6">
            <h1 className="text-lg font-semibold text-slate-100">Something went wrong</h1>
            <p className="text-sm text-slate-400">
              An unexpected interface error occurred. Return to Overview or reload the page.
            </p>
            <div className="flex flex-wrap gap-3">
              <Button variant="primary" onClick={this.handleReset}>
                Retry view
              </Button>
              <a
                href="/overview"
                className="inline-flex min-h-9 items-center rounded-md border border-slate-700 px-3.5 text-sm font-medium text-slate-200 hover:bg-slate-800"
              >
                Go to Overview
              </a>
            </div>
          </Card>
        </div>
      );
    }
    return this.props.children;
  }
}
