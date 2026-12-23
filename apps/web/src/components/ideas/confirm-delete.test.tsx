import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ConfirmDelete } from "@/components/ideas/confirm-delete";
import { ApiError } from "@/lib/api/client";

describe("ConfirmDelete", () => {
  it("asks first, saying what goes with it, and deletes only on the second press", async () => {
    const del = vi.fn(async () => undefined);
    render(<ConfirmDelete what="take 1" detail="Its recording is removed too." onDelete={del} />);
    await userEvent.click(screen.getByRole("button", { name: "Delete take 1" }));
    expect(del).not.toHaveBeenCalled();
    expect(screen.getByText("Delete take 1? Its recording is removed too.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(del).toHaveBeenCalledOnce();
  });

  it("can be cancelled", async () => {
    const del = vi.fn(async () => undefined);
    render(<ConfirmDelete what="idea 2" detail="x" onDelete={del} />);
    await userEvent.click(screen.getByRole("button", { name: "Delete idea 2" }));
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(del).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Delete idea 2" })).toBeInTheDocument();
  });

  it("puts focus on Cancel, closes on Escape and gives focus back to Delete", async () => {
    const del = vi.fn(async () => undefined);
    render(<ConfirmDelete what="idea 3" detail="x" onDelete={del} />);
    await userEvent.click(screen.getByRole("button", { name: "Delete idea 3" }));
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    expect(del).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Delete idea 3" })).toHaveFocus();
  });

  it("shows why the server refused", async () => {
    const del = vi.fn(async () => Promise.reject(new ApiError(409, { detail: "this take is still used by a track of a song version" })));
    render(<ConfirmDelete what="take 1" detail="x" onDelete={del} />);
    await userEvent.click(screen.getByRole("button", { name: "Delete take 1" }));
    await userEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("still used by a track");
  });
});
