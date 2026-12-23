"use client";

import { UploadSimple } from "@phosphor-icons/react";
import { useId, useRef, useState } from "react";
import { Banner } from "@/components/ui/banner";
import { buttonVariants } from "@/components/ui/button";
import { uploadRules } from "@/lib/api/uploads";
import { chatError } from "@/lib/studio";

/**
 * Pick an audio file and hand it to `onFile` (which uploads and links it). Shows "Uploading" while
 * that runs and the API's reason if it fails. A native file input underneath, so it works with
 * the keyboard and screen readers.
 */
export function AudioFileButton({
  label,
  onFile,
  disabled = false,
}: {
  label: string;
  onFile: (file: File) => Promise<unknown>;
  disabled?: boolean;
}) {
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function pick(file: File | undefined) {
    if (!file) return;
    setBusy(true);
    setError(null);
    try {
      await onFile(file);
    } catch (err) {
      setError(chatError(err));
    } finally {
      setBusy(false);
      if (input.current) input.current.value = "";
    }
  }

  return (
    <div className="flex flex-col gap-1.5">
      <label
        htmlFor={id}
        className={buttonVariants({ variant: "secondary", size: "sm", className: "cursor-pointer self-start has-[:disabled]:cursor-default" })}
      >
        <UploadSimple aria-hidden />
        {busy ? "Uploading" : label}
        <input
          ref={input}
          id={id}
          type="file"
          accept={uploadRules.ACCEPT}
          disabled={disabled || busy}
          onChange={(e) => void pick(e.currentTarget.files?.[0])}
          className="sr-only"
        />
      </label>
      {error && (
        <Banner tone="error" compact className="rounded-lg">
          {error}
        </Banner>
      )}
    </div>
  );
}
