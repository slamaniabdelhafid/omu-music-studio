import type { Schemas } from "@/lib/api/client";

type Voices = Schemas["VoicesOut"];
type Profile = Schemas["VoiceProfileOut"];

/** Whether "Sing it in my voice" can be switched on, and why not (D-162). */
export function voiceSwitch(voices: Voices | undefined, loadFailed = false): {
  enabled: boolean;
  reason: string | null;
  profiles: Profile[];
  disclosure: string;
} {
  const disclosure = voices?.disclosure ?? "";
  if (!voices && loadFailed) {
    return { enabled: false, reason: "Couldn’t check your voice models. Reload the page.", profiles: [], disclosure };
  }
  if (!voices) return { enabled: false, reason: "Checking your voice models…", profiles: [], disclosure };
  const profiles = voices.profiles.filter((p) => p.status === "ready");
  if (!voices.conversion) {
    return { enabled: false, reason: "Voice conversion is off: it works only during a GPU session (scripts/gpu.py session start).", profiles, disclosure };
  }
  if (!profiles.length) {
    return { enabled: false, reason: "No voice model yet: train and register one with scripts/voice.py (see the README).", profiles, disclosure };
  }
  return { enabled: true, reason: null, profiles, disclosure };
}
