"use client";

import { ArrowCounterClockwise, CircleNotch, Microphone, PaperPlaneTilt, WarningCircle } from "@phosphor-icons/react";
import Link from "next/link";
import { useCallback, useEffect, useId, useRef, useState, useSyncExternalStore, type FormEvent, type KeyboardEvent } from "react";
import { AudioAttach, TagInput, TextureSlider, type Attached, type UploadStatus } from "@/components/create/fields";
import { MoodPad } from "@/components/create/mood-pad";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Input, Select, Textarea } from "@/components/ui/field";
import { PageHeader } from "@/components/ui/page";
import type { Schemas } from "@/lib/api/client";
import { lengthPhrase, readBack } from "@/lib/brief";
import { CREW } from "@/lib/crew";
import { INSPIRE_WARNING, missingField, modeNotes } from "@/lib/create-modes";
import { lengthNotes } from "@/lib/length-notes";
import { PERSONAL_MODE } from "@/lib/modes";
import { voiceSwitch } from "@/lib/voice-switch";

const PROMPT_MAX = 2000;
const LYRICS_MAX = 6000;
const DRAFT_KEY = "omu.create.draft";

export type CreateSubmit = Schemas["CreateSongIn"];

type Draft = {
  prompt: string;
  lyrics: string;
  language: string; // "" = let the model detect it (D-126)
  takesWanted: number; // 0 = the server's number
  title: string;
  mood: { valence: number; energy: number };
  texture: number;
  tags: string[];
  durationS: number;
  references: Attached[];
  sample: Attached[];
  // The free switches (D-148 to D-150): all off by default.
  autoMood: boolean;
  autoLength: boolean;
  inspire: boolean;
  inspireMain: number; // which reference is sent as audio in Inspire mode
  voiceId: string; // "" = the AI voice; else a ready voice profile (D-162)
};

const EMPTY: Draft = {
  prompt: "", lyrics: "", language: "", takesWanted: 0, title: "", mood: { valence: 0, energy: 0 }, texture: 0, tags: [],
  durationS: 150, references: [], sample: [],
  autoMood: false, autoLength: false, inspire: false, inspireMain: 0, voiceId: "",
};

// Per-tab draft so "Get more credits" (or a reload) doesn't lose the brief. Storage can be
// unavailable (private mode, blocked site data): every access is guarded and optional.
function readDraft(): Draft | null {
  try {
    const raw = sessionStorage.getItem(DRAFT_KEY);
    return raw ? { ...EMPTY, ...(JSON.parse(raw) as Partial<Draft>) } : null;
  } catch {
    return null;
  }
}
function writeDraft(d: Draft | null) {
  try {
    if (d) sessionStorage.setItem(DRAFT_KEY, JSON.stringify(d));
    else sessionStorage.removeItem(DRAFT_KEY);
  } catch {
    /* storage unavailable: the draft simply isn't kept */
  }
}
const noop = () => () => {};

/**
 * Create Song ("form with a live brief"; surface brief apps-web-src-app-app-create). Inputs on the
 * left; on the right the song's card reads back what the crew will make and who does what, and
 * the send button sits under it so the member confirms what they read.
 */
