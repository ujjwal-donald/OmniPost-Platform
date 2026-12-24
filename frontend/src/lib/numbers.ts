/** Performance numbers: how they are written, and what to say when there are none. */
import type { Schemas } from "./api";

export type PostNumbers = Schemas["PostNumbers"];
export type PlacementNumbers = Schemas["PostPlacementNumbers"];
export type Analytics = Schemas["AnalyticsResponse"];

/** 12,480. A dash when the network doesn't give the number: never a zero it didn't report. */
export const shown = (n: number | null | undefined) => (n == null ? "–" : n.toLocaleString("en-IN"));

export const NUMBER_LABELS = [
  ["views", "Views"],
  ["reach", "Reach"],
  ["likes", "Likes"],
  ["comments", "Comments"],
  ["shares", "Shares"],
  ["saves", "Saves"],
  ["clicks", "Clicks"],
] as const satisfies readonly (readonly [keyof PostNumbers, string])[];

export function whyNoNumbers(state: PlacementNumbers["state"], platform: string): string {
  switch (state) {
    case "pending":
      return "The first numbers arrive one to two hours after posting.";
    case "reconnect":
      return "Connect this account again in Social accounts to see its numbers.";
    case "not_offered":
      return `Numbers from ${platform} aren’t available yet.`;
    case "too_few":
      return "Instagram gives no numbers for a Story with fewer than 5 viewers.";
    default:
      return `${platform} gave no numbers for this post.`;
  }
}
