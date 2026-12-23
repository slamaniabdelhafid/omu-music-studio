/**
 * Builds apps/web/public/guide/OMU-Studio-Guide.pdf (the copy the app serves; the only one since
 * 2026-11-20) from docs/studio/OMU-Studio-Guide.md (the source).
 *
 *   node scripts/guide-pdf.mjs            (from apps/web; screenshots: OMU_GUIDE=1 npx playwright test e2e/guide-shots.spec.ts)
 *
 * No extra dependency: a small Markdown subset (headings, paragraphs, lists, tables, images with
 * captions, quotes, bold, italic, code) becomes a light, printable A4 HTML page, which Chromium
 * (Playwright's) prints. Every chapter (# heading) starts on a new page; the table of contents
 * gets its page numbers by printing each chapter alone and counting its pages, and the script
 * checks that the full document has the same number of pages, so the numbers are right.
 */
import { chromium } from "@playwright/test";
import { readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const DOCS = join(here, "..", "..", "..", "docs", "studio");
const SRC = join(DOCS, "OMU-Studio-Guide.md");
const OUT = join(here, "..", "public", "guide", "OMU-Studio-Guide.pdf"); // served at /guide/…
const TMP = join(DOCS, ".guide-build.html");

// --- Markdown subset --------------------------------------------------------------------------
const esc = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
const inline = (s) =>
  esc(s)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>");
const slug = (s) => s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");

function parse(md) {
  const fm = {};
  let body = md;
  const m = md.match(/^---\n([\s\S]*?)\n---\n/);
  if (m) {
    for (const line of m[1].split("\n")) {
      const [k, ...v] = line.split(":");
      fm[k.trim()] = v.join(":").trim();
    }
    body = md.slice(m[0].length);
  }
  const lines = body.replace(/\r/g, "").split("\n");
  const chapters = []; // { title, id, html, sections: [{title,id}] }
  let cur = null;
  let out = [];
  let i = 0;
  const flush = () => {
    if (cur) cur.html = out.join("\n");
    out = [];
  };
  while (i < lines.length) {
    const line = lines[i];
    if (/^# /.test(line)) {
      flush();
      const title = line.slice(2).trim();
      cur = { title, id: slug(title), sections: [], html: "" };
      chapters.push(cur);
      out.push(`<h1 id="${cur.id}">${inline(title)}</h1>`);
      i++;
    } else if (/^##+ /.test(line)) {
      const level = line.match(/^#+/)[0].length;
      const title = line.replace(/^#+ /, "").trim();
      const id = `${cur?.id ?? "x"}-${slug(title)}`;
      if (level === 2) cur?.sections.push({ title, id });
      out.push(`<h${level} id="${id}">${inline(title)}</h${level}>`);
      i++;
    } else if (/^!\[/.test(line)) {
      const im = line.match(/^!\[([^\]]*)\]\(([^)]+)\)/);
      out.push(`<figure><img src="${im[2]}" alt="${esc(im[1])}"><figcaption>${inline(im[1])}</figcaption></figure>`);
      i++;
    } else if (/^\|/.test(line)) {
      const rows = [];
      while (i < lines.length && /^\|/.test(lines[i])) rows.push(lines[i++]);
      const cells = (r) => r.replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      const head = cells(rows[0]);
      const bodyRows = rows.slice(2).map(cells);
      out.push(
        `<table><thead><tr>${head.map((h) => `<th>${inline(h)}</th>`).join("")}</tr></thead><tbody>${bodyRows
          .map((r) => `<tr>${r.map((c) => `<td>${inline(c)}</td>`).join("")}</tr>`)
          .join("")}</tbody></table>`,
      );
    } else if (/^> /.test(line)) {
      const q = [];
      while (i < lines.length && /^> ?/.test(lines[i])) q.push(lines[i++].replace(/^> ?/, ""));
      out.push(`<blockquote>${inline(q.join(" "))}</blockquote>`);
    } else if (/^(\d+\.|-) /.test(line)) {
      const ordered = /^\d+\./.test(line);
      const items = [];
      while (i < lines.length && (/^(\d+\.|-) /.test(lines[i]) || /^ {2,}\S/.test(lines[i]))) {
        const l = lines[i++];
        if (/^(\d+\.|-) /.test(l)) items.push({ text: l.replace(/^(\d+\.|-) /, ""), sub: [] });
        else if (/^ {2,}- /.test(l)) items.at(-1).sub.push(l.trim().slice(2));
        else if (items.at(-1).sub.length) items.at(-1).sub[items.at(-1).sub.length - 1] += " " + l.trim();
        else items.at(-1).text += " " + l.trim();
      }
      const tag = ordered ? "ol" : "ul";
      out.push(
        `<${tag}>${items
          .map((it) => `<li>${inline(it.text)}${it.sub.length ? `<ul>${it.sub.map((s) => `<li>${inline(s)}</li>`).join("")}</ul>` : ""}</li>`)
          .join("")}</${tag}>`,
      );
    } else if (line.trim() === "") {
      i++;
    } else {
      const p = [];
      while (i < lines.length && lines[i].trim() !== "" && !/^(#|!\[|\||> |\d+\. |- )/.test(lines[i])) p.push(lines[i++].trim());
      out.push(`<p>${inline(p.join(" "))}</p>`);
    }
  }
  flush();
  return { fm, chapters };
}

// --- Page ------------------------------------------------------------------------------------
const CSS = `
@page { size: A4; margin: 18mm 17mm 20mm 17mm; }
* { box-sizing: border-box; }
html { font-family: "Segoe UI", Inter, Arial, sans-serif; font-size: 10.5pt; color: #1b1f24; line-height: 1.5; }
body { margin: 0; }
h1 { font-size: 22pt; margin: 0 0 10pt; padding-bottom: 6pt; border-bottom: 2pt solid #ff6b3d; break-before: page; break-after: avoid; }
h2 { font-size: 14pt; margin: 16pt 0 6pt; color: #0f5e57; break-after: avoid; }
h3 { font-size: 11.5pt; margin: 12pt 0 4pt; break-after: avoid; }
p { margin: 0 0 7pt; }
ul, ol { margin: 0 0 8pt; padding-left: 18pt; }
li { margin: 0 0 3pt; }
strong { color: #000; }
code { font-family: Consolas, monospace; font-size: 9.5pt; background: #f1f3f5; padding: 0 2pt; border-radius: 2pt; }
table { width: 100%; border-collapse: collapse; margin: 4pt 0 10pt; font-size: 9.5pt; break-inside: auto; }
tr { break-inside: avoid; }
th { text-align: left; background: #eef6f5; color: #0f3d39; font-weight: 600; }
th, td { border: 0.6pt solid #cfd6dc; padding: 3.5pt 5pt; vertical-align: top; }
figure { margin: 8pt 0 12pt; break-inside: avoid; text-align: center; }
figure img { max-width: 100%; max-height: 165mm; border: 0.6pt solid #cfd6dc; border-radius: 3pt; }
figcaption { font-size: 8.5pt; color: #5b6570; margin-top: 3pt; font-style: italic; }
blockquote { margin: 8pt 0; padding: 7pt 10pt; background: #fff4ee; border-left: 3pt solid #ff6b3d; }
.cover { height: 250mm; display: flex; flex-direction: column; justify-content: center; }
.cover .brand { font-family: Georgia, serif; font-size: 40pt; letter-spacing: 0.02em; }
.cover .title { font-size: 30pt; font-weight: 700; margin-top: 6pt; }
.cover .sub { font-size: 14pt; color: #4a5560; margin-top: 4pt; }
.cover .bar { width: 60mm; height: 3pt; background: linear-gradient(90deg,#2cc9b8,#ff6b3d); margin: 14pt 0; }
.cover .meta { font-size: 10pt; color: #5b6570; }
.toc { break-before: page; }
.toc h1 { break-before: avoid; }
.toc .ch { display: flex; gap: 6pt; font-weight: 600; margin-top: 7pt; }
.toc .ch .dots { flex: 1; border-bottom: 0.8pt dotted #9aa4ad; transform: translateY(-3pt); }
.toc .sec { margin-left: 14pt; font-size: 9.5pt; color: #4a5560; }
`;

function page({ fm, chapters }, toc, only) {
  const cover = `<section class="cover"><div class="brand">OMU</div><div class="title">${esc(fm.title ?? "OMU Studio")}</div><div class="sub">${esc(fm.subtitle ?? "")}</div><div class="bar"></div><div class="meta">${esc(fm.version ?? "")}</div></section>`;
  const tocHtml = `<section class="toc"><h1 style="break-before:avoid">Contents</h1>${chapters
    .map(
      (c) =>
        `<div class="ch"><span>${inline(c.title)}</span><span class="dots"></span><span>${toc?.[c.id] ?? "00"}</span></div>${c.sections
          .map((s) => `<div class="sec">${inline(s.title)}</div>`)
          .join("")}`,
    )
    .join("")}</section>`;
  const body =
    only === "cover" ? cover : only === "toc" ? tocHtml.replace('class="toc"', 'class="toc" style="break-before:avoid"') : only ? only.html.replace("<h1 ", '<h1 style="break-before:avoid" ') : cover + tocHtml + chapters.map((c) => c.html).join("\n");
  return `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>${esc(fm.title ?? "")}</title><style>${CSS}</style></head><body>${body}</body></html>`;
}

const pagesOf = (pdf) => (pdf.toString("latin1").match(/\/Type\s*\/Page[^s]/g) ?? []).length;
const footer = `<div style="width:100%;font-size:8pt;color:#7a848d;text-align:center;font-family:Segoe UI,Arial,sans-serif"><span class="pageNumber"></span></div>`;

const doc = parse(readFileSync(SRC, "utf8"));
const browser = await chromium.launch();
const pg = await browser.newPage();
async function render(html, numbered) {
  writeFileSync(TMP, html);
  await pg.goto(pathToFileURL(TMP).href, { waitUntil: "load" });
  await pg.evaluate(() => Promise.all([...document.images].map((im) => (im.complete ? 0 : new Promise((r) => (im.onload = im.onerror = r))))));
  return pg.pdf({ format: "A4", printBackground: true, displayHeaderFooter: numbered, headerTemplate: "<div></div>", footerTemplate: footer, preferCSSPageSize: true });
}
try {
  // Pages per part, then the table of contents' numbers.
  const coverPages = pagesOf(await render(page(doc, null, "cover"), true));
  const tocPages = pagesOf(await render(page(doc, null, "toc"), true));
  const toc = {};
  let at = coverPages + tocPages + 1;
  const counts = [];
  for (const c of doc.chapters) {
    const n = pagesOf(await render(page(doc, null, c), true));
    toc[c.id] = at;
    counts.push(`${c.title}: p. ${at} (${n})`);
    at += n;
  }
  const pdf = await render(page(doc, toc), true);
  const total = pagesOf(pdf);
  if (total !== at - 1) throw new Error(`page count ${total} differs from the parts' sum ${at - 1}: the contents' numbers would be wrong`);
  writeFileSync(OUT, pdf);
  console.log(counts.join("\n"));
  console.log(`wrote ${OUT}: ${total} pages, ${(pdf.length / 1e6).toFixed(1)} MB`);
} finally {
  await browser.close();
  if (!process.env.GUIDE_KEEP_HTML) rmSync(TMP, { force: true });
}
