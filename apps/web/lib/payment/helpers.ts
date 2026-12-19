// Small pure helpers shared by /payment and /verify.

export const formatUsd = (amount: number) => `$${amount}`;
export const normalizePlanToken = (value: string | null | undefined) =>
  (value ?? "").trim().toLowerCase().replace(/[^a-z0-9]/g, "");
