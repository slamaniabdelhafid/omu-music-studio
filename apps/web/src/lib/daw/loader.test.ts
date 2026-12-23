import { afterEach, describe, expect, it, vi } from "vitest";
import { AudioQueue, decodePeaks, type LoadItem } from "./loader";

function bytes(text: string): ArrayBuffer {
  return new TextEncoder().encode(text).buffer as ArrayBuffer;
}

/** fetch answers each URL with its own text as the body ("bad" decodes fail; 404 for "missing"). */
function fakeFetch() {
  const calls: string[] = [];
  vi.stubGlobal("fetch", async (url: string) => {
    calls.push(url);
    if (url.includes("missing")) return new Response("no", { status: 404 });
    return new Response(bytes(url), { status: 200, headers: { "content-length": String(url.length) } });
  });
  return calls;
}

const decode = async (data: ArrayBuffer) => {
  const text = new TextDecoder().decode(data);
  if (text.includes("bad")) throw new Error("can't decode");
  return text;
};

async function settle(q: AudioQueue<string>, ids: string[]) {
  await vi.waitFor(() => {
    for (const id of ids) expect(["ready", "error"]).toContain(q.getSnapshot().get(id)?.status);
  });
}

afterEach(() => vi.unstubAllGlobals());

describe("AudioQueue", () => {
  it("loads one file at a time, in the order given, preferring the light preview", async () => {
    const calls = fakeFetch();
    const ready: string[] = [];
    const q = new AudioQueue<string>(decode, (id, buf) => ready.push(`${id}:${buf}`));
    const items: LoadItem[] = [
      { id: "mix", url: "/o/mix", preview_url: "/p/mix" },
      { id: "drums", url: "/o/drums", preview_url: "/p/drums" },
    ];
    q.add(items);
    await settle(q, ["mix", "drums"]);
    expect(calls).toEqual(["/p/mix", "/p/drums"]);
    expect(ready).toEqual(["mix:/p/mix", "drums:/p/drums"]);
  });

  it("falls back to the original when the preview can't be decoded, and never loads an id twice", async () => {
    const calls = fakeFetch();
    const q = new AudioQueue<string>(decode, () => {});
    q.add([{ id: "a", url: "/o/a", preview_url: "/p/bad" }]);
    q.add([{ id: "a", url: "/o/a", preview_url: "/p/bad" }]);
    await settle(q, ["a"]);
    expect(calls).toEqual(["/p/bad", "/o/a"]);
    expect(q.getSnapshot().get("a")?.status).toBe("ready");
  });

  it("reports a failure, and retry() tries again", async () => {
    fakeFetch();
    const q = new AudioQueue<string>(decode, () => {});
    const item = { id: "x", url: "/o/missing" };
    q.add([item]);
    await settle(q, ["x"]);
    expect(q.getSnapshot().get("x")).toMatchObject({ status: "error", error: "download failed (404)" });
    item.url = "/o/x";
    q.retry(item);
    await settle(q, ["x"]);
    expect(q.getSnapshot().get("x")?.status).toBe("ready");
  });

  it("after close() and open() (React's development remount), unfinished files load again", async () => {
    fakeFetch();
    const q = new AudioQueue<string>(decode, () => {});
    q.add([{ id: "a", url: "/o/a" }]);
    q.close();
    q.open();
    q.add([{ id: "a", url: "/o/a" }]);
    await settle(q, ["a"]);
    expect(q.getSnapshot().get("a")?.status).toBe("ready");
  });

  it("done() marks a fresh recording ready without a download", () => {
    const calls = fakeFetch();
    const q = new AudioQueue<string>(decode, () => {});
    q.done("take");
    expect(q.getSnapshot().get("take")?.status).toBe("ready");
    expect(calls).toEqual([]);
  });
});

describe("decodePeaks", () => {
  it("turns the server's bytes into 0..1 peaks", () => {
    const p = decodePeaks({ rate: 48000, block: 512, frames: 1024, peaks: btoa(String.fromCharCode(0, 255)) });
    expect(Array.from(p.data)).toEqual([0, 1]);
    expect(p).toMatchObject({ rate: 48000, block: 512, frames: 1024 });
  });
});

describe("AudioQueue after a remount", () => {
  it("a cached reopen loads every file, none left waiting (review S1)", async () => {
    fakeFetch();
    const q = new AudioQueue<string>(decode, () => {});
    const items = ["a", "b", "c", "d"].map((id) => ({ id, url: `/o/${id}` }));
    q.add(items);
    q.close();
    q.open();
    q.add(items);
    await settle(q, ["a", "b", "c", "d"]);
    expect(["a", "b", "c", "d"].map((id) => q.getSnapshot().get(id)?.status)).toEqual(["ready", "ready", "ready", "ready"]);
  });
});

describe("downloads over a shaky tunnel (D-136)", () => {
  it("a server error is tried again by itself; a 404 is not", async () => {
    let calls = 0;
    vi.stubGlobal("fetch", async (url: string) => {
      calls++;
      if (url.includes("flaky") && calls === 1) return new Response("busy", { status: 502 });
      if (url.includes("gone")) return new Response("no", { status: 404 });
      return new Response(bytes(url), { status: 200 });
    });
    const q = new AudioQueue<string>(decode, () => {});
    q.add([{ id: "f", url: "/o/flaky" }]);
    await vi.waitFor(() => expect(q.getSnapshot().get("f")?.status).toBe("ready"), { timeout: 5000 });
    expect(calls).toBe(2);
    calls = 0;
    q.add([{ id: "g", url: "/o/gone" }]);
    await vi.waitFor(() => expect(q.getSnapshot().get("g")?.status).toBe("error"));
    expect(calls).toBe(1);
  });
});
