import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { test } from 'node:test';
import { createHash } from 'node:crypto';

const worker = new URL('../src/jarvis/pdf_webview_worker.mjs', import.meta.url);
assert.ok(existsSync(worker), 'A PDF worker must exist before it can run a fixture');
const { runDocument } = await import(worker);
const dist = process.env.JARVIS_PDF_TEST_DIST;
assert.ok(dist, 'Set JARVIS_PDF_TEST_DIST to the independently verified package dist');
const wasm = readFileSync(resolve(dist, 'pdfium.wasm'));
assert.equal(createHash('sha256').update(wasm).digest('hex'),
  '5e4cd023c3dad4a895b3571ca573d3fc51bac6de48360d95283134385b954eaa');
const { init } = await import(pathToFileURL(resolve(dist, 'index.browser.js')));
const api = await init({ wasmBinary: wasm, locateFile: () => 'embedded-pdfium.wasm' });

function fixture() {
  const labels = ['PAGE_ONE', 'NEEDLE PAGE_TWO', 'NEEDLE PAGE_THREE', ''];
  const kids = labels.map((_, i) => `${4 + 2 * i} 0 R`).join(' ');
  const objects = ['<< /Type /Catalog /Pages 2 0 R >>',
    `<< /Type /Pages /Kids [${kids}] /Count ${labels.length} >>`,
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>'];
  for (const [i, label] of labels.entries()) {
    const stream = label ? `BT /F1 24 Tf 30 120 Td (${label}) Tj ET` : '';
    objects.push(`<< /Type /Page /Parent 2 0 R /MediaBox [0 0 280 160] /Resources << /Font << /F1 3 0 R >> >> /Contents ${5 + 2 * i} 0 R >>`,
      `<< /Length ${stream.length} >>\nstream\n${stream}\nendstream`);
  }
  let pdf = '%PDF-1.4\n';
  const offsets = [];
  for (const [i, object] of objects.entries()) {
    offsets.push(pdf.length);
    pdf += `${i + 1} 0 obj\n${object}\nendobj\n`;
  }
  const xref = pdf.length;
  pdf += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
  for (const start of offsets) pdf += `${String(start).padStart(10, '0')} 00000 n \n`;
  pdf += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return new Uint8Array(Buffer.from(pdf));
}

const pdf = fixture();
const resultBudget = { maxResultBytes: 300_000, maxPixels: 44_800 };

test('four-page fixture preserves physical ranges and empty readable page', () => {
  const result = runDocument(api, pdf, { kind: 'read', first: 2, last: 4 }, resultBudget);
  assert.equal(result.pageCount, 4);
  assert.deepEqual(result.pages, [[2, 'NEEDLE PAGE_TWO'], [3, 'NEEDLE PAGE_THREE'], [4, '']]);
  assert.deepEqual(result.unread, []);
});

test('literal find keeps multiple exact matches and scan coverage', () => {
  const result = runDocument(api, pdf, { kind: 'find', phrase: 'needle' }, resultBudget);
  assert.deepEqual(result.matches, [[2, 'NEEDLE PAGE_TWO'], [3, 'NEEDLE PAGE_THREE']]);
  assert.equal(result.coveredThrough, 4);
  assert.deepEqual(result.noText, [4]);
  assert.deepEqual(runDocument(api, pdf, { kind: 'find', phrase: 'NEE_LE' }, resultBudget).matches, []);
});

test('render returns a bounded RGB source page, not a path or document', () => {
  const preview = runDocument(api, pdf, { kind: 'render', first: 2, last: 2 }, resultBudget);
  const rgb = Buffer.from(preview.rgb, 'base64');
  assert.equal(preview.page, 2);
  assert.equal(rgb.length, 3 * preview.width * preview.height);
  assert.ok(rgb.includes(0));
  assert.ok(rgb.includes(255));
  assert.ok(preview.width * preview.height <= resultBudget.maxPixels);
  assert.deepEqual(Object.keys(preview).sort(), ['height', 'page', 'pageCount', 'rgb', 'width']);
});

test('refuses wrong page, insufficient output and inconsistent render request', () => {
  assert.throws(() => runDocument(api, pdf, { kind: 'read', first: 1, last: 5 }, resultBudget));
  assert.throws(() => runDocument(api, pdf, { kind: 'render', first: 1, last: 2 }, resultBudget));
  assert.throws(() => runDocument(api, pdf, { kind: 'find', phrase: 'NEEDLE' },
    { maxResultBytes: 1, maxPixels: 0 }));
});
