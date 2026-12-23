// All landing-page text in one place (OMU_CHANGES.md §2), so wording can be edited without
// touching components. A link whose href is null is hidden: no dead links (D-046).

export const LANDING_COPY = {
  logo: "OMU",
  nav: [
    { label: "Studio", href: "/library" },
    { label: "Crew", href: null },
    { label: "About", href: null },
  ],
  signUp: "Sign Up",
  login: "Login",
  openStudio: "Open the studio",
  tagline: "ONE PERSON. A WHOLE PRODUCTION CREW.",
  heading: ["Describe the song you hear,", "and direct a whole crew to make it"],
  cta: "Open the studio",
  // Waitlist mode only (NEXT_PUBLIC_LANDING_WAITLIST=true): the button opens the email form.
  waitlistButton: "Request an invite",
  emailPlaceholder: "Enter your email to request an invite",
  emailConfirmation: "You will get an email when your seat is ready",
  emailLabel: "Email address",
  demo: { label: "Watch a demo", href: null as string | null },
  // The scroll sections (D-196): what OMU really does today, in plain words. No numbers, quotes,
  // logos or reviews. The voice section says plainly that it is still being built.
  sections: {
    describe: {
      kicker: "Describe it once",
      title: "Start with the song in your head.",
      body: "Write what it is about, set the mood on a two-axis pad, add lyrics if you have them, and hum a melody or bring a track it should sound like. That is the whole brief.",
    },
    crew: {
      kicker: "The crew",
      title: "Six roles, one song.",
      body: "Every song goes through the same crew, and each role leaves its mark on the song page, so you can see who did what.",
    },
    studio: {
      kicker: "The Studio",
      title: "Then make it yours.",
      body: "Open any finished song in the Studio: its parts as tracks, a mixer, fades, splits and vocal clean-up, and every edit can be undone. Or ask for a change in words, and see what the crew will do before it runs.",
    },
    honest: {
      kicker: "Honest about AI",
      title: "It says what the AI did.",
      body: "The music is AI-generated, and OMU never hides that. Takes are scored and the scores are shown. Mixes made with AI help are labelled AI-assisted.",
      voice:
        "Your own voice, and nobody else’s: OMU can turn a song’s vocal into your own voice, with a voice model trained only on your own recordings. It runs on a rented GPU, and every song made this way says so.",
    },
    closing: "Describe the first one.",
  },
} as const;
