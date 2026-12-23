/**
 * Accessibility checks run inside the page (D-137). No third-party checker: the common ones are
 * MPL/GPL-family licensed, and OMU is published under a permissive licence later.
 *
 * - contrastIssues: every visible text node's colour against the background actually behind it
 *   (the nearest ancestor with an opaque enough background, alpha-blended over the ones below),
 *   against WCAG AA (4.5:1; 3:1 for large text: 24 px, or 18.66 px bold).
 * - unnamedControls: buttons, links, inputs, selects, sliders, checkboxes and radios without an
 *   accessible name (text, aria-label, aria-labelledby, a <label>, or title).
 * - overflow: does the page or any element stick out sideways past the viewport?
 */
import type { Page } from "@playwright/test";

export type ContrastIssue = { text: string; ratio: number; need: number; fg: string; bg: string };

export async function contrastIssues(page: Page): Promise<ContrastIssue[]> {
  return page.evaluate(() => {
    type RGBA = [number, number, number, number];
    // Any CSS colour (rgb, oklab, oklch, color()) to sRGB through a 1x1 canvas.
    const cv = document.createElement("canvas");
    cv.width = cv.height = 1;
    const g = cv.getContext("2d", { willReadFrequently: true })!;
    const cache = new Map<string, RGBA>();
    const parse = (c: string): RGBA => {
      const hit = cache.get(c);
      if (hit) return hit;
      g.clearRect(0, 0, 1, 1);
      g.fillStyle = "rgba(0,0,0,0)";
      g.fillStyle = c;
      g.fillRect(0, 0, 1, 1);
      const d = g.getImageData(0, 0, 1, 1).data;
      const out: RGBA = [d[0], d[1], d[2], d[3] / 255];
      cache.set(c, out);
      return out;
    };
    const over = (top: RGBA, under: RGBA): RGBA => {
      const a = top[3] + under[3] * (1 - top[3]);
      if (a === 0) return [0, 0, 0, 0];
      return [0, 1, 2].map((i) => (top[i] * top[3] + under[i] * under[3] * (1 - top[3])) / a).concat(a) as RGBA;
    };
    const lum = ([r, g, b]: RGBA) => {
      const f = (v: number) => {
        const x = v / 255;
        return x <= 0.03928 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4);
      };
      return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
    };
    const bgOf = (el: Element | null): RGBA => {
      const stack: RGBA[] = [];
      for (let e = el; e; e = e.parentElement) {
        const cs = getComputedStyle(e);
        if (cs.backgroundImage && cs.backgroundImage !== "none") return [-1, -1, -1, -1]; // a gradient or image: skip
        const c = parse(cs.backgroundColor);
        if (c[3] > 0) stack.push(c);
        if (c[3] >= 0.99) break;
      }
      let bg: RGBA = [0, 0, 0, 1]; // the app's ground is black
      for (let i = stack.length - 1; i >= 0; i--) bg = over(stack[i], bg);
      return bg;
    };
    const out: { text: string; ratio: number; need: number; fg: string; bg: string }[] = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    const seen = new Set<Element>();
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      const text = (n.textContent ?? "").trim();
      const el = n.parentElement;
      if (!text || !el || seen.has(el)) continue;
      seen.add(el);
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      if (r.width === 0 || r.height === 0 || cs.visibility === "hidden" || Number(cs.opacity) < 0.1) continue;
      if (el.closest("[aria-hidden='true'], .sr-only, :disabled, [disabled], option, nextjs-portal")) continue;
      // Effective opacity of the element and its ancestors (dimmed muted clips, disabled groups).
      let alpha = 1;
      for (let e: Element | null = el; e; e = e.parentElement) alpha *= Number(getComputedStyle(e).opacity);
      if (alpha < 0.95) continue; // dimmed on purpose (inactive); judged by its own state
      const bg = bgOf(el);
      if (bg[0] < 0) continue;
      const fgRaw = parse(cs.color);
      const fg = over(fgRaw, bg);
      const [l1, l2] = [lum(fg), lum(bg)].sort((a, b) => b - a);
      const ratio = (l1 + 0.05) / (l2 + 0.05);
      const size = parseFloat(cs.fontSize);
      const bold = Number(cs.fontWeight) >= 700;
      const need = size >= 24 || (size >= 18.66 && bold) ? 3 : 4.5;
      if (ratio + 0.01 < need) out.push({ text: text.slice(0, 50), ratio: Math.round(ratio * 100) / 100, need, fg: cs.color, bg: `rgb(${bg.slice(0, 3).map(Math.round).join(",")})` });
    }
    return out;
  });
}

export async function unnamedControls(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const sel = "button, a[href], input:not([type=hidden]), select, textarea, [role=slider], [role=button], [role=checkbox], [role=tab], [role=menuitem]";
    const out: string[] = [];
    for (const el of document.querySelectorAll<HTMLElement>(sel)) {
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0 || el.closest("[aria-hidden='true'], nextjs-portal")) continue;
      const labelledby = el.getAttribute("aria-labelledby");
      const byIds = labelledby ? labelledby.split(" ").map((id) => document.getElementById(id)?.textContent ?? "").join("") : "";
      const labels = (el as HTMLInputElement).labels ? [...((el as HTMLInputElement).labels ?? [])].map((l) => l.textContent ?? "").join("") : "";
      const name = (el.getAttribute("aria-label") ?? "") + byIds + labels + (el.textContent ?? "").trim() + (el.getAttribute("title") ?? "") + (el.getAttribute("placeholder") ?? "");
      if (!name.trim()) out.push(el.outerHTML.slice(0, 120));
    }
    return out;
  });
}

export async function overflow(page: Page): Promise<{ page: number; elements: string[] }> {
  return page.evaluate(() => {
    // Phase 5 review B-2: a clipping ancestor no longer excuses anything. A box whose content is
    // wider than the box (cut off, or scrolling sideways) is reported, unless the box is meant to
    // scroll or clip sideways ([data-scroll-x]: the timeline lanes, the mixer strips) or it is a
    // single line ending in an ellipsis (truncated text, on purpose).
    const elements: string[] = [];
    for (const el of document.querySelectorAll<HTMLElement>("body *")) {
      if (el.scrollWidth <= el.clientWidth + 1 || el.clientWidth === 0) continue;
      const cs = getComputedStyle(el);
      if (cs.overflowX === "visible" && el !== document.scrollingElement) continue; // its parent is judged
      if (cs.textOverflow === "ellipsis") continue;
      if (el.closest("[data-scroll-x], nextjs-portal, select, canvas, .sr-only")) continue;
      elements.push(`${el.tagName.toLowerCase()}.${(el.className?.toString() ?? "").slice(0, 70)} +${el.scrollWidth - el.clientWidth}px`);
    }
    return { page: document.documentElement.scrollWidth - window.innerWidth, elements: elements.slice(0, 10) };
  });
}
