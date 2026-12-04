import type { Dispatch, MutableRefObject, SetStateAction } from "react";
import { formatApiErrorMessage } from "../utils/errors";

export interface FormattedSliceError {
  title: string;
  message: string;
  code: string | null;
  requestId: string | null;
}

export interface SliceState<T> {
  data: T | null;
  loading: boolean;
  error: FormattedSliceError | null;
}

export function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === "AbortError";
}

export async function runAsyncSlice<T>(options: {
  mountedRef: MutableRefObject<boolean>;
  controllerRef: MutableRefObject<AbortController | null>;
  seqRef: MutableRefObject<number>;
  setState: Dispatch<SetStateAction<SliceState<T>>>;
  fetcher: (signal: AbortSignal) => Promise<T>;
}): Promise<boolean> {
  const { mountedRef, controllerRef, seqRef, setState, fetcher } = options;
  controllerRef.current?.abort();
  const controller = new AbortController();
  controllerRef.current = controller;
  const seq = ++seqRef.current;

  setState((prev) => ({ ...prev, loading: true, error: null }));
  try {
    const payload = await fetcher(controller.signal);
    if (!mountedRef.current || controller.signal.aborted || seq !== seqRef.current) {
      return false;
    }
    setState({ data: payload, loading: false, error: null });
    return true;
  } catch (err) {
    if (isAbortError(err) || controller.signal.aborted) {
      return false;
    }
    if (!mountedRef.current || seq !== seqRef.current) {
      return false;
    }
    setState((prev) => ({
      ...prev,
      loading: false,
      error: formatApiErrorMessage(err),
    }));
    return false;
  } finally {
    if (controllerRef.current === controller) {
      controllerRef.current = null;
    }
  }
}
