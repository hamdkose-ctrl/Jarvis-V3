// Dedicated PDFium worker. No file, URL or host object is part of the request.
const utf8 = new TextEncoder();
const utf16 = new TextDecoder('utf-16le');
const literal = text => text.normalize('NFC').toLocaleLowerCase('tr-TR');
const encodedLength = data => utf8.encode(JSON.stringify(data)).length;

function authorizeShape(bytes, command, budget) {
  if (!(bytes instanceof Uint8Array) || bytes.length < 5
    || !command || !budget || !Number.isSafeInteger(budget.maxResultBytes)
    || budget.maxResultBytes < 100 || !Number.isSafeInteger(budget.maxPixels)
    || budget.maxPixels < 0
    || (command.sourceBytes !== undefined && command.sourceBytes !== bytes.length)) {
    throw new Error('invalid PDF worker request');
  }
  if (command.kind === 'find') {
    if (typeof command.phrase !== 'string' || !command.phrase.trim()) throw new Error('empty PDF query');
  } else if (!['read', 'render'].includes(command.kind)
    || !Number.isSafeInteger(command.first) || !Number.isSafeInteger(command.last)
    || command.first < 1 || command.last < command.first
    || (command.kind === 'render' && command.first !== command.last)) {
    throw new Error('invalid physical PDF page range');
  }
}

function pageText(api, doc, number, maxBytes) {
  const page = api.FPDF_LoadPage(doc, number - 1);
  if (!page) return null;
  try {
    const textPage = api.FPDFText_LoadPage(page);
    if (!textPage) return null;
    try {
      const count = api.FPDFText_CountChars(textPage);
      if (count === 0) return '';
      if (count < 0 || 2 * (count + 1) > maxBytes) return null;
      const m = api.pdfium;
      const ptr = m._malloc(2 * (count + 1));
      if (!ptr) return null;
      try {
        const used = api.FPDFText_GetText(textPage, 0, count, ptr);
        if (used < 1 || used > count + 1) return null;
        return utf16.decode(m.HEAPU8.subarray(ptr, ptr + 2 * (used - 1)));
      } finally {
        m._free(ptr);
      }
    } finally {
      api.FPDFText_ClosePage(textPage);
    }
  } finally {
    api.FPDF_ClosePage(page);
  }
}

function processText(api, doc, pageCount, command, maxBytes) {
  const find = command.kind === 'find';
  const first = find ? 1 : command.first;
  const last = find ? pageCount : command.last;
  const answer = find ? { pageCount, coveredThrough: 0, matches: [], unread: [], noText: [] }
                      : { pageCount, pages: [], unread: [] };
  // Reserve only structural fields and the maximum number of coverage digits.
  let remaining = maxBytes - encodedLength(answer) - (find ? String(pageCount).length : 0);
  const needle = find ? literal(command.phrase) : '';
  for (let number = first; number <= last; number++) {
    const extracted = pageText(api, doc, number, maxBytes);
    let key = extracted === null ? 'unread' : find ? (extracted === '' ? 'noText' : 'matches') : 'pages';
    let value = key === 'unread' || key === 'noText' ? number : [number, extracted];
    if (find && key === 'matches' && !literal(extracted).includes(needle)) {
      answer.coveredThrough = number;
      continue;
    }
    let cost = 1 + encodedLength(value);
    if (cost > remaining && !find && key === 'pages') {
      key = 'unread';
      value = number;
      cost = 1 + encodedLength(value);
    }
    if (cost > remaining) {
      if (!find) throw new Error('Selected PDF range cannot fit the response budget');
      break;
    }
    remaining -= cost;
    answer[key].push(value);
    if (find) answer.coveredThrough = number;
  }
  return answer;
}

