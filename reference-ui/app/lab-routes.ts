export const labViews: Record<string, string> = {
  orders: "Work orders", order: "Submission review", references: "Reference library",
  analysis: "Tabular analysis", context: "Lab context",
};

export const labNavigation: Record<string, string> = {
  orders: "Work orders", references: "Reference library",
};

export const hiddenLabRoutes: readonly string[] = ["agents", "memory", "b12", "honey"];

export function visibleLabRoute(route: string): string {
  const first = route.split(/[/?]/, 1)[0];
  return hiddenLabRoutes.includes(first) ? "orders" : route;
}
