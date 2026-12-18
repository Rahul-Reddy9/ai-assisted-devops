declare const process: {
  env: Record<string, string | undefined>;
};

declare const Buffer: {
  from(data: string, encoding?: string): Uint8Array;
};
