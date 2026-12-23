"use client";

import { MusicNotesSimple, Paperclip, X } from "@phosphor-icons/react";
import { useEffect, useId, useRef, useState, type DragEvent, type KeyboardEvent } from "react";
import { cn } from "cn";
import { Button } from "@/components/ui/button";
import { IconButton } from "@/components/ui/icon-button";
import { ApiError, type Schemas } from "@/lib/api/client";
import { uploadRules, useUploadAudio, type UploadKind } from "@/lib/api/uploads";
import { cleanTag, textureWord } from "@/lib/mood";

/** Texture: a standard slider from acoustic to electronic (same words as the brief). */
export function TextureSlider({ value, onChange }: { value: number; onChange: (v: number) => void }) {
  const id = useId();
  const pct = ((value + 1) / 2) * 100;
  const word = textureWord(value);
  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-baseline justify-between gap-3">
        <label htmlFor={id} className="text-ui font-semibold text-n1">
          Sound
        </label>
        <span className="text-ui text-n2 first-letter:uppercase">{word ?? "a mix of both"}</span>
      </div>
      <input
        id={id}
        type="range"
        min={-1}
        max={1}
        step={0.05}
        value={value}
        onChange={(e) => onChange(Number(e.currentTarget.value))}
        aria-valuetext={word ? word : "A mix of acoustic and electronic"}
        className="omu-range w-full"
        style={{ "--fill": `${pct}%` } as React.CSSProperties}
      />
      <div aria-hidden className="flex justify-between text-caption text-n3">
        <span>acoustic</span>
        <span>electronic</span>
      </div>
    </div>
  );
}

const MAX_TAGS = 12;

/** Up to 12 short feeling words. Enter or comma adds; Backspace on an empty field removes the last. */
export function TagInput({ value, onChange }: { value: string[]; onChange: (tags: string[]) => void }) {
  const id = useId();
  const [draft, setDraft] = useState("");
  const full = value.length >= MAX_TAGS;
  function add(raw: string) {
    const tag = cleanTag(raw);
    if (tag && !value.includes(tag) && !full) onChange([...value, tag]);
    setDraft("");
  }
  function onKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (e.key === "Enter" || e.key === ",") {
      e.preventDefault();
      add(draft);
    } else if (e.key === "Backspace" && !draft && value.length) {
      onChange(value.slice(0, -1));
    }
  }
  return (
    <div className="flex flex-col gap-2">
      <label htmlFor={id} className="text-ui font-semibold text-n1">
        Feeling words <span className="font-normal text-n3">(optional)</span>
      </label>
      <div className="flex min-h-11 flex-wrap items-center gap-1.5 rounded-2xl border border-n4 bg-white/[0.02] px-2 py-1.5 focus-within:outline-2 focus-within:outline-offset-2 focus-within:outline-n1">
        {value.map((tag) => (
          <span key={tag} className="glass-pill flex items-center gap-1 py-0.5 pr-1 pl-2.5 text-ui text-n1 ring-1 ring-white/15 ring-inset">
            {tag}
            <IconButton
              label={`Remove ${tag}`}
              variant="ghost"
              onClick={() => onChange(value.filter((t) => t !== tag))}
              className="size-6 rounded-full"
            >
              <X aria-hidden className="size-3" weight="bold" />
            </IconButton>
          </span>
        ))}
        <input
          id={id}
          value={draft}
          disabled={full}
          onChange={(e) => setDraft(e.currentTarget.value)}
          onKeyDown={onKeyDown}
          onBlur={() => draft && add(draft)}
          aria-describedby={`${id}-help`}
          placeholder={value.length ? "" : "e.g. rainy, late night, hopeful"}
          className="min-w-32 flex-1 bg-transparent py-1 text-ui text-n1 italic outline-none placeholder:text-n3 not-placeholder-shown:not-italic"
        />
      </div>
      <p id={`${id}-help`} className="text-caption text-n3">
        {full ? `That’s the limit of ${MAX_TAGS}.` : "Press Enter after each word."}
      </p>
    </div>
  );
}

export type Attached = Pick<Schemas["AssetOut"], "id" | "original_filename" | "duration_s">;

type Pending = { key: string; name: string; progress: number; error?: string };

export type UploadStatus = { uploading: number; failed: number };

/**
 * Attach audio (references or a sample): pick or drop files, upload them straight to storage
 * with progress, and list what's attached. Reports how many uploads are still running or have
 * failed, so the form can wait for them. Errors and progress are spoken, not only drawn.
 */
