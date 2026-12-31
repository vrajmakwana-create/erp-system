// Converts one Markdown document (with ```mermaid blocks) into a PDF.
// Usage (from tools/): node build_doc_pdf.mjs ../docs/Project_Detailed_Document_v1.md [out.pdf]
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { Marked, Renderer } from 'marked';
import { gfmHeadingId } from 'marked-gfm-heading-id';
import puppeteer from 'puppeteer';
import { renderMermaid } from '@mermaid-js/mermaid-cli';

const src = path.resolve(process.argv[2] || '../docs/Project_Detailed_Document_v1.md');
const out = path.resolve(process.argv[3] || src.replace(/\.md$/i, '.pdf'));
const md = fs.readFileSync(src, 'utf8');
const esc = (s) => s.replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]);

const browser = await puppeteer.launch({ headless: true });
try {
  // Render every mermaid block to SVG first.
  const defs = [];
  new Marked().walkTokens(new Marked().lexer(md), (t) => {
    if (t.type === 'code' && (t.lang || '').trim() === 'mermaid') defs.push(t.text);
  });
  const svgs = new Map();
  let n = 0;
  for (const def of defs) {
    const { data } = await renderMermaid(browser, def, 'svg', { backgroundColor: 'white', svgId: `mmd-${n++}` });
    svgs.set(def, Buffer.from(data).toString('utf8').replace(/^<\?xml[^>]*>\s*/, ''));
  }

  const marked = new Marked(gfmHeadingId(), {
    gfm: true,
    renderer: {
      code({ text, lang }) {
        if ((lang || '').trim() === 'mermaid') {
          // Fit the diagram into the A4 content box (178 x 230 mm ~ 673 x 870 px) without enlarging it.
          const svg = svgs.get(text);
          const vb = svg.match(/viewBox="([-\d.]+)[ ,]+([-\d.]+)[ ,]+([\d.]+)[ ,]+([\d.]+)"/);
          const [w, h] = vb ? [+vb[3], +vb[4]] : [673, 400];
          const s = Math.min(1, 673 / w, 820 / h);
          const sized = svg.replace(/<svg\b([^>]*)>/, (all, attrs) => {
            const a = attrs.replace(/\s(width|height)="[^"]*"/g, '').replace(/\sstyle="[^"]*"/, '');
            return `<svg${a} width="${Math.floor(w * s)}" height="${Math.floor(h * s)}">`;
          });
          return `<figure class="mermaid">${sized}</figure>`;
        }
        return `<pre><code>${esc(text)}</code></pre>\n`;
      },
      table(token) {
        return `<div class="tw">${Renderer.prototype.table.call(this, token)}</div>`;
      },
    },
  });
  const body = marked.parse(md);
  const title = (md.match(/^#\s+(.+)$/m) || [, path.basename(src)])[1];

  const html = `<!doctype html><html><head><meta charset="utf-8"><title>${esc(title)}</title>
<base href="${pathToFileURL(path.dirname(src) + path.sep).href}">
<style>
  body { font-family: "Segoe UI", Arial, sans-serif; font-size: 10.5pt; line-height: 1.45; color: #1f2328; }
  h1 { font-size: 20pt; color: #0b3d91; border-bottom: 3px solid #0b3d91; padding-bottom: 6px; margin-top: 0; }
  h2 { font-size: 15pt; color: #0b3d91; border-bottom: 1px solid #c8d1e0; padding-bottom: 4px; margin-top: 22px;
       break-after: avoid; }
  h3 { font-size: 12pt; color: #24292f; margin-top: 16px; break-after: avoid; }
  hr { display: none; }
  table { border-collapse: collapse; width: 100%; margin: 8px 0 12px; font-size: 9.5pt; }
  th, td { border: 1px solid #c8d1e0; padding: 4px 7px; text-align: left; vertical-align: top; }
  th { background: #e8eef8; }
  tr { break-inside: avoid; }
  code { font-family: Consolas, monospace; font-size: 9pt; background: #f3f5f8; padding: 0 3px; border-radius: 3px; }
  pre { background: #f3f5f8; border: 1px solid #dde3ec; border-radius: 4px; padding: 8px 10px; font-size: 8.5pt;
        white-space: pre-wrap; break-inside: avoid; }
  pre code { background: none; padding: 0; }
  figure.mermaid { margin: 10px 0 14px; text-align: center; break-inside: avoid; }
  figure.mermaid svg { max-width: 100%; }
  a { color: #0b5cd5; text-decoration: none; }
  strong { color: #111; }
</style></head><body>${body}</body></html>`;

  const page = await browser.newPage();
  await page.setContent(html, { waitUntil: 'load' });
  await page.pdf({
    path: out,
    format: 'A4',
    printBackground: true,
    margin: { top: '18mm', bottom: '18mm', left: '16mm', right: '16mm' },
    displayHeaderFooter: true,
    headerTemplate: `<div style="font-size:7.5pt;color:#6a737d;width:100%;padding:0 16mm;text-align:right">${esc(title)}</div>`,
    footerTemplate:
      '<div style="font-size:7.5pt;color:#6a737d;width:100%;text-align:center">Page <span class="pageNumber"></span> of <span class="totalPages"></span></div>',
  });
  console.log(`PDF written: ${out} (${defs.length} diagrams)`);
} finally {
  await browser.close();
}
