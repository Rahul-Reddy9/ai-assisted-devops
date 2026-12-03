import { act, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { useMediaQuery } from "./useMediaQuery";

function MediaProbe({ query }: { query: string }) {
  const matches = useMediaQuery(query);
  return <span data-testid="media-match">{String(matches)}</span>;
}

describe("useMediaQuery", () => {
  it("tracks initial media query state, responds to change events, and unsubscribes", () => {
    let listener: ((event: MediaQueryListEvent) => void) | null = null;
    const removeEventListener = vi.fn();

    vi.stubGlobal(
      "matchMedia",
      vi.fn().mockImplementation((q: string) => ({
        matches: true,
        media: q,
        addEventListener: (_type: string, cb: (event: MediaQueryListEvent) => void) => {
          listener = cb;
        },
        removeEventListener,
      })),
    );

    const { unmount } = render(<MediaProbe query="(min-width: 1024px)" />);
    expect(screen.getByTestId("media-match")).toHaveTextContent("true");

    act(() => {
      listener?.({ matches: false } as MediaQueryListEvent);
    });
    expect(screen.getByTestId("media-match")).toHaveTextContent("false");

    unmount();
    expect(removeEventListener).toHaveBeenCalledTimes(1);
  });

  it("falls back safely to false when matchMedia is unavailable", () => {
    vi.stubGlobal("matchMedia", undefined);
    render(<MediaProbe query="(min-width: 1024px)" />);
    expect(screen.getByTestId("media-match")).toHaveTextContent("false");
  });
});
