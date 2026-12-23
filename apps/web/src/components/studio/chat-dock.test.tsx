import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ChatDock, editsStay, type ChatDockProps, type Exchange } from "@/components/studio/chat-dock";
import { ApiError, type Schemas } from "@/lib/api/client";

const EDITS: Schemas["EditsOut"] = { version_id: "v1", version_number: 1, carries_over_to_new_versions: false, scope_note: "These edits belong to version 1. A new version starts with no edits; these stay on this one.", schema_version: 1, batches: [], effective: {}, can_undo: false, can_redo: false };

function result(over: Partial<Schemas["ChatOut"]> = {}): Schemas["ChatOut"] {
  return {
    kind: "mix_edit",
    reply: "More reverb on the chorus. 1 mix change applied.",
    applied: [{ op: "add_effect", track: "mix", effect: "reverb", mix: 0.3, range: { start_s: 80, end_s: 90 } }],
    clamped: [],
    rejected: [],
    regeneration: null,
    question: null,
    user_message_id: "u1",
    reply_message_id: "r1",
    edits: EDITS,
    ...over,
  };
}

function setup(over: Partial<ChatDockProps> = {}) {
  const props: ChatDockProps = {
    messages: [],
    exchanges: [],
    onSend: vi.fn(async () => result()),
    onConfirm: vi.fn(async () => undefined),
    confirmBlockedBecause: null,
    nextVersion: 2,
    ...over,
  };
  render(<ChatDock {...props} />);
  return props;
}

describe("ChatDock", () => {
  it("sends the message and clears the box", async () => {
    const p = setup();
    const box = screen.getByLabelText("Ask for a change");
    await userEvent.type(box, "more reverb from 1:20 to 1:30");
    await userEvent.click(screen.getByRole("button", { name: /^Ask$/ }));
    expect(p.onSend).toHaveBeenCalledWith("more reverb from 1:20 to 1:30");
    expect(box).toHaveValue("");
  });

  it("sends with Ctrl+Enter, not with a plain Enter", async () => {
    const p = setup();
    const box = screen.getByLabelText("Ask for a change");
    await userEvent.type(box, "louder{Enter}");
    expect(p.onSend).not.toHaveBeenCalled();
    await userEvent.type(box, "{Control>}{Enter}{/Control}");
    expect(p.onSend).toHaveBeenCalledOnce();
  });

  it("keeps the text and shows the API's reason when sending fails", async () => {
    setup({ onSend: vi.fn(async () => Promise.reject(new ApiError(409, { detail: "song has no finished version to edit yet" }))) });
    await userEvent.type(screen.getByLabelText("Ask for a change"), "louder");
    await userEvent.click(screen.getByRole("button", { name: /^Ask$/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("song has no finished version to edit yet");
    expect(screen.getByLabelText("Ask for a change")).toHaveValue("louder");
  });

  it("shows the decision, the changes applied, adjusted and refused", () => {
    const x: Exchange = {
      text: "more reverb",
      result: result({ clamped: ["op 1 (add_effect): mix 2 is outside 0..1, used 1"], rejected: ["op 2: unknown op 'warp'"] }),
    };
    setup({ exchanges: [x] });
    expect(screen.getByText("Mix change")).toBeInTheDocument();
    expect(within(screen.getByRole("list", { name: "Changes applied" })).getByText("Reverb 30 % wet on Mix, 1:20–1:30")).toBeInTheDocument();
    expect(screen.getByText(/Adjusted: op 1/)).toBeInTheDocument();
    expect(screen.getByText(/Not applied: op 2/)).toBeInTheDocument();
  });

  it("puts the answer under its message once the song's messages include it", () => {
    const x: Exchange = { text: "more reverb", result: result() };
    setup({
      exchanges: [x],
      messages: [
        { id: "u1", seq: 3, role: "user", content: "more reverb", generation_id: null, created_at: "2026-10-21T10:00:00Z" },
        { id: "r1", seq: 4, role: "assistant", content: "More reverb on the chorus. 1 mix change applied.", generation_id: null, created_at: "2026-10-21T10:00:00Z" },
      ],
    });
    expect(screen.getAllByText("more reverb")).toHaveLength(1);
    expect(screen.getAllByText("Mix change")).toHaveLength(1);
  });

  const creative: Exchange = {
    text: "new drums",
    result: result({
      kind: "creative_edit",
      reply: "New drums need new audio.",
      applied: [],
      regeneration: { entry_stage: "generation", rationale: "New drums need new takes.", needs_gpu: true, edits_carry_over: false, edits_left_behind: 0 },
    }),
  };

  it("runs new audio only after the confirm, with the quoted entry stage", async () => {
    const p = setup({ exchanges: [creative] });
    expect(screen.getByText("New audio")).toBeInTheDocument();
    expect(screen.getByText(/rented GPU/)).toBeInTheDocument();
    expect(p.onConfirm).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Make version 2" }));
    expect(p.onConfirm).toHaveBeenCalledWith("new drums", creative.result.regeneration);
    expect(await screen.findByRole("status")).toHaveTextContent("Version 2 is on its way");
  });

  it("says why new audio can't start, and leaves the confirm disabled", () => {
    setup({ exchanges: [creative], confirmBlockedBecause: "The rented GPU is stopped, so new audio can’t be made right now." });
    expect(screen.getByText(/GPU is stopped/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Make version 2" })).toBeDisabled();
  });

  it("can be declined", async () => {
    const p = setup({ exchanges: [creative] });
    await userEvent.click(screen.getByRole("button", { name: "Not now" }));
    expect(p.onConfirm).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Make version 2" })).not.toBeInTheDocument();
  });

  it("says the edits stay on the current version and the new one starts without them (D-083)", () => {
    const left: Exchange = {
      ...creative,
      result: { ...creative.result, regeneration: { ...creative.result.regeneration!, edits_left_behind: 2 } },
    };
    setup({ exchanges: [left] });
    expect(screen.getByText("Your 2 mix edits stay on version 1; version 2 starts without them.")).toBeInTheDocument();
  });
});

describe("editsStay", () => {
  it("words the carry-over rule for none, one and several edits", () => {
    expect(editsStay(0, 4)).toBe("Version 4 starts with no mix edits.");
    expect(editsStay(1, 4)).toBe("Your 1 mix edit stays on version 3; version 4 starts without it.");
    expect(editsStay(3, 2)).toBe("Your 3 mix edits stay on version 1; version 2 starts without them.");
  });
});
