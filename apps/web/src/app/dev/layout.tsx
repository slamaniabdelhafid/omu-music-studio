import { notFound } from "next/navigation";

// Design previews are a development tool: in production builds every /dev route is a 404,
// decided on the server (not just in the client components underneath).
export const dynamic = "force-dynamic";

export default function DevLayout({ children }: { children: React.ReactNode }) {
  if (process.env.NODE_ENV === "production") notFound();
  return children;
}