function bitmapSize(api, page, pixelLimit) {
  const originalWidth = api.FPDF_GetPageWidthF(page);
  const originalHeight = api.FPDF_GetPageHeightF(page);
  if (!Number.isFinite(originalWidth) || !Number.isFinite(originalHeight)
    || originalWidth <= 0 || originalHeight <= 0 || pixelLimit < 1) {
    throw new Error('unavailable PDF preview dimensions');
  }
  const ratio = Math.min(1, Math.sqrt(pixelLimit / (originalWidth * originalHeight)),
    pixelLimit / originalWidth, pixelLimit / originalHeight);
  const width = Math.max(1, Math.floor(ratio * originalWidth));
  const height = Math.max(1, Math.floor(ratio * originalHeight));
  if (width * height > pixelLimit) throw new Error('oversized PDF preview dimensions');
  return [width, height];
}

function renderPage(api, doc, pageCount, number, budget) {
  const page = api.FPDF_LoadPage(doc, number - 1);
  if (!page) throw new Error('PDF source page unavailable');
  try {
    // Each RGB pixel uses 4 encoded bytes. Allow for control fields separately.
    const limit = Math.min(budget.maxPixels, Math.floor((budget.maxResultBytes - 128) / 4));
    const [width, height] = bitmapSize(api, page, limit);
    const bitmap = api.FPDFBitmap_Create(width, height, 0);
    if (!bitmap) throw new Error('PDFium bitmap unavailable');
    try {
      api.FPDFBitmap_FillRect(bitmap, 0, 0, width, height, 0xffffffff);
      api.FPDF_RenderPageBitmap(bitmap, page, 0, 0, width, height, 0, 0);
      const stride = api.FPDFBitmap_GetStride(bitmap);
      const source = api.FPDFBitmap_GetBuffer(bitmap);
      const data = api.pdfium.HEAPU8;
      if (api.FPDFBitmap_GetFormat(bitmap) !== 3 || !source || stride < 4 * width
        || source + height * stride > data.length) throw new Error('invalid PDFium bitmap');
      let rgb = '';
      for (let y = 0; y < height; y++) {
        let row = '';
        for (let x = 0, p = source + y * stride; x < width; x++, p += 4) {
          row += String.fromCharCode(data[p + 2], data[p + 1], data[p]);
        }
        rgb += row;
      }
      return { pageCount, page: number, width, height, rgb: btoa(rgb) };
    } finally {
      api.FPDFBitmap_Destroy(bitmap);
    }
  } finally {
    api.FPDF_ClosePage(page);
  }
}

export function runDocument(api, bytes, command, budget) {
  authorizeShape(bytes, command, budget);
  const m = api.pdfium;
  api.FPDF_InitLibrary();
  let ptr = 0, doc = 0;
  try {
    ptr = m._malloc(bytes.length);
    if (!ptr) throw new Error('PDFium input buffer unavailable');
    m.HEAPU8.set(bytes, ptr);
    doc = api.FPDF_LoadMemDocument(ptr, bytes.length, 0);
    if (!doc) throw new Error('PDF could not be opened');
    const count = api.FPDF_GetPageCount(doc);
    if (!Number.isSafeInteger(count) || count < 1
      || (command.kind !== 'find' && command.last > count)) throw new Error('PDF physical page out of range');
    const result = command.kind === 'render'
      ? renderPage(api, doc, count, command.first, budget)
      : processText(api, doc, count, command, budget.maxResultBytes);
    if (encodedLength(result) > budget.maxResultBytes) throw new Error('PDF result outside budget');
    return result;
  } finally {
    if (doc) api.FPDF_CloseDocument(doc);
    if (ptr) m._free(ptr);
    api.FPDF_DestroyLibrary();
  }
}

if (typeof WorkerGlobalScope !== 'undefined' && globalThis instanceof WorkerGlobalScope) {
  addEventListener('message', async ({ data }) => {
    let moduleUrl;
    try {
      const { glue, wasm, bytes, command, budget } = data;
      moduleUrl = URL.createObjectURL(new Blob([glue], {type: 'text/javascript'}));
      const { init } = await import(moduleUrl);
      const api = await init({ wasmBinary: wasm, locateFile: () => 'embedded-pdfium.wasm' });
      postMessage(runDocument(api, bytes, command, budget));
    } catch {
      postMessage({error: 'pdf_worker_failed'});
    } finally {
      if (moduleUrl) URL.revokeObjectURL(moduleUrl);
    }
  }, {once: true});
}
