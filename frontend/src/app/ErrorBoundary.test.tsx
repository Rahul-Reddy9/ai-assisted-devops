import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ErrorBoundary } from "./ErrorBoundary";

function BoomWidget({ shouldThrow }: { shouldThrow: boolean }) {
  if (shouldThrow) {
    throw new Error("Simulated render crash");
  }
  return <p>Healthy child content</p>;
}

describe("ErrorBoundary", () => {
  it("renders fallback UI on error and recovers cleanly when Retry view is clicked", async () => {
    const user = userEvent.setup();
    vi.spyOn(console, "error").mockImplementation(() => {});

    let shouldThrow = true;
    const { rerender } = render(
      <ErrorBoundary>
        <BoomWidget shouldThrow={shouldThrow} />
      </ErrorBoundary>,
    );

    expect(screen.getByRole("heading", { name: "Something went wrong" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go to Overview" })).toHaveAttribute("href", "/overview");
    expect(screen.queryByText("Simulated render crash")).not.toBeInTheDocument();

    shouldThrow = false;
    rerender(
      <ErrorBoundary>
        <BoomWidget shouldThrow={shouldThrow} />
      </ErrorBoundary>,
    );
    await user.click(screen.getByRole("button", { name: "Retry view" }));

    expect(screen.getByText("Healthy child content")).toBeInTheDocument();
  });
});
