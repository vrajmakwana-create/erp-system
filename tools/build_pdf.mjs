#!/usr/bin/env node
// Builds the consolidated submission files for project 493560B into ../submission/:
//   493560B_<Name>_MainReport.pdf          all Markdown deliverables, labelled by day and topic
//   493560B_<Name>_Appendix_APISpecs.pdf   OpenAPI specs (rendered reference), Spectral lint report, monitoring configs
//   493560B_<Name>_FieldMappings.xlsx      copy of mappings/MAP_All_Domains_v1.xlsx
//
// Usage:  cd tools && npm install && node build_pdf.mjs
// Env:    SUBMITTER_NAME (file name part, default "VinetKakadea"), AUTHOR_NAME (default "Vinet Kakadea"),
//         BATCH_ID (default "{BatchID}").
// Only rendering happens here; document content is taken verbatim from the repository.

import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { Marked, Renderer } from 'marked';
import { gfmHeadingId } from 'marked-gfm-heading-id';
import yaml from 'js-yaml';
import puppeteer from 'puppeteer';
import { renderMermaid } from '@mermaid-js/mermaid-cli';
import { PDFDocument, StandardFonts, rgb } from 'pdf-lib';

const TOOLS = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(TOOLS, '..');
const BUILD = path.join(ROOT, 'build');
const OUT = path.join(ROOT, 'submission');
const MMD_CACHE = path.join(BUILD, 'mermaid');

const FILE_NAME = process.env.SUBMITTER_NAME || 'VinetKakadea';
const AUTHOR = process.env.AUTHOR_NAME || 'Vinet Kakadea';
const BATCH = process.env.BATCH_ID || '{BatchID}';
const PROJECT_CODE = '493560B';
const PROJECT_TITLE =
  "Custom API Integration between Client's ERP (SAP S/4HANA) and Financial Analytics Platform (Zetheta FinSight)";
const REPO = `FDE-9B-${AUTHOR}-${BATCH}`;

// Page geometry (must match the @page rules in CSS below). 96 CSS px per inch.
const MM = 96 / 25.4;
const PAGE = { w: 210, h: 297, top: 20, bottom: 18, side: 16 };
const CONTENT_W = (PAGE.w - 2 * PAGE.side) * MM; // portrait content width in px
const CONTENT_H = (PAGE.h - PAGE.top - PAGE.bottom) * MM;
const LAND_W = (PAGE.h - 2 * PAGE.side) * MM;
const LAND_H = (PAGE.w - PAGE.top - PAGE.bottom) * MM;
const A3_W = (420 - 2 * PAGE.side) * MM; // A3 landscape, used only for very wide diagrams
const A3_H = (297 - PAGE.top - PAGE.bottom) * MM;

// ---------------------------------------------------------------------------------------------
// Part lists
// ---------------------------------------------------------------------------------------------
const MAIN_PARTS = [
  ['README.md', 'Overview', 'README - Repository Overview'],
  ['docs/D0_Requirements_v1.md', 'Day 1', 'D0 Requirements'],
  ['docs/D1_Integration_Architecture_v1.md', 'Days 1-3', 'D1 Integration Architecture'],
  ['docs/D1a_Risk_Register_v1.md', 'Days 1-3', 'D1a Risk Register'],
  ['docs/D1b_Technology_Stack_Justification_v1.md', 'Days 1-3', 'D1b Technology Stack Justification'],
  ['docs/D2_API_Specification_v1.md', 'Days 4-5', 'D2 API Specification'],
  ['docs/D3_Data_Transformation_Specification_v1.md', 'Days 6-7', 'D3 Data Transformation Specification'],
  ['mappings/MAP_All_Domains_v1.md', 'Days 6-7', 'D3 Field Mappings - All Domains'],
  ['docs/D4_Error_Handling_Retry_Framework_v1.md', 'Day 8', 'D4 Error Handling & Retry Framework'],
  ['docs/D5_Reconciliation_and_Data_Quality_v1.md', 'Day 9', 'D5 Reconciliation & Data Quality'],
  ['docs/D6_Monitoring_Alerting_Specification_v1.md', 'Day 10', 'D6 Monitoring & Alerting Specification'],
  ['docs/D7_Integration_Testing_Plan_v1.md', 'Day 11', 'D7 Integration Testing Plan'],
  ['tests/TST_Functional.md', 'Day 11', 'D7 Test Scenarios - Functional'],
  ['tests/TST_NonFunctional.md', 'Day 11', 'D7 Test Scenarios - Non-Functional'],
  ['tests/TST_FailureInjection.md', 'Day 11', 'D7 Test Scenarios - Failure Injection'],
  ['tests/TST_Security.md', 'Day 11', 'D7 Test Scenarios - Security'],
  ['tests/TST_Reconciliation.md', 'Day 11', 'D7 Test Scenarios - Reconciliation'],
  ['tests/TST_Additional.md', 'Day 11', 'D7 Test Scenarios - Additional'],
  ['runbooks/D8_Deployment_Runbook_v1.md', 'Day 12', 'D8 Deployment Runbook & Rollback Procedure'],
  ['stakeholder/D9_Stakeholder_Communication_Plan_v1.md', 'Day 13', 'D9 Stakeholder Communication Plan'],
  ['stakeholder/D9a_Executive_Summary_CFO_v1.md', 'Day 13', 'D9a Executive Summary (CFO)'],
  ['stakeholder/D9b_Technical_Handoff_Client_IT_v1.md', 'Day 13', 'D9b Technical Handoff (Client IT)'],
  ['stakeholder/D9c_Technical_Design_Review_Platform_Engineering_v1.md', 'Day 13', 'D9c Technical Design Review (Platform Engineering)'],
  ['docs/QA_Checklist_Day14_v1.md', 'Day 14', 'Quality Assurance Checklist'],
  ['CHANGELOG.md', 'Days 1-15', 'Changelog'],
  ['presentation/Presentation_Outline.md', 'Day 15', 'Presentation Outline (Oral Defence)'],
].map(([file, day, title], i) => ({ kind: 'md', file, day, title, id: `p${String(i + 1).padStart(2, '0')}` }));

