import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { SnapshotsPanel, type SnapshotsPanelProps } from "@/components/studio/snapshots-panel";
import { ApiError } from "@/lib/api/client";

function setup(over: Partial<SnapshotsPanelProps> = {}) {
  const props: SnapshotsPanelProps = {
    snapshots: [
      { id: "s1", name: "first mix", ops: 3 },
      { id: "s2", name: "louder chorus", ops: 1 },
    ],
    versionNumber: 2,
    onTake: vi.fn(async () => undefined),
    onRestore: vi.fn(async () => undefined),
    ...over,
  };
  render(<SnapshotsPanel {...props} />);
  return props;
}

describe("SnapshotsPanel", () => {
  it("lists the version's snapshots with their edit counts", () => {
    setup();
    const list = within(screen.getByRole("list", { name: "Saved snapshots" }));
    expect(list.getByText("first mix")).toBeInTheDocument();
    expect(list.getByText("3 edits")).toBeInTheDocument();
    expect(list.getByText("1 edit")).toBeInTheDocument();
    expect(screen.getByText(/as they are now \(version 2\)/)).toBeInTheDocument();
  });

  it("says when there are none", () => {
    setup({ snapshots: [] });
    expect(screen.getByText("No snapshots of this version yet.")).toBeInTheDocument();
  });

  it("shows loading before the list arrives", () => {
    setup({ snapshots: undefined });
    expect(screen.getByText("Loading snapshots…")).toBeInTheDocument();
  });

  it("takes a named snapshot and clears the name", async () => {
    const p = setup();
    const box = screen.getByLabelText(/Save the edits as they are now/);
    expect(screen.getByRole("button", { name: "Take snapshot" })).toBeDisabled();
    await userEvent.type(box, "  before new drums ");
    await userEvent.click(screen.getByRole("button", { name: "Take snapshot" }));
    expect(p.onTake).toHaveBeenCalledWith("before new drums");
    expect(box).toHaveValue("");
    expect(screen.getByRole("status")).toHaveTextContent("Saved “before new drums”.");
  });

  it("restores only after a second step that says nothing is lost", async () => {
    const p = setup();
    await userEvent.click(screen.getByRole("button", { name: "Restore first mix" }));
    expect(p.onRestore).not.toHaveBeenCalled();
    expect(screen.getByText(/current edits are saved as a snapshot first/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Restore" }));
    expect(p.onRestore).toHaveBeenCalledWith("s1");
    expect(screen.getByRole("status")).toHaveTextContent("Restored “first mix”.");
  });

  it("can cancel a restore", async () => {
    const p = setup();
    await userEvent.click(screen.getByRole("button", { name: "Restore louder chorus" }));
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(p.onRestore).not.toHaveBeenCalled();
    expect(screen.queryByText(/saved as a snapshot first/)).not.toBeInTheDocument();
  });

  it("shows the API's reason when saving fails, and keeps the name", async () => {
    setup({ onTake: vi.fn(async () => Promise.reject(new ApiError(409, { detail: "song has no finished version to edit yet" }))) });
    const box = screen.getByLabelText(/Save the edits as they are now/);
    await userEvent.type(box, "x");
    await userEvent.click(screen.getByRole("button", { name: "Take snapshot" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("song has no finished version to edit yet");
    expect(box).toHaveValue("x");
  });
});
