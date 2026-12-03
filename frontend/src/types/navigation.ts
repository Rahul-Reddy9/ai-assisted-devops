export type NavIconKey =
  | "overview"
  | "observability"
  | "incidents"
  | "finops"
  | "cicd"
  | "integrations"
  | "settings";

export interface NavRouteItem {
  path: string;
  label: string;
  shortDescription: string;
  icon: NavIconKey;
  stageLabel: string;
  plannedEndpoints: string[];
}