export function CreateView({
  credits,
  cost,
  takes,
  submitting,
  error,
  onSubmit,
  voices,
  voicesFailed,
}: {
  credits: number | undefined;
  cost: number | undefined;
  takes: number;
  submitting: boolean;
  error: string | null;
  onSubmit: (body: CreateSubmit, done: { onSent: () => void }) => void;
  voices?: Schemas["VoicesOut"];
  voicesFailed?: boolean;
}) {
  const voice = voiceSwitch(voices, voicesFailed);
  const ids = { prompt: useId(), lyrics: useId(), title: useId(), length: useId(), send: useId() };
  const form = useRef<HTMLFormElement>(null);
  const promptRef = useRef<HTMLTextAreaElement>(null);
  const [d, setD] = useState<Draft>(EMPTY);
  const set = useCallback(<K extends keyof Draft>(key: K, v: Draft[K]) => setD((prev) => ({ ...prev, [key]: v })), []);
  const [missingPrompt, setMissingPrompt] = useState(false);
  const [missingOther, setMissingOther] = useState<"lyrics" | "reference" | null>(null);
  // The Inspire alert goes as soon as the field is filled, not at the next send.
  const stillMissing =
    (missingOther === "lyrics" && !d.lyrics.trim()) ||
    (missingOther === "reference" && d.references.length === 0);
  const [refStatus, setRefStatus] = useState<UploadStatus>({ uploading: 0, failed: 0 });
  const [sampleStatus, setSampleStatus] = useState<UploadStatus>({ uploading: 0, failed: 0 });

  // Offer an unsent draft from earlier in this tab (read only on the client: no hydration mismatch).
  const savedDraft = useSyncExternalStore(noop, () => sessionStorage.getItem(DRAFT_KEY), () => null);
  const [draftHandled, setDraftHandled] = useState(false);
  const untouched = JSON.stringify(d) === JSON.stringify(EMPTY);
  const offerRestore = !!savedDraft && untouched && !draftHandled;
  useEffect(() => {
    if (!untouched) writeDraft(d);
  }, [d, untouched]);

  const modeDraft = {
    prompt: d.prompt, lyrics: d.lyrics, references: d.references.length,
    autoMood: d.autoMood, autoLength: d.autoLength, inspire: d.inspire,
  };
  const uploading = refStatus.uploading + sampleStatus.uploading;
  const failed = refStatus.failed + sampleStatus.failed;
  // Personal mode (D-040): runs are free, so no price, balance or "not enough credits".
  const short = !PERSONAL_MODE && credits !== undefined && cost !== undefined && credits < cost;
  const brief = readBack({
    prompt: d.prompt, lyrics: d.lyrics, ...d.mood, texture: d.texture, tags: d.tags, durationS: d.durationS,
    referenceCount: d.references.length, hasSample: d.sample.length > 0,
    takes: d.takesWanted >= 2 && d.takesWanted < takes ? d.takesWanted : takes,
    autoMood: d.autoMood, autoLength: d.autoLength,
  });
  const cardTitle = d.title.trim() || d.prompt.trim().split(/[.!?\n]/)[0].slice(0, 70) || "Untitled song";

  function submit(e?: FormEvent) {
    e?.preventDefault();
    if (submitting || uploading || failed || short) return;
    const missing = missingField({ ...modeDraft, references: d.references.length });
    if (missing === "prompt") {
      setMissingPrompt(true);
      promptRef.current?.focus();
      return;
    }
    if (missing) {
      setMissingOther(missing);
      return;
    }
    onSubmit(
      {
        title: d.title.trim() || null,
        project_id: null,
        input: {
          prompt: d.prompt.trim(),
          lyrics: d.lyrics.trim() || null,
          language: d.lyrics.trim() && d.language ? d.language : null,
          mood: { ...d.mood, texture: d.texture, tags: d.tags },
          reference_asset_ids: d.references.map((r) => r.id),
          sample_asset_id: d.sample[0]?.id ?? null,
          // Only a profile that is still ready and usable (a draft may hold an old one).
          voice_profile_id: voice.enabled && voice.profiles.some((p) => p.id === d.voiceId) ? d.voiceId : null,
          target_duration_s: d.durationS,
          auto_mood: d.autoMood,
          auto_length: d.autoLength,
          inspire: d.inspire,
          inspire_reference_index: d.inspire && d.references.length
            ? Math.min(d.inspireMain, d.references.length - 1)
            : null,
          takes: d.takesWanted >= 2 && d.takesWanted < takes ? d.takesWanted : null,
          instruction: null,
          preferred_candidate_index: null,
        },
      },
      { onSent: () => writeDraft(null) },
    );
  }

  // Ctrl/Cmd+Enter sends from anywhere in the form.
  function onKeyDown(e: KeyboardEvent<HTMLFormElement>) {
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      submit();
    }
  }

  const sendBlocked = uploading > 0 ? `Waiting for ${uploading} ${uploading === 1 ? "upload" : "uploads"}` : null;

  return (
    // Width (D-194): the form fills the width beside the rail; from 1680 px the brief's sections flow
    // into two columns (CSS columns, so reading and Tab order stay top to bottom, then the second
    // column); the crew panel is a full-height column on the right with Send right under the card.
    // In two columns the sections lose their top dividers: whichever lands first in the second
    // column would otherwise start ~30 px below the first (2026-12-19); the 40 px gap separates them.
    <form ref={form} onSubmit={submit} onKeyDown={onKeyDown} noValidate className="grid min-h-full grid-cols-[minmax(0,1fr)_minmax(380px,480px)] max-lg:grid-cols-1">
      <fieldset disabled={submitting} className="@container flex min-w-0 flex-col gap-10 px-4 pt-6 pb-16 sm:px-6 sm:pt-8 lg:px-10 min-[1680px]:block min-[1680px]:columns-2 min-[1680px]:gap-x-14 min-[1680px]:[&>*]:mb-10 min-[1680px]:[&>*]:break-inside-avoid min-[1680px]:[&>*]:max-w-none! min-[1680px]:[&>*]:border-t-0! min-[1680px]:[&>*]:pt-0!">
        <div className="-mb-2 [column-span:all]">
          <PageHeader title="New song" subtitle="Describe it once. Your crew takes it from there." />
        </div>

        {offerRestore && (
          <Banner
            className="max-w-[46rem] [column-span:all]"
            actions={
              <>
              <Button
                type="button"
                variant="secondary"
                size="sm"
                onClick={() => {
                  const saved = readDraft();
                  if (saved) setD(saved);
                  setDraftHandled(true);
                }}
              >
                <ArrowCounterClockwise aria-hidden /> Restore it
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => {
                  writeDraft(null);
                  setDraftHandled(true);
                }}
              >
                Start fresh
              </Button>
              </>
            }
          >
            You have an unsent brief from earlier.
          </Banner>
        )}

        <div className="flex max-w-[46rem] flex-col gap-2">
          <label htmlFor={ids.prompt} className="text-ui font-semibold text-n1">
            What’s the song about?
            {d.inspire && <span className="font-normal text-n3"> (optional in Inspire mode)</span>}
          </label>
          <Textarea
            id={ids.prompt}
            ref={promptRef}
            rows={3}
            maxLength={PROMPT_MAX}
            value={d.prompt}
            onChange={(e) => {
              set("prompt", e.currentTarget.value);
              if (missingPrompt) setMissingPrompt(false);
            }}
            aria-invalid={missingPrompt || undefined}
            aria-describedby={`${ids.prompt}-help`}
            placeholder="e.g. A late-night drive in the rain, missing someone, but hopeful by the last chorus."
            className="rounded-2xl border-n4 bg-white/[0.02] leading-relaxed placeholder:text-n3 placeholder:italic aria-invalid:border-alert"
          />
          <p id={`${ids.prompt}-help`} className="flex justify-between gap-4 text-caption text-n3">
            {missingPrompt ? (
              <span role="alert" className="flex items-center gap-1 text-alert">
                <WarningCircle aria-hidden className="size-3.5" /> Tell the crew what the song is about.
              </span>
            ) : (
              <span>The story, the feeling, a scene. A sentence or two is enough.</span>
            )}
            <span className="tabular">
              {d.prompt.length}/{PROMPT_MAX}
            </span>
          </p>
        </div>

        <div className="grid max-w-[46rem] gap-10 @[44rem]:grid-cols-[minmax(0,420px)_minmax(0,1fr)] min-[1680px]:max-[2199px]:grid-cols-1">
          <MoodPad value={d.mood} onChange={(m) => set("mood", m)} />
          <div className="flex flex-col gap-8 pt-1">
            <p className="text-ui leading-relaxed text-n2">
              Where the dot sits sets the feeling. Your crew turns it into tempo, harmony and sound.
            </p>
            <TextureSlider value={d.texture} onChange={(v) => set("texture", v)} />
            <TagInput value={d.tags} onChange={(v) => set("tags", v)} />
          </div>
        </div>

        <div className="flex max-w-[46rem] flex-col gap-2 border-t border-n7 pt-8">
          <label htmlFor={ids.lyrics} className="text-ui font-semibold text-n1">
            Lyrics{" "}
            <span className="font-normal text-n3">{d.inspire ? "(needed in Inspire mode)" : "(optional)"}</span>
          </label>
          <Textarea
            id={ids.lyrics}
            rows={4}
            maxLength={LYRICS_MAX}
            value={d.lyrics}
            onChange={(e) => set("lyrics", e.currentTarget.value)}
            placeholder="e.g. Headlights blur, I’m holding on…"
            aria-describedby={`${ids.lyrics}-help`}
            className="lyrics-text rounded-2xl border-n4 bg-white/[0.02] leading-relaxed placeholder:text-n3 placeholder:italic"
          />
          <p id={`${ids.lyrics}-help`} className="text-caption text-n3">
            {d.inspire ? "Inspire mode needs words to sing." : "Leave it empty and no words will be sung."}
          </p>
          <label className="mt-1 flex items-center gap-3 text-ui text-n2">
            Takes
            <Select
              size="compact"
              value={d.takesWanted ?? 0}
              onChange={(e) => set("takesWanted", Number(e.currentTarget.value))}
              className="w-auto"
            >
              <option value={0}>{takes} (usual)</option>
              {Array.from({ length: Math.max(0, takes - 2) }, (_, i) => i + 2).map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </Select>
          </label>
          <label className="mt-1 flex items-center gap-3 text-ui text-n2">
            Language of the lyrics
            <Select
              size="compact"
              value={d.language ?? ""}
              onChange={(e) => set("language", e.currentTarget.value)}
              className="w-auto"
            >
              <option value="">Detect it</option>
              {LANGUAGES.map(([code, name]) => (
                <option key={code} value={code}>
                  {name}
                </option>
              ))}
            </Select>
          </label>
        </div>

        <div className="flex max-w-[46rem] flex-col gap-2">
          <div className="flex items-baseline justify-between">
            <label htmlFor={ids.length} className="text-ui font-semibold text-n1">
              Length
            </label>
            <span className="tabular text-ui text-n2">{lengthPhrase(d.durationS)}</span>
          </div>
          <input
            id={ids.length}
            type="range"
            min={30}
            max={300}
            step={10}
            value={d.durationS}
            disabled={d.autoLength}
            onChange={(e) => set("durationS", Number(e.currentTarget.value))}
            aria-valuetext={lengthPhrase(d.durationS)}
            className="omu-range w-full"
            style={{ "--fill": `${((d.durationS - 30) / 270) * 100}%` } as React.CSSProperties}
          />
          {lengthNotes(d.prompt, d.durationS).map((note) => (
            <p key={note} role="note" className="text-ui text-n2">
              {note}
            </p>
          ))}
        </div>

        <fieldset className="flex max-w-[46rem] flex-col gap-3 border-t border-n7 pt-8">
          <legend className="text-ui font-semibold text-n1">Let the model be free</legend>
          <p className="text-caption text-n3">Off: OMU plans everything, as before. On: the music model decides more.</p>
          <label className="flex min-h-6 cursor-pointer items-center gap-3 text-ui text-n2 transition-colors hover:text-n1">
            <input type="checkbox" className="size-4 shrink-0 accent-n1" checked={d.autoMood} onChange={(e) => set("autoMood", e.currentTarget.checked)} />
            Auto mood: no mood curve, a short free description
          </label>
          <label className="flex min-h-6 cursor-pointer items-center gap-3 text-ui text-n2 transition-colors hover:text-n1">
            <input type="checkbox" className="size-4 shrink-0 accent-n1" checked={d.autoLength} onChange={(e) => set("autoLength", e.currentTarget.checked)} />
            Auto length: from your lyrics and sections, at most 4 minutes
          </label>
          <label className="flex min-h-6 cursor-pointer items-center gap-3 text-ui text-n2 transition-colors hover:text-n1">
            <input
              type="checkbox"
              className="size-4 shrink-0 accent-n1"
              checked={d.inspire}
              onChange={(e) => {
                set("inspire", e.currentTarget.checked);
                setMissingOther(null);
              }}
            />
            Inspire from my songs: the style comes from your reference songs
          </label>
          {modeNotes(modeDraft).map((note) => (
            <p key={note} role="note" className="text-caption text-n2">
              {note}
            </p>
          ))}
          {d.inspire && (
            <p role="note" className="flex items-start gap-1 text-caption text-alert">
              <WarningCircle aria-hidden className="mt-0.5 size-3.5 shrink-0" /> {INSPIRE_WARNING}
            </p>
          )}
          {d.inspire && d.references.length > 1 && (
            <label className="flex items-center gap-3 text-ui text-n2">
              Reference sent as audio
              <Select
                size="compact"
                value={Math.min(d.inspireMain, d.references.length - 1)}
                onChange={(e) => set("inspireMain", Number(e.currentTarget.value))}
                className="w-auto"
              >
                {d.references.map((r, i) => (
                  <option key={r.id} value={i}>
                    {r.original_filename ?? `Reference ${i + 1}`}
                  </option>
                ))}
              </Select>
            </label>
          )}
          {stillMissing && (
            <p role="alert" className="flex items-center gap-1 text-caption text-alert">
              <WarningCircle aria-hidden className="size-3.5" />
              {missingOther === "lyrics"
                ? "Inspire mode needs your lyrics."
                : "Inspire mode needs at least one reference song (add it below)."}
            </p>
          )}
        </fieldset>

        <fieldset id="voice-section" className="flex max-w-[46rem] flex-col gap-3 border-t border-n7 pt-8">
          <legend className="text-ui font-semibold text-n1">Your voice</legend>
          {/* 24 px tall at least (D-192); when off, n3 keeps AA contrast (n4 measured 4.11:1). */}
          <label className={`flex min-h-6 items-center gap-3 text-ui ${voice.enabled ? "cursor-pointer text-n2 transition-colors hover:text-n1" : "text-n3"}`}>
            <input
              type="checkbox"
              className="size-4 shrink-0 accent-n1"
              disabled={!voice.enabled}
              aria-describedby={voice.reason ? "voice-reason" : undefined}
              checked={voice.enabled && d.voiceId !== ""}
              onChange={(e) => set("voiceId", e.currentTarget.checked ? (voice.profiles[0]?.id ?? "") : "")}
            />
            Sing it in my voice (AI-converted)
          </label>
          {voice.reason && (
            <p id="voice-reason" role="note" className="text-caption text-n3">
              {voice.reason}
            </p>
          )}
          {voice.enabled && d.voiceId !== "" && voice.profiles.length > 1 && (
            <label className="flex min-h-6 items-center gap-3 text-ui text-n2">
              Voice model
              <Select size="compact" value={d.voiceId} onChange={(e) => set("voiceId", e.currentTarget.value)} className="w-auto">
                {voice.profiles.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </Select>
            </label>
          )}
          {voice.enabled && d.voiceId !== "" && (
            // The same quiet box the song page uses for the disclosure (D-192).
            <p role="note" className="flex items-start gap-2 rounded-lg border border-n6 bg-surface-2 px-3 py-2 text-caption text-n2">
              <Microphone aria-hidden weight="bold" className="mt-px size-3.5 shrink-0" />
              <span>
                The song will say: <span className="text-n1">“{voice.disclosure}”</span> If the voice step
                fails, you still get the song with the AI vocal, and its page says why.
              </span>
            </p>
          )}
        </fieldset>

        <div className="grid max-w-[46rem] grid-cols-2 gap-8 border-t border-n7 pt-8 max-sm:grid-cols-1">
          <AudioAttach
            kind="reference_upload"
            label="Hum it, sing it, or a song you love"
            hint="Up to 3: a voice memo of your melody, or tracks it should sound like. WAV, MP3, M4A, FLAC; 50 MB each."
            addLabel="Add a voice memo or track"
            noun="reference"
            max={3}
            value={d.references}
            onChange={(v) => set("references", v)}
            onStatus={setRefStatus}
          />
          <AudioAttach
            kind="sample_upload"
            label="A sample to build on"
            hint="1 clip the crew loops or flips into the song. WAV, MP3, M4A, FLAC; 25 MB."
            addLabel="Add a sample"
            noun="sample"
            max={1}
            value={d.sample}
            onChange={(v) => set("sample", v)}
            onStatus={setSampleStatus}
          />
        </div>

        <div className="flex max-w-[46rem] flex-col gap-2 border-t border-n7 pt-8">
          <label htmlFor={ids.title} className="text-ui font-semibold text-n1">
            Title <span className="font-normal text-n3">(optional)</span>
          </label>
          <Input
            id={ids.title}
            maxLength={200}
            value={d.title}
            onChange={(e) => set("title", e.currentTarget.value)}
            placeholder="We’ll use the start of your idea if you leave this empty"
            className="rounded-full border-n4 bg-white/[0.02] placeholder:text-n3 placeholder:italic"
          />
        </div>
      </fieldset>

      <aside aria-labelledby="brief-heading" className="sticky top-0 flex h-dvh flex-col gap-6 overflow-y-auto border-l border-n6 bg-surface-1 px-8 pt-8 pb-8 max-lg:static max-lg:h-auto max-lg:border-t max-lg:border-l-0 max-lg:px-4 sm:max-lg:px-6">
        <h2 id="brief-heading" className="sr-only">
          Your brief
        </h2>
        {/* The song's card: what it is, then who on the crew does what with it. */}
        <section aria-label="Song card" className="liquid-glass flex flex-col gap-5 rounded-3xl p-6">
          <div className="flex flex-col gap-2">
            <p className="line-clamp-2 text-heading font-semibold text-n1">{cardTitle}</p>
            <p className="font-serif text-title leading-snug text-n1">
              {d.prompt.trim() ? brief.headline : "Tell the crew what it’s about, and your brief writes itself here."}
            </p>
          </div>
          <ul aria-label="Your crew" className="flex flex-col border-t border-n5">
            {CREW.map((m) => (
              <li key={m.role} className="grid grid-cols-[7.5rem_1fr] gap-3 border-b border-n6 py-2.5 last:border-b-0">
                <span className="label leading-5 whitespace-nowrap text-n1">{m.role}</span>
                <span className="text-ui text-n2">{brief.crew[m.role]}</span>
              </li>
            ))}
          </ul>
        </section>

        <div className="flex flex-col gap-3">
          {error && (
            <Banner tone="error" compact>
              {error}
            </Banner>
          )}
          {failed > 0 && (
            <Banner tone="error" compact>
              An upload failed. Remove it or add the file again before sending.
            </Banner>
          )}
          <Button
            type="submit"
            size="lg"
            disabled={submitting || uploading > 0 || failed > 0 || short}
            aria-describedby={ids.send}
            className="w-full"
          >
            {submitting || uploading ? (
              <CircleNotch aria-hidden className="motion-safe:animate-spin" />
            ) : (
              <PaperPlaneTilt aria-hidden weight="fill" />
            )}
            {submitting ? "Sending to the crew" : (sendBlocked ?? "Send to the crew")}
            {!PERSONAL_MODE && !submitting && !sendBlocked && cost !== undefined && (
              <span className="tabular border-l border-current/35 pl-2.5 font-normal">{cost} credits</span>
            )}
          </Button>
          <p id={ids.send} className="text-center text-caption text-n3">
            {PERSONAL_MODE ? (
              <>
                <kbd className="font-sans">Ctrl</kbd> + <kbd className="font-sans">Enter</kbd> sends
              </>
            ) : credits === undefined ? (
              "Checking your balance"
            ) : short ? (
              <>
                You need <span className="tabular">{cost}</span> credits and have <span className="tabular">{credits}</span>.{" "}
                <Link href="/billing" className="text-n1 underline">
                  Get more credits
                </Link>{" "}
                (your brief is saved).
              </>
            ) : (
              <>
                You have <span className="tabular">{credits}</span> credits. Refunded if the run stops.
                <span className="mt-1 block">
                  <kbd className="font-sans">Ctrl</kbd> + <kbd className="font-sans">Enter</kbd> sends
                </span>
              </>
            )}
          </p>
        </div>
      </aside>
    </form>
  );
}

// The singer's language (ACE-Step's vocal_language codes, D-126). The six the owner sings in
// come first; the API accepts any of ACE-Step's codes.
const LANGUAGES: [string, string][] = [
  ["en", "English"],
  ["fr", "French"],
  ["ru", "Russian"],
  ["ar", "Arabic"],
  ["es", "Spanish"],
  ["pt", "Portuguese (Brazilian)"],
  ["de", "German"],
  ["it", "Italian"],
  ["tr", "Turkish"],
  ["ja", "Japanese"],
  ["ko", "Korean"],
  ["zh", "Chinese"],
];
