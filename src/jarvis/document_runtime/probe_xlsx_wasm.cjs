// Developer-only offline XLSX reader with explicit source coordinates.
'use strict';
const crypto = require('node:crypto');

const PACKAGE_SHA = 'e0ba69748ce97ff694ef6053ecdc26b8e9bae20a944176a15526dc6f5c3558dc';
const WASM_LENGTH = 4097742;
const WORKBOOK_LIMIT = 65536;
const MAX_PAGES = 512;

function reader(compiled) {
  const memory = new WebAssembly.Memory({initial: 64, maximum: MAX_PAGES});
  const dv = () => new DataView(memory.buffer);
  const imports = {
    env: { memory },
    // No WASI runtime, real clock, filesystem, environment, randomness or network supplied.
    wasi_snapshot_preview1: {
      clock_time_get(_clock, _precision, out) { dv().setBigUint64(out, 0n, true); return 0; },
      random_get(ptr, count) { new Uint8Array(memory.buffer, ptr, count).fill(0); return 0; },
      environ_sizes_get(count, size) { dv().setUint32(count, 0, true); dv().setUint32(size, 0, true); return 0; },
      environ_get() { return 0; },
      fd_write() { return 76; },
      proc_exit() { throw Error('isolated reader terminated'); }
    }
  };
  const e = new WebAssembly.Instance(compiled, imports).exports;
  function invoke(fn, bytes) {
    const ptr = e.xlsx_alloc(bytes.length) >>> 0;
    if (!ptr) throw Error('no input buffer');
    new Uint8Array(memory.buffer, ptr, bytes.length).set(bytes);
    const length = fn(ptr, bytes.length) >>> 0;
    if (length < 1 || length > 65536) throw Error('invalid output length');
    const out = new Uint8Array(memory.buffer, e.xlsx_response() >>> 0, length);
    return JSON.parse(new TextDecoder('utf-8', {fatal:true}).decode(out));
  }
  return {
    open: bytes => invoke(e.xlsx_open, bytes),
    call: request => invoke(e.xlsx_call, Buffer.from(JSON.stringify(request), 'utf8')),
    linearBytes: () => memory.buffer.byteLength,
  };
}

function readWorkbookCells(wasm, workbook, sheetName, area) {
  if (!Buffer.isBuffer(wasm) || wasm.length !== WASM_LENGTH ||
      crypto.createHash('sha256').update(wasm).digest('hex') !== PACKAGE_SHA) {
    throw Error('unverified_xlsx_module');
  }
  const {firstRow, firstColumn, lastRow, lastColumn} = area ?? {};
  if (!Buffer.isBuffer(workbook) || workbook.length < 1 || workbook.length > WORKBOOK_LIMIT ||
      typeof sheetName !== 'string' || sheetName.length < 1 || sheetName.length > 31 ||
      ![firstRow, firstColumn, lastRow, lastColumn].every(Number.isSafeInteger) ||
      firstRow < 1 || firstColumn < 1 || lastRow < firstRow || lastColumn < firstColumn ||
      lastRow > 1048576 || lastColumn > 16384 ||
      (lastRow - firstRow + 1) * (lastColumn - firstColumn + 1) > 32) {
    throw Error('invalid_xlsx_preview_input');
  }
  const compiled = new WebAssembly.Module(wasm);
  const signatures = WebAssembly.Module.imports(compiled)
    .map(v => v.module + ':' + v.name + ':' + v.kind).sort();
  const expected = [
    'env:memory:memory',
    ...['clock_time_get', 'random_get', 'fd_write', 'environ_get', 'environ_sizes_get', 'proc_exit']
      .map(name => 'wasi_snapshot_preview1:' + name + ':function')
  ].sort();
  if (JSON.stringify(signatures) !== JSON.stringify(expected)) throw Error('unexpected_xlsx_capability');

  const instance = reader(compiled);
  if (instance.open(workbook).ok !== null) throw Error('xlsx_preview_unreadable');
  const sheets = instance.call({method: 'describe'}).ok?.sheets;
  if (!Array.isArray(sheets)) throw Error('xlsx_preview_unreadable');
  const matches = sheets.filter(sheet => sheet?.name === sheetName && Number.isSafeInteger(sheet.index));
  if (matches.length !== 1) throw Error('xlsx_preview_sheet_unavailable');
  const response = instance.call({method: 'cells', params: {
    sheet: matches[0].index, area: {firstRow, firstColumn, lastRow, lastColumn}
  }});
  const cells = response.ok;
  if (!Array.isArray(cells) || cells.length > 32) throw Error('invalid_xlsx_preview_receipt');
  const seen = new Set();
  for (const cell of cells) {
    if (!cell || !Number.isSafeInteger(cell.row) || !Number.isSafeInteger(cell.column) ||
        cell.row < firstRow || cell.row > lastRow || cell.column < firstColumn || cell.column > lastColumn) {
      throw Error('invalid_xlsx_preview_receipt');
    }
    const coordinate = cell.row + ':' + cell.column;
    if (seen.has(coordinate)) throw Error('invalid_xlsx_preview_receipt');
    seen.add(coordinate);
  }
  return {sheet: sheetName, cells, linearBytes: instance.linearBytes(), maxLinearBytes: 65536 * MAX_PAGES};
}

module.exports = {readWorkbookCells};

if (require.main === module) {
  const fs = require('node:fs');
  const data = Buffer.alloc(WASM_LENGTH + WORKBOOK_LIMIT + 1);
  let size = 0;
  while (size < data.length) {
    const n = fs.readSync(0, data, size, data.length - size);
    if (!n) break;
    size += n;
  }
  if (size <= WASM_LENGTH || size === data.length) throw Error('invalid_xlsx_fixture_size');
  const wasm = data.subarray(0, WASM_LENGTH);
  const input = data.subarray(WASM_LENGTH, size);
  const area = {firstRow: 7, firstColumn: 4, lastRow: 7, lastColumn: 5};
  const result = readWorkbookCells(wasm, input, 'T\u00fcketim', area);
  const [d, e] = result.cells;
  if (!d || !e || result.cells.length !== 2 || d.row !== 7 || d.column !== 4 || d.value?.value !== 35 ||
      e.row !== 7 || e.column !== 5 || e.value?.value !== 123 || e.formula !== '=D7+1') {
    throw Error('wrong_cell_provenance_or_cached_value');
  }
  let malformedRejected = false;
  try {
    readWorkbookCells(wasm, Buffer.from('not a workbook'), 'T\u00fcketim', area);
  } catch (error) {
    if (error.message !== 'xlsx_preview_unreadable') throw error;
    malformedRejected = true;
  }
  if (!malformedRejected) throw Error('invalid_xlsx_accepted');
  console.log(JSON.stringify({source: 'T\u00fcketim!D7', value: 35, cachedFormulaValueUnchanged: true,
    malformedRejected, linearBytes: result.linearBytes, maxLinearBytes: result.maxLinearBytes}));
}
