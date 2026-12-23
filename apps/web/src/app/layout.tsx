import type { Metadata } from "next";
import localFont from "next/font/local";
import { ClerkProvider } from "@clerk/nextjs";
import { Providers } from "@/components/providers";
import { LOCAL_AUTH, PERSONAL_MODE } from "@/lib/modes";
import "./globals.css";

// D-046: Inter for everything, Instrument Serif for page titles and the hero. The font files
// are committed in app/fonts (the Latin files Google Fonts serves for these exact settings;
// SIL OFL 1.1, licences alongside), so neither the build nor the pages need Google: a build
// that fetched them broke once in CI when Google's reply didn't parse (D-057).
const inter = localFont({
  src: [{ path: "./fonts/inter-latin-wght.woff2", weight: "300 600", style: "normal" }],
  variable: "--font-inter",
  display: "swap",
});
const instrumentSerif = localFont({
  src: [
    { path: "./fonts/instrument-serif-latin-regular.woff2", weight: "400", style: "normal" },
    { path: "./fonts/instrument-serif-latin-italic.woff2", weight: "400", style: "italic" },
  ],
  variable: "--font-instrument-serif",
  display: "swap",
});
// D-182 (UI redesign): Cascadia Mono for numbers that change, IBM Plex Sans Arabic for song NAMES
// only (the `.song-name` classes). Same source and licence as above: the files Google Fonts
// serves (Latin subset of Cascadia Mono, Arabic subset of Plex), SIL OFL 1.1, licences alongside.
const cascadiaMono = localFont({
  src: [{ path: "./fonts/cascadia-mono-latin-wght.woff2", weight: "200 700", style: "normal" }],
  variable: "--font-cascadia-mono",
  display: "swap",
  fallback: ["Consolas", "ui-monospace", "monospace"],
});
const plexArabic = localFont({
  src: [
    { path: "./fonts/ibm-plex-sans-arabic-arabic-400.woff2", weight: "400", style: "normal" },
    { path: "./fonts/ibm-plex-sans-arabic-arabic-600.woff2", weight: "600", style: "normal" },
  ],
  variable: "--font-plex-arabic",
  display: "swap",
  preload: false, // only song names use it; most pages have no Arabic name
  // No generated fallback face: it would be local Arial with no unicode-range, and catch Latin.
  adjustFontFallback: false,
  declarations: [{ prop: "unicode-range", value: "U+0600-06FF, U+0750-077F, U+0870-08FF, U+FB50-FDFF, U+FE70-FEFF" }],
});

export const metadata: Metadata = {
  title: { default: "OMU", template: "%s | OMU" },
  description: "One Man Union Production. Describe a song; your crew produces, mixes and masters it.",
};

/*
 * Clerk in OMU's black-and-glass language (D-046). Its CSS lives in the "clerk" cascade layer
 * (declared in globals.css below Tailwind's utilities), so these element classes actually win.
 * The sign-in pages finish this in their own screen pass.
 */
const clerkAppearance = {
  cssLayerName: "clerk",
  variables: {
    colorPrimary: "#f5f0e8",
    colorPrimaryForeground: "#0e0d0c",
    colorNeutral: "#f5f0e8",
    colorBackground: "#1c1b18",
    colorForeground: "#f5f0e8",
    colorMutedForeground: "rgba(245,240,232,0.7)",
    colorInput: "#0e0d0c",
    colorInputForeground: "#f5f0e8",
    colorBorder: "rgba(245,240,232,0.45)",
    colorRing: "#f5f0e8",
    colorDanger: "#ff8a7a",
    colorWarning: "#f2c36b",
    borderRadius: "12px",
    fontFamily: "var(--font-inter)",
  },
  elements: {
    // The card sits in a liquid-glass panel over the auth pages' video (D-046).
    cardBox: "liquid-glass rounded-3xl border-0 shadow-none",
    card: "bg-black/55 shadow-none",
    footer: "bg-transparent [background-image:none] border-t border-n6 [&_*]:[-webkit-text-fill-color:currentColor] [&_*]:[background-image:none]",
    headerTitle: "font-serif text-[1.75rem] font-normal text-n1",
    headerSubtitle: "text-n2",
    socialButtonsBlockButton: "glass-pill border border-n5 shadow-none hover:bg-white/10",
    socialButtonsBlockButtonText: "text-n1 font-medium",
    dividerLine: "bg-n5",
    dividerText: "text-n1", // D-047: n3 measured 2.5:1 and n2 3.8:1 over the glass; n1 passes
    formFieldLabel: "text-n1",
    formFieldInput: "rounded-xl border border-n4 bg-black/60 shadow-none",
    formButtonPrimary:
      "rounded-full bg-white hover:bg-white/85 shadow-none [background-image:none] before:hidden after:hidden text-black normal-case [&_svg]:hidden",
    footerActionText: "text-n2",
    footerActionLink: "text-n1 font-medium underline underline-offset-4 hover:text-n2",
  },
} as const;

const clerkLocalization = {
  signIn: { start: { title: "Sign in to OMU", subtitle: "Welcome back. Your crew is ready." } },
  signUp: {
    start: {
      title: "Join OMU",
      subtitle: PERSONAL_MODE ? "Your crew is ready when you are." : "Start with 15 free credits. No card needed.",
    },
  },
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  const page = (
    <html lang="en" className={`${inter.variable} ${instrumentSerif.variable} ${cascadiaMono.variable} ${plexArabic.variable} h-full`}>
      <body className="min-h-full">
        <Providers>{children}</Providers>
      </body>
    </html>
  );
  // Local auth (D-041): no login, so no Clerk on the page and no Clerk keys needed.
  if (LOCAL_AUTH) return page;
  return (
    <ClerkProvider appearance={clerkAppearance} localization={clerkLocalization}>
      {page}
    </ClerkProvider>
  );
}
