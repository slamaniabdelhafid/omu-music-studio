import { SignIn } from "@clerk/nextjs";
import type { Metadata } from "next";
import { redirect } from "next/navigation";
import { AuthFrame } from "@/components/shell/auth-frame";
import { LOCAL_AUTH } from "@/lib/modes";

export const metadata: Metadata = { title: "Sign in" };

export default function SignInPage() {
  if (LOCAL_AUTH) redirect("/library"); // nothing to sign in to (D-041); never a 404 (D-035)
  return (
    <AuthFrame headline={<>One person.<br />A whole crew.</>}>
      <SignIn signUpUrl="/sign-up" fallbackRedirectUrl="/library" />
    </AuthFrame>
  );
}
