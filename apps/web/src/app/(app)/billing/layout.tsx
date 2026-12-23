import { redirect } from "next/navigation";
import { PERSONAL_MODE } from "@/lib/modes";

// No billing in personal mode (D-040): the route lands on the library instead of 404ing (D-035).
export default function BillingLayout({ children }: LayoutProps<"/billing">) {
  if (PERSONAL_MODE) redirect("/library");
  return children;
}