export function AudioAttach({
  kind,
  label,
  hint,
  addLabel,
  noun,
  max,
  value,
  onChange,
  onStatus,
}: {
  kind: UploadKind;
  label: string;
  hint: string;
  addLabel: string;
  /** For the button once something is attached: "Add another <noun>". */
  noun: string;
  max: number;
  value: Attached[];
  onChange: (next: Attached[]) => void;
  onStatus: (status: UploadStatus) => void;
}) {
  const upload = useUploadAudio();
  const ids = { label: useId(), hint: useId() };
  const input = useRef<HTMLInputElement>(null);
  const latest = useRef(value);
  const [pending, setPending] = useState<Pending[]>([]);
  const [announcement, setAnnouncement] = useState("");
  const [dragOver, setDragOver] = useState(false);
  const uploading = pending.filter((p) => !p.error).length;
  const failed = pending.filter((p) => p.error).length;
  const room = max - value.length - uploading;

  useEffect(() => {
    latest.current = value;
  }, [value]);
  useEffect(() => {
    onStatus({ uploading, failed });
  }, [uploading, failed, onStatus]);

  async function start(files: File[]) {
    const picked = files.slice(0, Math.max(room, 0));
    await Promise.all(
      picked.map(async (file) => {
        const key = `${file.name}-${file.size}-${Math.random()}`;
        setPending((p) => [...p, { key, name: file.name, progress: 0 }]);
        setAnnouncement(`Uploading ${file.name}`);
        try {
          const asset = await upload(file, kind, ({ loaded, total }) =>
            setPending((p) => p.map((x) => (x.key === key ? { ...x, progress: loaded / total } : x))),
          );
          latest.current = [...latest.current, asset];
          onChange(latest.current);
          setPending((p) => p.filter((x) => x.key !== key));
          setAnnouncement(`${file.name} uploaded`);
        } catch (err) {
          const why = err instanceof ApiError ? err.message : "The connection dropped.";
          const message = `Couldn’t upload ${file.name}. ${why} Check it’s an audio file and try again.`;
          setPending((p) => p.map((x) => (x.key === key ? { ...x, error: message } : x)));
          setAnnouncement(message);
        }
      }),
    );
    if (input.current) input.current.value = "";
  }

  function onDrop(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    setDragOver(false);
    if (room > 0) void start(Array.from(e.dataTransfer.files));
  }

  return (
    <div
      role="group"
      aria-labelledby={ids.label}
      onDragOver={(e) => {
        if (room > 0) {
          e.preventDefault();
          setDragOver(true);
        }
      }}
      onDragLeave={() => setDragOver(false)}
      onDrop={onDrop}
      className={cn("flex flex-col gap-2 rounded-2xl transition-[outline-color] duration-150", dragOver && "outline-2 outline-offset-4 outline-n1")}
    >
      <div className="flex flex-col gap-0.5">
        <span id={ids.label} className="text-ui font-semibold text-n1">
          {label}
        </span>
        <span id={ids.hint} className="text-caption text-n3">
          {hint}
        </span>
      </div>
      <ul className="flex flex-col gap-1.5">
        {value.map((a) => (
          <li key={a.id} className="flex items-center gap-3 rounded-2xl border border-n5 px-3 py-2 text-ui">
            <MusicNotesSimple aria-hidden className="size-4 shrink-0 text-n3" />
            <span className="min-w-0 flex-1 truncate text-n1">{a.original_filename ?? "Audio file"}</span>
            <IconButton
              label={`Remove ${a.original_filename ?? "file"}`}
              variant="ghost"
              className="rounded-full"
              onClick={() => onChange(value.filter((v) => v.id !== a.id))}
            >
              <X aria-hidden />
            </IconButton>
          </li>
        ))}
        {pending.map((p) => (
          <li key={p.key} className={cn("flex flex-col gap-1.5 rounded-2xl border px-3 py-2 text-ui", p.error ? "border-alert/70" : "border-n5")}>
            <span className="flex items-center gap-3">
              <span className="min-w-0 flex-1 truncate text-n1">{p.name}</span>
              {p.error ? (
                <IconButton
                  label={`Dismiss the failed upload of ${p.name}`}
                  variant="ghost"
                  className="rounded-full"
                  onClick={() => setPending((all) => all.filter((x) => x.key !== p.key))}
                >
                  <X aria-hidden />
                </IconButton>
              ) : (
                <span className="tabular text-caption text-n3">{Math.round(p.progress * 100)}%</span>
              )}
            </span>
            {p.error ? (
              <span className="text-alert">{p.error}</span>
            ) : (
              <span aria-hidden className="h-1 overflow-hidden rounded-full bg-n6">
                <span className="block h-full bg-n1 transition-[width] duration-200" style={{ width: `${p.progress * 100}%` }} />
              </span>
            )}
          </li>
        ))}
      </ul>
      <p aria-live="polite" className="sr-only">
        {announcement}
      </p>
      {room > 0 && (
        <>
          <input
            ref={input}
            type="file"
            accept={uploadRules.ACCEPT}
            multiple={max > 1}
            aria-hidden
            tabIndex={-1}
            className="sr-only"
            onChange={(e) => void start(Array.from(e.currentTarget.files ?? []))}
          />
          <Button
            type="button"
            variant="outline"
            onClick={() => input.current?.click()}
            aria-describedby={ids.hint}
            className="self-start border-dashed text-n2"
          >
            <Paperclip aria-hidden className="size-4" />
            {value.length ? `Add another ${noun}` : addLabel}
          </Button>
        </>
      )}
    </div>
  );
}