const APPX_PARTS = [
  { kind: 'openapi', file: 'api/API_SAP_Source.yaml', day: 'Days 4-5', title: 'Appendix A - SAP S/4HANA Source API (OpenAPI 3.0.3)' },
  { kind: 'openapi', file: 'api/API_FinSight_Destination.yaml', day: 'Days 4-5', title: 'Appendix B - FinSight Destination API (OpenAPI 3.0.3)' },
  { kind: 'md', file: 'api/LINT_REPORT.md', day: 'Days 4-5', title: 'Appendix C - Spectral Lint Report' },
  { kind: 'code', file: 'api/.spectral.yaml', lang: 'yaml', day: 'Days 4-5', title: 'Appendix C - Spectral Ruleset (.spectral.yaml)' },
  { kind: 'md', file: 'monitoring/README.md', day: 'Day 10', title: 'Appendix D - Monitoring Configuration Overview' },
  { kind: 'code', file: 'monitoring/prometheus_alert_rules.yaml', lang: 'yaml', day: 'Day 10', title: 'Appendix D - Prometheus Alert Rules' },
  { kind: 'code', file: 'monitoring/alertmanager_routes.yaml', lang: 'yaml', day: 'Day 10', title: 'Appendix D - Alertmanager Routes' },
  { kind: 'code', file: 'monitoring/logging_schema.json', lang: 'json', day: 'Day 10', title: 'Appendix D - Structured Logging Schema' },
  { kind: 'code', file: 'monitoring/grafana_dashboard_integration_overview.json', lang: 'json', day: 'Day 10', title: 'Appendix D - Grafana Dashboard (Integration Overview)' },
].map((p, i) => ({ ...p, id: `a${String(i + 1).padStart(2, '0')}` }));

const label = (p) => `${p.day} | ${p.title}`;

// ---------------------------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------------------------
const esc = (s) =>
  String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), 'utf8').replace(/^\uFEFF/, '');
const sha = (s) => crypto.createHash('sha1').update(s).digest('hex').slice(0, 12);

async function pool(items, n, fn) {
  const out = new Array(items.length);
  let next = 0;
  await Promise.all(
    Array.from({ length: Math.min(n, items.length) }, async () => {
      while (next < items.length) {
        const i = next++;
        out[i] = await fn(items[i], i);
      }
    }),
  );
  return out;
}

// ---------------------------------------------------------------------------------------------
// Mermaid: render every ```mermaid block once (cached by content hash) to an SVG with a unique id
// ---------------------------------------------------------------------------------------------
const mermaidSvgs = new Map(); // definition -> { svg, w, h }

async function renderAllMermaid(browser, defs) {
  fs.mkdirSync(MMD_CACHE, { recursive: true });
  const unique = [...new Set(defs)];
  let failures = 0;
  await pool(unique, 4, async (def) => {
    const id = `mmd-${sha(def)}`;
    const file = path.join(MMD_CACHE, `${id}.svg`);
    let svg;
    if (fs.existsSync(file)) svg = fs.readFileSync(file, 'utf8');
    else {
      try {
        const { data } = await renderMermaid(browser, def, 'svg', { backgroundColor: 'white', svgId: id });
        svg = Buffer.from(data).toString('utf8');
        fs.writeFileSync(file, svg);
      } catch (e) {
        failures++;
        console.error(`Mermaid render failed (${id}): ${e.message}`);
        return;
      }
    }
    const vb = svg.match(/viewBox="([-\d.]+)[ ,]+([-\d.]+)[ ,]+([\d.]+)[ ,]+([\d.]+)"/);
    mermaidSvgs.set(def, { svg, w: vb ? +vb[3] : CONTENT_W, h: vb ? +vb[4] : 400 });
  });
  console.log(`Mermaid: ${unique.length} unique diagrams, ${failures} failures`);
  if (failures) throw new Error('Mermaid rendering failed');
}

function mermaidFigure(def) {
  const m = mermaidSvgs.get(def);
  if (!m) return `<pre class="code"><code>${esc(def)}</code></pre>`;
  const maxH = CONTENT_H - 60;
  const pScale = Math.min(1, CONTENT_W / m.w, maxH / m.h);
  const lScale = Math.min(1, LAND_W / m.w, (LAND_H - 40) / m.h);
  // Wide diagrams that would be shrunk hard on a portrait page get their own landscape page; short wide ones stay
  // portrait unless the text would become too small (a landscape page costs a page break before and after).
  const landscape = lScale > pScale * 1.25 && (pScale < 0.55 || (pScale < 0.75 && m.h * lScale > 0.35 * LAND_H));
  // Very wide diagrams (landscape A4 would shrink them below 45%) go on an A3 landscape page instead.
  const a3Scale = Math.min(1, A3_W / m.w, (A3_H - 40) / m.h);
  const a3 = landscape && lScale < 0.45 && a3Scale > lScale * 1.2;
  const scale = a3 ? a3Scale : landscape ? lScale : pScale;
  const w = Math.floor(m.w * scale);
  const h = Math.floor(m.h * scale);
  const svg = m.svg
    .replace(/^<\?xml[^>]*>\s*/, '')
    .replace(/<svg\b([^>]*)>/, (all, attrs) => {
      const a = attrs.replace(/\s(width|height)="[^"]*"/g, '').replace(/\sstyle="[^"]*"/, '');
      return `<svg${a} width="${w}" height="${h}" style="width:${w}px;height:${h}px">`;
    });
  return `<figure class="mermaid${a3 ? ' landscape a3' : landscape ? ' landscape' : ''}">${svg}</figure>`;
}

// ---------------------------------------------------------------------------------------------
// Markdown -> HTML (one Marked instance per part so heading ids are unique across the report)
// ---------------------------------------------------------------------------------------------
function collectMermaid(md) {
  const defs = [];
  new Marked().walkTokens(new Marked().lexer(md), (t) => {
    if (t.type === 'code' && (t.lang || '').trim() === 'mermaid') defs.push(t.text);
  });
  return defs;
}

