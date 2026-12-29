import localFont from "next/font/local";

// The three voices (docs/design/ui.md): Atkinson Hyperlegible Next for
// Quietpost's words, Source Serif 4 for an email's words, and Atkinson
// Hyperlegible Mono for addresses, domains and URLs. All three are variable
// fonts. Boldonse, in one weight, sets Quietpost's titles and counts. All four
// are under the SIL Open Font License; the licences ship in public/licenses/.
//
// Each of the three comes as two files, Latin and Latin Extended, and each file is its
// own family with the unicode-range of its subset, so a page downloads only the
// files its text needs (₹ is in Latin Extended). The stacks in
// src/styles/tokens.css list the Latin Extended family first: the Latin family
// carries a fallback face with metrics matched to the font, and that face
// would otherwise draw the Latin Extended characters too.
//
// next/font needs every option written out as a literal, so the ranges repeat.

const nextLatin = localFont({
  src: "./fonts/atkinson-hyperlegible-next-latin-wght-normal.woff2",
  weight: "200 800",
  display: "swap",
  variable: "--font-next-latin",
  adjustFontFallback: "Arial",
  preload: true,
  declarations: [
    {
      prop: "unicode-range",
      value:
        "U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,U+0308,U+0329,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD"
    }
  ]
});

const nextExt = localFont({
  src: "./fonts/atkinson-hyperlegible-next-latin-ext-wght-normal.woff2",
  weight: "200 800",
  display: "swap",
  variable: "--font-next-ext",
  adjustFontFallback: false,
  preload: false,
  declarations: [
    {
      prop: "unicode-range",
      value:
        "U+0100-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,U+0304,U+0308,U+0329,U+1D00-1DBF,U+1E00-1E9F,U+1EF2-1EFF,U+2020,U+20A0-20AB,U+20AD-20C0,U+2113,U+2C60-2C7F,U+A720-A7FF"
    }
  ]
});

// Mono falls back to the system's monospace fonts rather than to a resized
// Arial, so code and addresses keep their columns while the file loads.
const monoLatin = localFont({
  src: "./fonts/atkinson-hyperlegible-mono-latin-wght-normal.woff2",
  weight: "200 800",
  display: "swap",
  variable: "--font-mono-latin",
  adjustFontFallback: false,
  preload: true,
  declarations: [
    {
      prop: "unicode-range",
      value:
        "U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,U+0308,U+0329,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD"
    }
  ]
});

const monoExt = localFont({
  src: "./fonts/atkinson-hyperlegible-mono-latin-ext-wght-normal.woff2",
  weight: "200 800",
  display: "swap",
  variable: "--font-mono-ext",
  adjustFontFallback: false,
  preload: false,
  declarations: [
    {
      prop: "unicode-range",
      value:
        "U+0100-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,U+0304,U+0308,U+0329,U+1D00-1DBF,U+1E00-1E9F,U+1EF2-1EFF,U+2020,U+20A0-20AB,U+20AD-20C0,U+2113,U+2C60-2C7F,U+A720-A7FF"
    }
  ]
});

// The serif appears only where an email's text does, so it isn't preloaded.
const serifLatin = localFont({
  src: "./fonts/source-serif-4-latin-wght-normal.woff2",
  weight: "200 900",
  display: "swap",
  variable: "--font-serif-latin",
  adjustFontFallback: "Times New Roman",
  preload: false,
  declarations: [
    {
      prop: "unicode-range",
      value:
        "U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,U+0308,U+0329,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD"
    }
  ]
});

const serifExt = localFont({
  src: "./fonts/source-serif-4-latin-ext-wght-normal.woff2",
  weight: "200 900",
  display: "swap",
  variable: "--font-serif-ext",
  adjustFontFallback: false,
  preload: false,
  declarations: [
    {
      prop: "unicode-range",
      value:
        "U+0100-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,U+0304,U+0308,U+0329,U+1D00-1DBF,U+1E00-1E9F,U+1EF2-1EFF,U+2020,U+20A0-20AB,U+20AD-20C4,U+2113,U+2C60-2C7F,U+A720-A7FF"
    }
  ]
});

// Titles are Quietpost's own words, so Latin is all it needs.
const display = localFont({
  src: "./fonts/boldonse-latin-400-normal.woff2",
  weight: "400",
  display: "swap",
  variable: "--font-display",
  adjustFontFallback: "Arial",
  preload: true
});

/** Class names that define the font variables; set on <html>. */
export const fontVariables = [display, nextLatin, nextExt, monoLatin, monoExt, serifLatin, serifExt]
  .map((font) => font.variable)
  .join(" ");
