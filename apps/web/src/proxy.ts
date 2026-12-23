import { clerkMiddleware } from "@clerk/nextjs/server";
import { NextResponse } from "next/server";
import { LOCAL_AUTH } from "@/lib/modes";

// Clerk session handling for every request. Access control is resource-based (Clerk's current
// guidance): the signed-in area's layout calls redirectToSignIn() when signed out (D-035), so a new page under it is
// protected by construction rather than by URL pattern. The API verifies the session JWT
// independently on every call. (Next 16 renamed middleware to proxy.)
// Local auth (D-041) has no sessions: pass every request through without touching Clerk.
export default LOCAL_AUTH ? () => NextResponse.next() : clerkMiddleware();

export const config = {
  matcher: [
    // Skip Next internals and static files, unless found in search params
    "/((?!_next|[^?]*\.(?:html?|css|js(?!on)|jpe?g|webp|png|gif|svg|ttf|woff2?|ico|csv|docx?|xlsx?|zip|webmanifest)).*)",
    "/(api|trpc)(.*)",
  ],
};