function mdToHtml(md, part, partsByFile) {
  const marked = new Marked(gfmHeadingId({ prefix: `${part.id}-` }), {
    gfm: true,
    renderer: {
      code({ text, lang }) {
        if ((lang || '').trim() === 'mermaid') return mermaidFigure(text);
        return `<pre class="code"><code${lang ? ` class="lang-${esc(lang)}"` : ''}>${esc(text)}</code></pre>\n`;
      },
      table(token) {
        // default table rendering, wrapped so the fit script can measure overflow
        return `<div class="tw">${Renderer.prototype.table.call(this, token)}</div>`;
      },
    },
  });
  let html = marked.parse(md);
  const docDir = path.posix.dirname(part.file);

  // Links: in-document anchors get the part prefix; links to other parts become internal links;
  // links to repo files not in this PDF are rendered as plain text; external links stay.
  html = html.replace(/<a href="([^"]*)"([^>]*)>([\s\S]*?)<\/a>/g, (all, href, rest, text) => {
    const h = href.replace(/&amp;/g, '&');
    if (/^(https?:|mailto:)/i.test(h)) return all;
    if (h.startsWith('#')) return `<a href="#${part.id}-${h.slice(1)}"${rest}>${text}</a>`;
    const [p, frag] = h.split('#');
    const target = path.posix.normalize(path.posix.join(docDir, decodeURIComponent(p)));
    const other = partsByFile.get(target);
    if (other) return `<a href="#${frag ? `${other.id}-${frag}` : `part-${other.id}`}">${text}</a>`;
    return `<span class="xref">${text}</span>`;
  });
  // Relative images resolve against the Markdown file's folder.
  html = html.replace(/<img([^>]*?)src="([^"]+)"/g, (all, pre, src) => {
    if (/^(https?:|data:|file:)/i.test(src)) return all;
    const abs = path.join(ROOT, docDir, decodeURIComponent(src));
    return `<img${pre}src="${pathToFileURL(abs).href}"`;
  });
  return html;
}

// ---------------------------------------------------------------------------------------------
// OpenAPI -> readable HTML reference
// ---------------------------------------------------------------------------------------------
const mdInline = new Marked({ gfm: true });
const mdBlock = (s) => (s ? `<div class="desc">${mdInline.parse(String(s))}</div>` : '');
const yamlBlock = (o) => `<pre class="code small"><code>${esc(yaml.dump(o, { lineWidth: 110, noRefs: true }))}</code></pre>`;
const MAX_EXAMPLE_LINES = 300; // keeps every current example complete; guards against huge future examples

function exampleBlock(value, title, specFile) {
  let text = typeof value === 'string' ? value : JSON.stringify(value, null, 2);
  const lines = text.split('\n');
  let note = '';
  if (lines.length > MAX_EXAMPLE_LINES) {
    text = lines.slice(0, MAX_EXAMPLE_LINES).join('\n');
    note = `<div class="note">Example truncated after ${MAX_EXAMPLE_LINES} of ${lines.length} lines; full example in <code>${esc(specFile)}</code>.</div>`;
  }
  return `<div class="ex"><div class="ex-title">${esc(title)}</div><pre class="code small"><code>${esc(text)}</code></pre>${note}</div>`;
}

