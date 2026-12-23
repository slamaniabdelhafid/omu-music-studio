import { auth } from "@clerk/nextjs/server";
import { Ambient } from "@/components/landing/ambient";
import { Hero } from "@/components/landing/hero";
import { Navbar } from "@/components/landing/navbar";
import { Sections } from "@/components/landing/sections";
import { LOCAL_AUTH } from "@/lib/modes";

/**
 * The landing page (owner's spec, D-046). The app's home is /library. Local auth has no
 * sign-in, so "Open the studio" goes straight to /create; under Clerk it goes to /create when
 * signed in, else to sign-in. Under the hero, the concept in scroll-revealed sections (D-196).
 */
export default async function Landing() {
  const ctaHref = LOCAL_AUTH ? "/create" : (await auth()).userId ? "/create" : "/sign-in";
  return (
    <main className="relative isolate flex min-h-dvh w-full flex-col overflow-x-clip bg-black selection:bg-white selection:text-black">
      <Ambient />
      <Navbar />
      <Hero ctaHref={ctaHref} />
      <Sections ctaHref={ctaHref} />
    </main>
  );
}
