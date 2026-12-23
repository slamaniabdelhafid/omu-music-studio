import { auth } from "@clerk/nextjs/server";
import { AppFrame } from "@/components/shell/app-rail";
import { LOCAL_AUTH } from "@/lib/modes";

export default async function AppLayout({ children }: LayoutProps<"/">) {
  // Every page in the signed-in area requires a session. redirectToSignIn() always redirects;
  // auth.protect() answers 404 to requests it doesn't classify as page loads (e.g. some
  // client-side navigations right after sign-up), which surfaced as a 404 on /library.
  // Local auth (D-041) has no sign-in: the API serves its one owner.
  if (!LOCAL_AUTH) {
    const { userId, redirectToSignIn } = await auth();
    if (!userId) return redirectToSignIn();
  }
  return <AppFrame>{children}</AppFrame>;
}