function renderOpenApi(part) {
  const spec = yaml.load(read(part.file));
  const pid = part.id;
  const comp = spec.components || {};
  const refName = (ref) => ref.split('/').pop();
  const refAnchor = (ref) => {
    const parts = ref.replace(/^#\//, '').split('/');
    return `${pid}-${parts.slice(1).join('-')}`.replace(/[^A-Za-z0-9_-]/g, '_');
  };
  const resolve = (o) => {
    let guard = 0;
    while (o && o.$ref && guard++ < 10) {
      const segs = o.$ref.replace(/^#\//, '').split('/');
      o = segs.reduce((acc, k) => (acc ? acc[k.replace(/~1/g, '/').replace(/~0/g, '~')] : undefined), spec);
    }
    return o || {};
  };
  const typeOf = (s) => {
    if (!s) return '';
    if (s.$ref) return `<a href="#${refAnchor(s.$ref)}">${esc(refName(s.$ref))}</a>`;
    for (const k of ['allOf', 'oneOf', 'anyOf'])
      if (s[k]) return `${k}(${s[k].map(typeOf).join(', ')})`;
    if (s.type === 'array') return `array of ${typeOf(s.items)}`;
    let t = esc(s.type || (s.properties ? 'object' : 'any'));
    if (s.format) t += ` <span class="fmt">(${esc(s.format)})</span>`;
    if (s.nullable) t += ' | null';
    return t;
  };
  const constraints = (s) => {
    const c = [];
    for (const k of ['pattern', 'minimum', 'maximum', 'exclusiveMinimum', 'exclusiveMaximum', 'minLength', 'maxLength', 'minItems', 'maxItems', 'multipleOf', 'default', 'example'])
      if (s[k] !== undefined) c.push(`${k}: <code>${esc(typeof s[k] === 'object' ? JSON.stringify(s[k]) : s[k])}</code>`);
    if (s.enum) c.push(`enum: ${s.enum.map((e) => `<code>${esc(e)}</code>`).join(', ')}`);
    if (s.readOnly) c.push('readOnly');
    if (s.deprecated) c.push('deprecated');
    for (const [k, v] of Object.entries(s)) if (k.startsWith('x-')) c.push(`${esc(k)}: <code>${esc(typeof v === 'object' ? JSON.stringify(v) : v)}</code>`);
    return c.join('<br>');
  };
  // Property rows, flattening inline nested objects / arrays of inline objects with dotted names.
  const propRows = (s, prefix = '', depth = 0) => {
    const rows = [];
    const req = new Set(s.required || []);
    for (const [name, raw] of Object.entries(s.properties || {})) {
      const p = raw || {};
      const full = prefix + name;
      const pr = p.$ref ? { ...resolve(p), ...p } : p;
      rows.push(
        `<tr><td><code>${esc(full)}</code></td><td>${typeOf(p)}</td><td>${req.has(name) ? 'yes' : ''}</td>` +
          `<td>${pr.description ? mdInline.parseInline(String(p.description || pr.description)) : ''}${constraints(p) ? `<div class="cons">${constraints(p)}</div>` : ''}</td></tr>`,
      );
      if (depth < 4 && !p.$ref) {
        if (p.properties) rows.push(...propRows(p, `${full}.`, depth + 1));
        if (p.type === 'array' && p.items && !p.items.$ref && p.items.properties) rows.push(...propRows(p.items, `${full}[].`, depth + 1));
      }
    }
    return rows;
  };
  const schemaBlock = (s) => {
    if (!s) return '';
    if (s.$ref) return `<p>Schema: ${typeOf(s)}</p>`;
    let h = '';
    for (const k of ['allOf', 'oneOf', 'anyOf'])
      if (s[k]) {
        h += `<p>${k}: ${s[k].map(typeOf).join(', ')}</p>`;
        for (const sub of s[k]) if (!sub.$ref && sub.properties) h += schemaBlock(sub);
      }
    if (s.type === 'array' && s.items) h += `<p>Type: ${typeOf(s)}</p>${s.items.$ref ? '' : schemaBlock(s.items)}`;
    if (s.properties)
      h += `<div class="tw"><table class="props"><thead><tr><th>Property</th><th>Type</th><th>Req.</th><th>Description / constraints</th></tr></thead><tbody>${propRows(s).join('')}</tbody></table></div>`;
    else if (!h && s.type) h += `<p>Type: ${typeOf(s)}${constraints(s) ? `<br>${constraints(s)}` : ''}</p>`;
    if (s.additionalProperties && typeof s.additionalProperties === 'object') h += `<p>additionalProperties: ${typeOf(s.additionalProperties)}</p>`;
    return h;
  };
  const examplesOf = (media, base) => {
    let h = '';
    if (media.example !== undefined) h += exampleBlock(media.example, `${base} example`, part.file);
    for (const [n, ex] of Object.entries(media.examples || {})) {
      const e = resolve(ex);
      h += exampleBlock(e.value ?? e.externalValue ?? e, `${base} example "${n}"${e.summary ? ` - ${e.summary}` : ''}`, part.file);
    }
    return h;
  };
  const xExt = (o) => {
    const x = Object.fromEntries(Object.entries(o || {}).filter(([k]) => k.startsWith('x-')));
    return Object.keys(x).length ? `<div class="ext-title">Vendor extensions</div>${yamlBlock(x)}` : '';
  };
  const paramTable = (params) => {
    if (!params?.length) return '';
    const rows = params.map((raw) => {
      const p = resolve(raw);
      const s = p.schema || {};
      const ref = raw.$ref ? ` <span class="fmt">(<a href="#${refAnchor(raw.$ref)}">${esc(refName(raw.$ref))}</a>)</span>` : '';
      return `<tr><td><code>${esc(p.name)}</code>${ref}</td><td>${esc(p.in)}</td><td>${p.required ? 'yes' : ''}</td><td>${typeOf(s)}</td><td>${p.description ? mdInline.parseInline(String(p.description)) : ''}${constraints(s) ? `<div class="cons">${constraints(s)}</div>` : ''}</td></tr>`;
    });
    return `<div class="tw"><table class="params"><thead><tr><th>Name</th><th>In</th><th>Req.</th><th>Type</th><th>Description</th></tr></thead><tbody>${rows.join('')}</tbody></table></div>`;
  };
  const operation = (method, p, op, pathParams, hLevel = 2) => {
    const h = `h${hLevel}`;
    const anchor = `${pid}-op-${(op.operationId || `${method}-${p}`).replace(/[^A-Za-z0-9_-]/g, '_')}`;
    let s = `<div class="op"><${h} id="${anchor}"><span class="method m-${method}">${method.toUpperCase()}</span> <span class="path">${esc(p)}</span></${h}>`;
    const meta = [
      ['Summary', esc(op.summary)],
      ['Operation ID', op.operationId ? `<code>${esc(op.operationId)}</code>` : ''],
      ['Tags', esc((op.tags || []).join(', '))],
      ['Security', op.security ? esc(op.security.map((r) => Object.keys(r).join(' + ') || '(mTLS / none)').join(' or ')) : ''],
      ['Deprecated', op.deprecated ? 'yes' : ''],
    ].filter(([, v]) => v);
    s += `<table class="meta"><tbody>${meta.map(([k, v]) => `<tr><th>${k}</th><td>${v}</td></tr>`).join('')}</tbody></table>`;
    s += mdBlock(op.description);
    const params = [...(pathParams || []), ...(op.parameters || [])];
    if (params.length) s += `<div class="sub">Parameters</div>${paramTable(params)}`;
    if (op.requestBody) {
      const rb = resolve(op.requestBody);
      s += `<div class="sub">Request body${rb.required ? ' (required)' : ''}</div>${mdBlock(rb.description)}`;
      for (const [ct, media] of Object.entries(rb.content || {}))
        s += `<p class="ct">Content type <code>${esc(ct)}</code></p>${schemaBlock(media.schema)}${examplesOf(media, 'Request')}`;
    }
    if (op.responses) {
      const rows = Object.entries(op.responses).map(([code, raw]) => {
        const r = resolve(raw);
        const ref = raw.$ref ? ` (<a href="#${refAnchor(raw.$ref)}">${esc(refName(raw.$ref))}</a>)` : '';
        const content = Object.entries(r.content || {}).map(([ct, m]) => `<code>${esc(ct)}</code>: ${typeOf(m.schema)}`).join('<br>');
        const hdrs = Object.keys(r.headers || {}).map((k) => `<code>${esc(k)}</code>`).join(', ');
        return `<tr><td><b>${esc(code)}</b></td><td>${r.description ? mdInline.parseInline(String(r.description)) : ''}${ref}</td><td>${content}</td><td>${hdrs}</td></tr>`;
      });
      s += `<div class="sub">Responses</div><div class="tw"><table class="resp"><thead><tr><th>Code</th><th>Description</th><th>Body</th><th>Headers</th></tr></thead><tbody>${rows.join('')}</tbody></table></div>`;
      for (const [code, raw] of Object.entries(op.responses)) {
        if (raw.$ref) continue; // shared responses are listed under components
        const r = resolve(raw);
        for (const [ct, media] of Object.entries(r.content || {})) {
          if (media.schema && !media.schema.$ref && (media.schema.properties || media.schema.allOf)) s += `<p class="ct">Response ${esc(code)} body (<code>${esc(ct)}</code>)</p>${schemaBlock(media.schema)}`;
          s += examplesOf(media, `Response ${code}`);
        }
      }
    }
    for (const [cbName, cb] of Object.entries(op.callbacks || {})) {
      const c = resolve(cb);
      s += `<div class="sub">Callback ${esc(cbName)}</div>`;
      for (const [expr, item] of Object.entries(c))
        for (const [m, o] of Object.entries(item)) if (METHODS.has(m)) s += operation(m, expr, o, item.parameters, Math.min(hLevel + 1, 4));
    }
    s += xExt(op);
    return `${s}</div>`;
  };
  const METHODS = new Set(['get', 'put', 'post', 'delete', 'patch', 'head', 'options', 'trace']);

  let h = `<h1 id="${pid}-top">${esc(spec.info?.title)}</h1>`;
  h += `<table class="meta"><tbody><tr><th>Source file</th><td><code>${esc(part.file)}</code></td></tr><tr><th>OpenAPI</th><td>${esc(spec.openapi)}</td></tr><tr><th>API version</th><td>${esc(spec.info?.version)}</td></tr>${spec.info?.contact ? `<tr><th>Contact</th><td>${esc([spec.info.contact.name, spec.info.contact.email].filter(Boolean).join(', '))}</td></tr>` : ''}</tbody></table>`;
  h += mdBlock(spec.info?.description);
  if (spec.servers?.length)
    h += `<h2 id="${pid}-servers">Servers</h2><div class="tw"><table><thead><tr><th>URL</th><th>Description</th></tr></thead><tbody>${spec.servers.map((s) => `<tr><td><code>${esc(s.url)}</code></td><td>${esc(s.description)}</td></tr>`).join('')}</tbody></table></div>`;
  if (spec.security) h += `<p>Global security: ${esc(spec.security.map((r) => Object.keys(r).join(' + ') || '(mTLS / none)').join(' or '))}</p>`;
  if (comp.securitySchemes) {
    h += `<h2 id="${pid}-security">Security schemes</h2>`;
    for (const [n, sc] of Object.entries(comp.securitySchemes)) h += `<h3 id="${pid}-securitySchemes-${n}">${esc(n)}</h3>${yamlBlock(sc)}`;
  }
  const topExt = xExt(spec);
  if (topExt) h += `<h2 id="${pid}-ext">Top-level vendor extensions</h2>${topExt}`;
  if (spec.tags?.length)
    h += `<h2 id="${pid}-tags">Tags</h2><div class="tw"><table><thead><tr><th>Tag</th><th>Description</th></tr></thead><tbody>${spec.tags.map((t) => `<tr><td>${esc(t.name)}</td><td>${t.description ? mdInline.parseInline(String(t.description)) : ''}</td></tr>`).join('')}</tbody></table></div>`;

  // Endpoint summary
  const ops = [];
  for (const [p, item] of Object.entries(spec.paths || {}))
    for (const [m, op] of Object.entries(item)) if (METHODS.has(m)) ops.push({ p, m, op, item });
  h += `<h2 id="${pid}-summary">Endpoint summary</h2><div class="tw"><table><thead><tr><th>Endpoint ID</th><th>Method</th><th>Path</th><th>Summary</th></tr></thead><tbody>`;
  for (const { p, m, op } of ops) {
    const anchor = `${pid}-op-${(op.operationId || `${m}-${p}`).replace(/[^A-Za-z0-9_-]/g, '_')}`;
    h += `<tr><td>${esc(op['x-endpoint-id'] || '')}</td><td><span class="method m-${m}">${m.toUpperCase()}</span></td><td><a href="#${anchor}"><code>${esc(p)}</code></a></td><td>${esc(op.summary || '')}</td></tr>`;
  }
  h += `</tbody></table></div>`;

  h += `<h1 class="newpage" id="${pid}-ops">Operations</h1>`;
  for (const { p, m, op, item } of ops) h += operation(m, p, op, item.parameters);

  for (const [n, item] of Object.entries(spec.webhooks || {})) {
    h += `<h2 id="${pid}-webhook-${esc(n)}">Webhook ${esc(n)}</h2>`;
    for (const [m, op] of Object.entries(item)) if (METHODS.has(m)) h += operation(m, n, op, item.parameters, 3);
  }

  h += `<h1 class="newpage" id="${pid}-components">Components</h1>`;
  const compSection = (key, title, render) => {
    const entries = Object.entries(comp[key] || {});
    if (!entries.length) return '';
    let s = `<h2 id="${pid}-c-${key}">${title}</h2>`;
    for (const [n, v] of entries) s += `<div class="comp"><h3 id="${pid}-${key}-${n.replace(/[^A-Za-z0-9_-]/g, '_')}">${esc(n)}</h3>${render(v, n)}</div>`;
    return s;
  };
  h += compSection('parameters', 'Parameters', (v) => paramTable([v]));
  h += compSection('headers', 'Headers', (v) => `${mdBlock(v.description)}<p>Type: ${typeOf(v.schema)}${v.schema && constraints(v.schema) ? `<br>${constraints(v.schema)}` : ''}</p>`);
  h += compSection('responses', 'Shared responses', (v) => {
    let s = mdBlock(v.description);
    if (v.headers) s += `<p>Headers: ${Object.keys(v.headers).map((k) => `<code>${esc(k)}</code>`).join(', ')}</p>`;
    for (const [ct, media] of Object.entries(v.content || {})) s += `<p class="ct">Content type <code>${esc(ct)}</code></p>${schemaBlock(media.schema)}${examplesOf(media, 'Response')}`;
    return s;
  });
  h += compSection('requestBodies', 'Request bodies', (v) => {
    let s = mdBlock(v.description);
    for (const [ct, media] of Object.entries(v.content || {})) s += `<p class="ct">Content type <code>${esc(ct)}</code></p>${schemaBlock(media.schema)}${examplesOf(media, 'Request')}`;
    return s;
  });
  h += compSection('examples', 'Examples', (v, n) => `${v.summary ? `<p>${esc(v.summary)}</p>` : ''}${exampleBlock(v.value ?? v, n, part.file)}`);
  h += compSection('schemas', 'Schemas', (s) => {
    let out = mdBlock(s.description);
    const info = [];
    if (s.type) info.push(`type <code>${esc(s.type)}</code>`);
    if (s.required?.length) info.push(`required: ${s.required.map((r) => `<code>${esc(r)}</code>`).join(', ')}`);
    if (info.length) out += `<p class="sinfo">${info.join('; ')}</p>`;
    if (!s.properties && !s.allOf && !s.oneOf && !s.anyOf && s.type !== 'array') {
      const c = constraints(s);
      if (c) out += `<p class="cons">${c}</p>`;
    }
    out += schemaBlock(s);
    if (s.example !== undefined) out += exampleBlock(s.example, 'Schema example', part.file);
    return out;
  });
  return h;
}

// ---------------------------------------------------------------------------------------------
// HTML document assembly
// ---------------------------------------------------------------------------------------------
const CSS = `
@page { size: A4; margin: ${PAGE.top}mm ${PAGE.side}mm ${PAGE.bottom}mm ${PAGE.side}mm; }
@page a3land { size: A3 landscape; margin: ${PAGE.top}mm ${PAGE.side}mm ${PAGE.bottom}mm ${PAGE.side}mm; }
@page landscape { size: A4 landscape; margin: ${PAGE.top}mm ${PAGE.side}mm ${PAGE.bottom}mm ${PAGE.side}mm; }
html { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
body { margin: 0; font-family: "Segoe UI", Calibri, Arial, sans-serif; font-size: 9.5pt; line-height: 1.38; color: #1a1a1a; }
.part { break-before: page; }
.unit-first { break-before: auto; }
.part-label { border-left: 5px solid #1f4e79; background: #eaf1f8; padding: 6px 10px; margin: 0 0 10px; font-size: 11pt; font-weight: 600; color: #1f4e79; }
.part-label .src { display: block; font-size: 8pt; font-weight: 400; color: #555; font-family: Consolas, monospace; }
h1 { font-size: 16pt; color: #1f4e79; margin: 6px 0 8px; }
h2 { font-size: 13pt; color: #1f4e79; margin: 14px 0 6px; border-bottom: 1px solid #c9d6e3; padding-bottom: 2px; }
h3 { font-size: 11pt; margin: 12px 0 4px; color: #23395d; }
h4, h5, h6 { font-size: 10pt; margin: 10px 0 4px; }
h1, h2, h3, h4, h5, h6 { break-after: avoid; break-inside: avoid; }
p, li { orphans: 2; widows: 2; }
a { color: #1f4e79; text-decoration: none; }
code { font-family: Consolas, "Cascadia Mono", monospace; font-size: 0.92em; background: #f3f4f6; padding: 0 2px; border-radius: 2px; overflow-wrap: anywhere; }
pre.code { background: #f6f8fa; border: 1px solid #dde1e6; border-radius: 3px; padding: 6px 8px; font-size: 7.6pt; line-height: 1.3;
  white-space: pre-wrap; overflow-wrap: anywhere; word-break: break-word; }
pre.code code { background: none; padding: 0; font-size: inherit; }
pre.code.small { font-size: 7pt; }
.tw { width: 100%; margin: 6px 0 10px; }
table { border-collapse: collapse; width: 100%; font-size: 8.5pt; line-height: 1.28; }
th, td { border: 1px solid #b9c3cf; padding: 3px 5px; vertical-align: top; text-align: left; overflow-wrap: break-word; }
th { background: #dfe8f1; font-weight: 600; }
thead { display: table-header-group; }
tr { break-inside: avoid; }
tbody tr:nth-child(even) td { background: #f8fafc; }
table.f1 { font-size: 7.8pt; } table.f2 { font-size: 7.2pt; } table.f3 { font-size: 6.6pt; }
table.f4 { font-size: 6.1pt; } table.f5 { font-size: 5.6pt; }
table.f1 th, table.f1 td, table.f2 th, table.f2 td { padding: 2px 4px; }
table.f3 th, table.f3 td, table.f4 th, table.f4 td, table.f5 th, table.f5 td { padding: 2px 3px; }
table.force { table-layout: fixed; } table.force th, table.force td { overflow-wrap: anywhere; }
figure.mermaid { margin: 8px 0 12px; text-align: center; break-inside: avoid; }
figure.mermaid svg { display: inline-block; max-width: 100%; }
figure.mermaid.landscape { page: landscape; break-before: page; break-after: page; margin: 0; }
figure.mermaid.landscape.a3 { page: a3land; }
.land { page: landscape; }
.land > h1:first-child, .land > h2:first-child, .land > h3:first-child { margin-top: 0; }
img { max-width: 100%; }
blockquote { margin: 6px 0; padding: 4px 10px; border-left: 3px solid #b9c3cf; color: #444; background: #fafafa; }
hr { border: 0; border-top: 1px solid #ccc; }
.xref { color: #1a1a1a; }
/* title page and TOC */
.title-page { height: ${Math.floor(PAGE.h - PAGE.top - PAGE.bottom - 2)}mm; display: flex; flex-direction: column; justify-content: center; }
.title-page .kicker { font-size: 12pt; color: #555; letter-spacing: .5px; }
.title-page h1 { font-size: 24pt; line-height: 1.25; margin: 12px 0 18px; }
.title-page .doc { font-size: 15pt; color: #1f4e79; font-weight: 600; margin-bottom: 24px; }
.title-page table { width: auto; font-size: 11pt; }
.title-page th { white-space: nowrap; }
.title-page th, .title-page td { border: 0; padding: 4px 18px 4px 0; background: none !important; }
.toc h1 { margin-bottom: 12px; }
.toc table { font-size: 9pt; }
.toc th, .toc td { padding: 2px 5px; }
.toc td.pg, .toc th.pg { text-align: right; width: 14mm; }
.toc td.day { white-space: nowrap; width: 18mm; }
.toc td.src { width: 60mm; overflow-wrap: anywhere; }
.toc td.src { font-family: Consolas, monospace; font-size: 6.8pt; color: #555; }
/* OpenAPI reference */
.method { display: inline-block; font-family: Consolas, monospace; font-size: 0.85em; color: #fff; background: #555; padding: 0 5px; border-radius: 3px; }
.m-get { background: #2f7d32; } .m-post { background: #1f5fa8; } .m-put { background: #a86b00; } .m-delete { background: #b02a2a; } .m-patch { background: #6a3fa0; }
.path { font-family: Consolas, monospace; overflow-wrap: anywhere; }
.op { border-top: 2px solid #1f4e79; margin-top: 14px; padding-top: 2px; }
.op h2, .op h3, .op h4 { border: 0; font-size: 11.5pt; }
table.meta { width: auto; min-width: 60%; } table.meta th { width: 30mm; }
.sub, .ext-title { font-weight: 600; color: #23395d; margin: 8px 0 2px; }
.cons { color: #444; font-size: 0.93em; margin-top: 2px; }
.fmt { color: #666; font-size: 0.9em; }
.ex-title { font-size: 8pt; font-weight: 600; color: #444; margin-top: 4px; }
.note { font-size: 7.5pt; color: #8a5a00; }
.newpage { break-before: page; }
.comp h3 { font-family: Consolas, monospace; font-size: 10pt; border-top: 1px solid #c9d6e3; padding-top: 4px; }
table.props td:first-child, table.params td:first-child { width: 24%; }
table.props td:nth-child(2) { width: 16%; } table.props td:nth-child(3) { width: 6%; }
`;

// Runs in the page before printing. Tables wider than the portrait content width get a smaller font;
// tables that would need a font below ~7pt on portrait move to a landscape page (together with the
// headings / short intro paragraph directly above them) and are fitted again there. As a last resort a
// table switches to fixed layout with breaks anywhere.
async function fitTables(page) {
  return page.evaluate((landW) => {
    const steps = ['f1', 'f2', 'f3', 'f4', 'f5'];
    const fits = (t) => t.scrollWidth <= t.parentElement.clientWidth + 1;
    const shrink = (t, maxStep) => {
      for (let i = 0; i < maxStep; i++) {
        t.classList.remove(...steps);
        t.classList.add(steps[i]);
        if (fits(t)) return true;
      }
      return false;
    };
    let shrunk = 0, landscape = 0, forced = 0;
    for (const t of [...document.querySelectorAll('table')]) {
      if (t.closest('.title-page') || fits(t)) continue;
      shrunk++;
      if (shrink(t, 2)) continue;
      const box = t.parentElement;
      if (box.classList.contains('tw') && !box.closest('.land, .op, .comp')) {
        t.classList.remove(...steps);
        const group = document.createElement('div');
        group.className = 'land';
        group.style.width = `${landW}px`;
        box.parentElement.insertBefore(group, box);
        // pull preceding headings / one short paragraph along so they are not orphaned on the portrait page
        const lead = [];
        let prev = group.previousElementSibling;
        while (prev && lead.length < 4 && (/^H[1-6]$/.test(prev.tagName) || (prev.tagName === 'P' && prev.textContent.length < 400 && !lead.some((e) => e.tagName === 'P')))) {
          if (prev.classList.contains('part-label')) break;
          lead.unshift(prev);
          prev = prev.previousElementSibling;
        }
        if (lead.length && !/^H[1-6]$/.test(lead[0].tagName)) lead.length = 0; // only move if it starts with a heading
        for (const e of lead) group.appendChild(e);
        group.appendChild(box);
        landscape++;
        if (fits(t) || shrink(t, steps.length)) continue;
      } else if (shrink(t, steps.length)) continue;
      t.classList.add('force');
      forced++;
    }
    // merge adjacent landscape groups so they share pages
    for (const g of [...document.querySelectorAll('.land')]) {
      const prev = g.previousElementSibling;
      if (prev && prev.classList.contains('land')) { while (g.firstChild) prev.appendChild(g.firstChild); g.remove(); }
    }
    return { shrunk, landscape, forced };
  }, Math.floor(LAND_W));
}

function partSection(p, body, first) {
  return `<section class="part${first ? ' unit-first' : ''}" id="part-${p.id}"><div class="part-label">${esc(label(p))}<span class="src">${esc(p.file)}</span></div>${body}</section>`;
}

function titleHtml(deliverable, subtitle) {
  return `<section class="title-page unit-first">
  <div class="kicker">Project ${PROJECT_CODE} &middot; Forward Deployed Engineer simulation &middot; Final submission (Day 15)</div>
  <h1>${esc(PROJECT_TITLE)}</h1>
  <div class="doc">${esc(deliverable)}</div>
  <table><tbody>
    <tr><th>Project code</th><td>${PROJECT_CODE}</td></tr>
    <tr><th>Author</th><td>${esc(AUTHOR)}</td></tr>
    <tr><th>Repository</th><td><code>${esc(REPO)}</code></td></tr>
    <tr><th>Contents</th><td>${esc(subtitle)}</td></tr>
  </tbody></table></section>`;
}

function tocHtml(parts, pages) {
  const rows = parts
    .map((p, i) => `<tr><td class="day">${esc(p.day)}</td><td><a href="#part-${p.id}">${esc(p.title)}</a></td><td class="src">${esc(p.file)}</td><td class="pg">${pages ? pages[i] : '000'}</td></tr>`)
    .join('');
  return `<section class="part toc" id="toc"><h1>Table of Contents</h1><div class="tw"><table><thead><tr><th>Day</th><th>Section</th><th>Source file</th><th class="pg">Page</th></tr></thead><tbody>${rows}</tbody></table></div></section>`;
}

const wrapDoc = (title, body) =>
  `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>${esc(title)}</title><style>${CSS}</style></head><body>${body}</body></html>`;

async function printHtml(browser, html, name, { outline = false } = {}) {
  const file = path.join(BUILD, `${name}.html`);
  fs.writeFileSync(file, html);
  const page = await browser.newPage();
  try {
    await page.setViewport({ width: Math.round(CONTENT_W), height: 1000 });
    await page.emulateMediaType('print');
    await page.goto(pathToFileURL(file).href, { waitUntil: 'load', timeout: 0 });
    const fit = await fitTables(page);
    const pdf = await page.pdf({ preferCSSPageSize: true, printBackground: true, outline, tagged: true, timeout: 0 });
    return { pdf, fit };
  } finally {
    await page.close();
  }
}

async function pageCount(buf) {
  return (await PDFDocument.load(buf, { updateMetadata: false })).getPageCount();
}

function ascii(s) {
  return String(s).replace(/[\u2013\u2014]/g, '-').replace(/[^\x20-\x7E]/g, '');
}

// Stamp running header (part label) and footer (repo, page x of n) on every page except the title page.
async function stamp(buf, ranges, docName) {
  const doc = await PDFDocument.load(buf, { updateMetadata: false });
  const font = await doc.embedFont(StandardFonts.Helvetica);
  const bold = await doc.embedFont(StandardFonts.HelveticaBold);
  const pages = doc.getPages();
  const n = pages.length;
  const pt = 72 / 25.4;
  const grey = rgb(0.35, 0.35, 0.35);
  pages.forEach((pg, i) => {
    if (i === 0) return;
    const { width, height } = pg.getSize();
    const x0 = PAGE.side * pt;
    const x1 = width - PAGE.side * pt;
    const r = ranges.find((r) => i + 1 >= r.from && i + 1 <= r.to);
    const right = ascii(r ? r.label : '');
    const left = ascii(`${PROJECT_CODE} | ${docName}`);
    const yH = height - 11 * pt;
    pg.drawText(left, { x: x0, y: yH, size: 7.5, font: bold, color: grey });
    const rs = 7.5;
    let rw = font.widthOfTextAtSize(right, rs);
    const maxRw = x1 - x0 - bold.widthOfTextAtSize(left, 7.5) - 20;
    let rt = right;
    while (rw > maxRw && rt.length > 4) { rt = rt.slice(0, -2); rw = font.widthOfTextAtSize(`${rt}...`, rs); }
    if (rt !== right) rt = `${rt}...`;
    pg.drawText(rt, { x: x1 - font.widthOfTextAtSize(rt, rs), y: yH, size: rs, font, color: grey });
    pg.drawLine({ start: { x: x0, y: yH - 3 }, end: { x: x1, y: yH - 3 }, thickness: 0.5, color: rgb(0.7, 0.75, 0.8) });
    const yF = 9 * pt;
    const fl = ascii(`${REPO} | ${AUTHOR}`);
    const fr = `Page ${i + 1} of ${n}`;
    pg.drawLine({ start: { x: x0, y: yF + 9 }, end: { x: x1, y: yF + 9 }, thickness: 0.5, color: rgb(0.7, 0.75, 0.8) });
    pg.drawText(fl, { x: x0, y: yF, size: 7.5, font, color: grey });
    pg.drawText(fr, { x: x1 - font.widthOfTextAtSize(fr, 7.5), y: yF, size: 7.5, font, color: grey });
  });
  doc.setTitle(`${PROJECT_CODE} ${docName}`);
  doc.setAuthor(AUTHOR);
  doc.setSubject(PROJECT_TITLE);
  doc.setCreator('tools/build_pdf.mjs');
  return doc.save();
}

// Builds one PDF: pass 1 prints each unit (title, TOC, every part) alone to count its pages
// (each unit starts on a new page, so counts add up exactly); pass 2 prints the whole document
// with real TOC page numbers, then header/footer are stamped.
async function buildPdf(browser, { name, docName, subtitle, parts, bodies, outFile }) {
  const title = titleHtml(docName, subtitle);
  const units = [title, tocHtml(parts, null), ...parts.map((p, i) => partSection(p, bodies[i], true))];
  const counts = await pool(units, 3, async (u, i) => pageCount((await printHtml(browser, wrapDoc(name, u), `${name}_unit${i}`)).pdf));
  const starts = [];
  let cur = counts[0] + counts[1] + 1;
  parts.forEach((p, i) => { starts.push(cur); cur += counts[i + 2]; });
  const expected = cur - 1;
  const body = title + tocHtml(parts, starts) + parts.map((p, i) => partSection(p, bodies[i], false)).join('\n');
  const { pdf, fit } = await printHtml(browser, wrapDoc(`${PROJECT_CODE} ${docName}`, body), name, { outline: true });
  const total = await pageCount(pdf);
  if (total !== expected) console.warn(`WARNING ${name}: expected ${expected} pages from unit counts, got ${total}; TOC page numbers may be off`);
  const ranges = [{ from: 2, to: counts[0] + counts[1], label: 'Table of Contents' }];
  parts.forEach((p, i) => ranges.push({ from: starts[i], to: starts[i] + counts[i + 2] - 1, label: label(p) }));
  fs.writeFileSync(outFile, await stamp(pdf, ranges, docName));
  console.log(`${path.basename(outFile)}: ${total} pages (wide tables ${fit.shrunk}, moved to landscape ${fit.landscape}, forced ${fit.forced})`);
  return { total, starts, counts };
}

// ---------------------------------------------------------------------------------------------
async function main() {
  fs.mkdirSync(BUILD, { recursive: true });
  fs.mkdirSync(OUT, { recursive: true });
  const browser = await puppeteer.launch({ headless: true, args: ['--allow-file-access-from-files'] });
  try {
    const mdParts = [...MAIN_PARTS, ...APPX_PARTS.filter((p) => p.kind === 'md')];
    const sources = new Map(mdParts.map((p) => [p.file, read(p.file)]));
    await renderAllMermaid(browser, [...sources.values()].flatMap(collectMermaid));

    const mainByFile = new Map(MAIN_PARTS.map((p) => [p.file, p]));
    const mainBodies = MAIN_PARTS.map((p) => mdToHtml(sources.get(p.file), p, mainByFile));
    await buildPdf(browser, {
      name: 'main',
      docName: 'Main Report',
      subtitle: 'All deliverables D0-D9, test scenarios and presentation outline, labelled by day and topic',
      parts: MAIN_PARTS,
      bodies: mainBodies,
      outFile: path.join(OUT, `${PROJECT_CODE}_${FILE_NAME}_MainReport.pdf`),
    });

    const appxByFile = new Map(APPX_PARTS.map((p) => [p.file, p]));
    const appxBodies = APPX_PARTS.map((p) => {
      if (p.kind === 'openapi') return renderOpenApi(p);
      if (p.kind === 'md') return mdToHtml(sources.get(p.file), p, appxByFile);
      return `<h1 id="${p.id}-top">${esc(path.posix.basename(p.file))}</h1><pre class="code small"><code class="lang-${p.lang}">${esc(read(p.file))}</code></pre>`;
    });
    await buildPdf(browser, {
      name: 'appendix',
      docName: 'Appendix - API Specifications & Monitoring Configuration',
      subtitle: 'OpenAPI reference for source and destination APIs, Spectral lint report and ruleset, monitoring configuration files',
      parts: APPX_PARTS,
      bodies: appxBodies,
      outFile: path.join(OUT, `${PROJECT_CODE}_${FILE_NAME}_Appendix_APISpecs.pdf`),
    });

    fs.copyFileSync(path.join(ROOT, 'mappings/MAP_All_Domains_v1.xlsx'), path.join(OUT, `${PROJECT_CODE}_${FILE_NAME}_FieldMappings.xlsx`));
    console.log(`${PROJECT_CODE}_${FILE_NAME}_FieldMappings.xlsx: copied`);
  } finally {
    await browser.close();
  }
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
