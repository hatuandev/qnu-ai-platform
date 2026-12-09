export type SpellingFilter =
  | "pending"
  | "applied"
  | "ignored"
  | "withheld"
  | "all";

export type SpellingFilterCounts = {
  pending: number;
  applied: number;
  ignored: number;
  withheld: number;
  total: number;
};
