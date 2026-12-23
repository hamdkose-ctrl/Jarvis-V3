// One developer-only child entry point for the offline readers.
// Run in the existing bounded Windows Job with synthetic documents only.
'use strict';

const fs = require('node:fs');
const {createHash} = require('node:crypto');

function boundedRead(name, maxBytes) {
  const fd = fs.openSync(name, 'r');
  try {
    const data = Buffer.alloc(maxBytes + 1);
    let length = 0;
    while (length < data.length) {
      const n = fs.readSync(fd, data, length, data.length - length);
      if (!n) break;
      length += n;
    }
    if (!length || length > maxBytes) throw Error('invalid_document_asset_size');
    return data.subarray(0, length);
  } finally {
    fs.closeSync(fd);
  }
}

function columnLabel(column) {
  let out = '';
  for (let n = column; n > 0; n = Math.floor((n - 1) / 26)) {
    out = String.fromCharCode(65 + (n - 1) % 26) + out;
  }
  return out;
}

function main([kind, ...selector]) {
  const [major, minor] = process.versions.node.split('.').map(Number);
  // Network permissions were added in v26.7. Do not silently fall back.
  if (major < 26 || (major === 26 && minor < 7) ||
      !process.permission || process.permission.has('net')) {
    throw Error('restricted_preview_runtime_required');
  }
  const full = kind === 'pdf-full-ocr';
  const alternatives = kind === 'pdf-alternatives';
  const searching = full || alternatives || kind === 'pdf-search';
  const range = kind === 'pdf-index' && selector.length === 2;
  const indexing = kind === 'pdf-index' && (selector.length === 0 || range);
  const raster = kind === 'pdf-render' || kind === 'pdf-render-full';
  const counting = kind === 'pdf' && selector.length === 1 && selector[0] === 'pages';
  const geometry = kind === 'pdf-geometry' && selector.length === 1;
  const pdf = (kind === 'pdf' || searching || indexing || raster || geometry) ? require('./pdfium_wasm_reader.cjs') : null;
  const document = boundedRead('input.bin', searching || indexing || raster || counting || geometry
    ? ((full || kind === 'pdf-render-full') ? pdf.PDF_FULL_OCR_INPUT_BUDGET : pdf.PDF_SEARCH_INPUT_BUDGET) : 65536);
  if (geometry) {
    const layout=pdf.geometry(boundedRead('pdf.wasm', 8 * 1024 * 1024),document,Number(selector[0]));
    const receipt=JSON.stringify({...layout, source_sha256:createHash('sha256').update(document).digest('hex')});
    if(Buffer.byteLength(receipt,'utf8') > 2*1024*1024) throw Error('pdf_layout_budget');
    fs.writeFileSync('preview.json',receipt,{encoding:'utf8',flag:'wx'});
    return;
  }
  if (raster && selector.length === 2) {
    const page = Number(selector[0]);
    const {width, height, png} = pdf.renderPdfPage(
      boundedRead('pdf.wasm', 8 * 1024 * 1024), document, page, selector[1], kind === 'pdf-render-full');
    const source = createHash('sha256').update(document).digest('hex');
    const rasterHash = createHash('sha256').update(png).digest('hex');
    fs.writeFileSync('raster.png', png, {flag: 'wx'});
    fs.writeFileSync('preview.json', JSON.stringify({schema: 1, source_sha256: source,
      page, width, height, raster_sha256: rasterHash}), {encoding: 'utf8', flag: 'wx'});
    return;
  }
  let rows;
  const limitations = [];
  if (indexing) {
    const result = pdf.indexPdfText(boundedRead('pdf.wasm', 8 * 1024 * 1024), document,
      range ? selector.map(Number) : undefined);
    rows = result.rows;
    if (range) limitations.push('pdf_text_range');
    else limitations.push('pdf_index_complete', 'pages:' + result.pageCount);
  } else if (searching && selector.length === 0) {
    const query = boundedRead('query.txt', alternatives ? 2000 : 640);
    const decoded = new TextDecoder('utf-8', {fatal: true}).decode(query);
    const phrases = alternatives ? JSON.parse(decoded) : decoded;
    if (alternatives && !Array.isArray(phrases)) throw Error('invalid_pdf_search_alternatives');
    const result = pdf.searchPdfText(boundedRead('pdf.wasm', 8 * 1024 * 1024), document, phrases, full);
    rows = result.matches;
    const chosen = alternatives ? phrases[result.matchedPhrase] : query;
    limitations.push('query:' + createHash('sha256').update(chosen).digest('hex'),
      'pages:' + result.pageCount, 'unsearched:' + result.unsearchedPages);
    if (result.moreMatches) limitations.push('more_matches');
    if (result.ocrCandidates.length) limitations.push('ocr_candidates:' + result.ocrCandidates.join(','));
    if (alternatives) {
      limitations.push('queries:' + createHash('sha256').update(query).digest('hex'),
                       'matched:' + result.matchedPhrase);
    }
  } else if (counting) {
    const count = pdf.countPdfPages(boundedRead('pdf.wasm', 8 * 1024 * 1024), document);
    rows = [{location: 'document:pages', text: String(count), kind: 'text'}];
  } else if (kind === 'pdf' && selector.length === 1) {
    const result = pdf.readPdfPage(boundedRead('pdf.wasm', 8 * 1024 * 1024), document, Number(selector[0]));
    rows = [{location: 'page:' + result.page, text: result.text, kind: 'text'}];
    if (result.text.length === 0) limitations.push('pdf_selected_page_no_text');
  } else if (kind === 'xlsx' && selector.length === 5) {
    const {readWorkbookCells} = require('./xlsx_wasm_reader.cjs');
    const [sheet, firstRow, firstColumn, lastRow, lastColumn] = selector;
    const result = readWorkbookCells(boundedRead('xlsx.wasm', 8 * 1024 * 1024), document, sheet, {
      firstRow: Number(firstRow), firstColumn: Number(firstColumn), lastRow: Number(lastRow),
      lastColumn: Number(lastColumn)
    });
    rows = [];
    for (const cell of result.cells) {
      const value = cell.value?.value;
      if (value == null) continue;
      if (!['string', 'number', 'boolean'].includes(typeof value) ||
          (typeof value === 'number' && !Number.isFinite(value))) throw Error('unknown_xlsx_cell_value');
      const formula = typeof cell.formula === 'string';
      if (formula && !limitations.length) limitations.push('cached_formula_value_not_recalculated');
      rows.push({location: result.sheet + '!' + columnLabel(cell.column) + cell.row,
        text: String(value), kind: formula ? 'formula' : typeof value === 'string' ? 'text' : typeof value});
    }
  } else if (kind === 'docx' && selector.length === 0) {
    const {readWordBody} = require('./docx_wasm_reader.cjs');
    rows = readWordBody(boundedRead('docx.wasm', 8 * 1024 * 1024), document);
    limitations.push('docx_body_paragraphs_and_tables_only');
  } else {
    throw Error('unsupported_document_preview');
  }
  const receipt = JSON.stringify({schema: 1, source_sha256: createHash('sha256').update(document).digest('hex'),
    values: rows, limitations});
  if (Buffer.byteLength(receipt, 'utf8') > (indexing ? 2*1024*1024 : 16384)) throw Error('document_receipt_too_large');
  fs.writeFileSync('preview.json', receipt, {encoding: 'utf8', flag: 'wx'});
}

try {
  main(process.argv.slice(2));
} catch {
  // No raw file content or external paths on stderr.
  process.stderr.write('local_document_preview_failed\n');
  process.exitCode = 1;
}
