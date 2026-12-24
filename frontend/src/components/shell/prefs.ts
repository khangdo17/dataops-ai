/** Theme and sidebar preference: an attribute on <html>, remembered in this browser only. */
function remember(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* storage can be blocked; the choice then lasts for this page load */
  }
}

export function toggleTheme() {
  const root = document.documentElement;
  const dark = root.dataset.theme
    ? root.dataset.theme === "dark"
    : window.matchMedia?.("(prefers-color-scheme: dark)").matches;
  root.dataset.theme = dark ? "light" : "dark";
  remember("theme", root.dataset.theme);
}

export function toggleRail() {
  const root = document.documentElement;
  root.dataset.rail = root.dataset.rail === "collapsed" ? "open" : "collapsed";
  remember("rail", root.dataset.rail);
}

/** Runs before first paint, so a saved choice never flashes the other one. */
export const PREFS_SCRIPT = `try{for(const k of ["theme","rail"]){const v=localStorage.getItem(k);if(v)document.documentElement.dataset[k]=v}}catch{}`;
