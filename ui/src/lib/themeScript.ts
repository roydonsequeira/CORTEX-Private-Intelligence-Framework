/** Where the browser keeps the choice. "system" isn't kept: it is what holds without one. */
export const THEME_KEY = "quietpost-theme";

/** The field in each theme, for the browser's own bars: --post in tokens.css. */
export const FIELD = { light: "#F2E3CF", dark: "#41342D" } as const;

/**
 * Runs in the page's head, before anything is drawn, so that a page never opens in the
 * other theme first. Anything but the two names is ignored, and so is a browser that
 * keeps nothing.
 */
export const THEME_SCRIPT = `try{var t=localStorage.getItem("${THEME_KEY}");if(t==="light"||t==="dark")document.documentElement.dataset.theme=t}catch(e){}`;
