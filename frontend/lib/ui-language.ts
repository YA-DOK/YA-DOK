/**
 * One UI language for the whole app. The dashboard's language switch is the
 * source of truth (Arabic by default); the simulation's own switch writes the
 * same key, so the simulation and its evaluation report always match it.
 */
export type UiLanguage = "en" | "ar";

const APP_KEY = "yadok-dashboard-locale";
const LEGACY_SIMULATION_KEY = "yadok:simulation:lang";

export function readUiLanguage(): UiLanguage {
  try {
    const value = localStorage.getItem(APP_KEY);
    if (value === "en" || value === "ar") return value;
  } catch {
    /* storage may be disabled */
  }
  return "ar";
}

export function saveUiLanguage(value: UiLanguage): void {
  try {
    localStorage.setItem(APP_KEY, value);
    localStorage.setItem(LEGACY_SIMULATION_KEY, value);
  } catch {
    /* optional */
  }
}
