import { DownloadSimple } from "@phosphor-icons/react";
import { cn } from "cn";

/**
 * A signed audio URL as a download: `dl` asks the API to send it as an attachment under this
 * name (D-114). The `download` attribute alone is ignored across origins (web and API differ).
 */
export function downloadUrl(src: string, name: string): string {
  return `${src}${src.includes("?") ? "&" : "?"}dl=${encodeURIComponent(name)}`;
}

export function DownloadLink({ src, name, className }: { src: string; name: string; className?: string }) {
  return (
    <a
      href={downloadUrl(src, name)}
      download
      aria-label={`Download ${name}`}
      className={cn("inline-flex items-center gap-1.5 text-ui text-n2 transition-colors duration-150 hover:text-n1", className)}
    >
      <DownloadSimple aria-hidden size={16} />
      Download
    </a>
  );
}
