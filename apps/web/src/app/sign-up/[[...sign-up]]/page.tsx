import { SignUp } from "@clerk/nextjs";
import type { Metadata } from "next";
import { redirect } from "next/navigation";
import { AuthFrame } from "@/components/shell/auth-frame";
import { LOCAL_AUTH } from "@/lib/modes";

export const metadata: Metadata = { title: "Create your account" };

export default function SignUpPage() {
  if (LOCAL_AUTH) redirect("/library"); // nothing to sign in to (D-041); never a 404 (D-035)
  return (
    <AuthFrame headline={<>Join the union.<br />Bring the song.</>}>
      <SignUp signInUrl="/sign-in" fallbackRedirectUrl="/library" />
    </AuthFrame>
  );
}
