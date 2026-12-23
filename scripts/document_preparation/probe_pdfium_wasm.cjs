// Developer-only offline PDF reader. The caller supplies both byte buffers.
'use strict';
const {createHash} = require('node:crypto');
const WASM_LENGTH = 5298237;
const WASM_SHA256 = 'beeaf5bbff216d555fecec7cd486072838c4632a2272d31b52ef1fd05008fe7c';

const PDF_SEARCH_INPUT_BUDGET = 2 * 1024 * 1024;
const PDF_FULL_OCR_INPUT_BUDGET = 16 * 1024 * 1024;

function withPdf(moduleBytes, input, byteBudget, use, full = false) {
    if (!Buffer.isBuffer(moduleBytes) || moduleBytes.length !== WASM_LENGTH ||
        createHash('sha256').update(moduleBytes).digest('hex') !== WASM_SHA256) {
        throw Error('unverified_pdfium_module');
    }
    if (!Buffer.isBuffer(input) || input.length < 1 || input.length > byteBudget) {
        throw Error('invalid_pdf_preview_input');
    }

    const module = new WebAssembly.Module(moduleBytes);
    const imports = Object.create(null);
    let e;
    const blocked = new Set();
    for (const i of WebAssembly.Module.imports(module)) {
        if (i.kind !== 'function') throw Error('unexpected_module_import');
        (imports[i.module] ??= Object.create(null))[i.name] = (...args) => {
            if (i.module === 'wasi_snapshot_preview1' && i.name === 'environ_sizes_get') {
                const v = new DataView(e.memory.buffer);
                v.setUint32(args[0], 0, true);
                v.setUint32(args[1], 0, true);
                return 0;
            }
            if (i.module === 'wasi_snapshot_preview1' && i.name === 'environ_get') return 0;
            if (i.module === 'env' && (i.name === 'emscripten_resize_heap' ||
                                      i.name === 'emscripten_date_now')) return 0;
            if (i.module === 'env' && i.name.startsWith('invoke_')) {
                return e.__indirect_function_table.get(args[0])(...args.slice(1));
            }
            blocked.add(i.module + '.' + i.name);
            if (i.module === 'env' && i.name.startsWith('__syscall_')) return -13;
            if (i.module === 'wasi_snapshot_preview1' && i.name.startsWith('fd_')) return 76;
            throw Error('unavailable_pdfium_host_capability');
        };
    }
    e = new WebAssembly.Instance(module, imports).exports;
    // The pinned module begins below 18 MiB and its resize import stays denied.
    // Give explicit full OCR a fixed 48 MiB arena, still inside the same Windows Job.
    if (full === true) {
        const extraPages = 768 - e.memory.buffer.byteLength / 65536;
        if (extraPages > 0) e.memory.grow(extraPages);
    }
    (e._initialize || e.__wasm_call_ctors)?.();
    const malloc = e.malloc || e._malloc;
    const free = e.free || e._free;
    e.FPDF_InitLibrary();
    let ptr, doc;
    try {
        ptr = malloc(input.length);
        if (!ptr) throw Error('pdf_preview_allocation_failed');
        new Uint8Array(e.memory.buffer, ptr, input.length).set(input);
        doc = e.FPDF_LoadMemDocument(ptr, input.length, 0);
        if (!doc) throw Error('pdf_preview_unreadable');
        const pageCount = e.FPDF_GetPageCount(doc);
        if (!Number.isSafeInteger(pageCount) || pageCount < 1) throw Error('pdf_preview_unreadable');
        return use(e, doc, pageCount, blocked);
    } finally {
        if (doc) e.FPDF_CloseDocument(doc);
        if (ptr) free(ptr);
        e.FPDF_DestroyLibrary();
    }
}

function readPage(e, doc, page, maxChars) {
    const handle = e.FPDF_LoadPage(doc, page - 1);
    if (!handle) throw Error('pdf_preview_page_unavailable');
    let textHandle;
    try {
        textHandle = e.FPDFText_LoadPage(handle);
        if (!textHandle) throw Error('pdf_preview_text_unavailable');
        const count = e.FPDFText_CountChars(textHandle);
        if (count < 0 || count > maxChars) return null;
        return Array.from({length: count}, (_, index) => {
            const code = e.FPDFText_GetUnicode(textHandle, index);
            // PDF text can use Unicode information separators as layout breaks.
            if (code >= 0x1c && code <= 0x1f) return ' ';
            // PDFium substitutes U+0002 for a hyphen at a line break.
            return code === 2 && e.FPDFText_IsHyphen(textHandle, index) === 1
                ? '-' : String.fromCodePoint(code);
        }).join('');
    } finally {
        if (textHandle) e.FPDFText_ClosePage(textHandle);
        e.FPDF_ClosePage(handle);
    }
}

function readPdfPage(moduleBytes, input, page) {
    if (!Number.isSafeInteger(page) || page < 1 || page > 100) throw Error('invalid_pdf_preview_input');
    return withPdf(moduleBytes, input, 65536, (e, doc, pageCount, blocked) => {
        if (page > pageCount) throw Error('pdf_preview_page_unavailable');
        const extracted = readPage(e, doc, page, 8192);
        if (extracted === null) throw Error('pdf_preview_text_unavailable');
        const text = extracted.replace(/\r\n/g, '\n').trim();
        if (Buffer.byteLength(text, 'utf8') > 16384) throw Error('pdf_preview_text_too_large');
        return {page, pageCount, text, hostCallsRefused: [...blocked], memoryBytes: e.memory.buffer.byteLength};
    });
}

// PDFium renders the page. Serialize its BGRx buffer as a bounded RGB PNG.
function rgbPng(bytes, width, height, stride) {
    const {crc32, deflateSync} = require('node:zlib');
    const row = width * 3 + 1;
    const raw = Buffer.alloc(row * height);
    for (let y = 0; y < height; y++) {
        for (let x = 0, p = y * stride, q = y * row + 1; x < width; x++, p += 4, q += 3) {
            raw[q] = bytes[p + 2];
            raw[q + 1] = bytes[p + 1];
            raw[q + 2] = bytes[p];
        }
    }
    function chunk(name, payload) {
        const out = Buffer.alloc(12 + payload.length);
        out.writeUInt32BE(payload.length);
        out.write(name, 4, 'ascii');
        payload.copy(out, 8);
        out.writeUInt32BE(crc32(out.subarray(4, 8 + payload.length)), 8 + payload.length);
        return out;
    }
    const header = Buffer.alloc(13);
    header.writeUInt32BE(width);
    header.writeUInt32BE(height, 4);
    header[8] = 8;
    header[9] = 2;
    const png = Buffer.concat([Buffer.from('89504e470d0a1a0a', 'hex'),
        chunk('IHDR', header), chunk('IDAT', deflateSync(raw, {maxOutputLength: 1000000})),
        chunk('IEND', Buffer.alloc(0))]);
    if (png.length > 1000000) throw Error('pdf_raster_output_limit');
    return png;
}

function renderPdfPage(moduleBytes, input, page, mode, full = false) {
    const forOcr = mode === 'ocr';
    if ((!forOcr && (mode !== 'page' || full)) || !Number.isSafeInteger(page) ||
        page < 1 || page > (forOcr ? 200 : 100)) throw Error('invalid_pdf_raster_request');
    return withPdf(moduleBytes, input, full ? PDF_FULL_OCR_INPUT_BUDGET : PDF_SEARCH_INPUT_BUDGET,
        (e, doc, count) => {
            if (page > count) throw Error('pdf_preview_page_unavailable');
            const handle = e.FPDF_LoadPage(doc, page - 1);
            if (!handle) throw Error('pdf_preview_page_unavailable');
            let bitmap;
            try {
                const w = e.FPDF_GetPageWidthF(handle), h = e.FPDF_GetPageHeightF(handle);
                if (!(Number.isFinite(w) && w > 0 && Number.isFinite(h) && h > 0))
                    throw Error('invalid_pdf_raster_dimensions');
                let dpi = forOcr ? 144 : 140, width, height;
                for (; dpi >= (forOcr ? 96 : 140); dpi--) {
                    width = Math.ceil(w * (dpi / 72));
                    height = Math.ceil(h * (dpi / 72));
                    if (width * height <= 2000000) break;
                }
                if (dpi < (forOcr ? 96 : 140)) throw Error('pdf_raster_pixel_limit');
                bitmap = e.FPDFBitmap_Create(width, height, 0);
                if (!bitmap) throw Error('pdf_raster_allocation_failed');
                e.FPDFBitmap_FillRect(bitmap, 0, 0, width, height, 0xffffffff);
                e.FPDF_RenderPageBitmap(bitmap, handle, 0, 0, width, height, 0, 0);
                const ptr = e.FPDFBitmap_GetBuffer(bitmap), stride = e.FPDFBitmap_GetStride(bitmap);
                const length = stride * height;
                if (e.FPDFBitmap_GetFormat(bitmap) !== 3 || ptr <= 0 || stride !== width * 4 ||
                    ptr + length > e.memory.buffer.byteLength) throw Error('invalid_pdf_bitmap');
                const pixels = new Uint8Array(e.memory.buffer, ptr, length);
                return {width, height, png: rgbPng(pixels, width, height, stride)};
            } finally {
                if (bitmap) e.FPDFBitmap_Destroy(bitmap);
                e.FPDF_ClosePage(handle);
            }
        }, true);
}

function searchKey(text) {
    return text.normalize('NFC').toLowerCase().replace(/i\u0307/g, 'i').replace(/\u0131/g, 'i');
}

function* matchingLines(lines, needle) {
    // Prefer a single extracted line before looking for an adjacent line wrap.
    for (const line of lines) {
        const key = searchKey(line);
        for (let at = key.indexOf(needle); at >= 0; at = key.indexOf(needle, at + 1)) {
            yield {line, at};
        }
    }
    if (!needle.includes(' ')) return;
    for (let i = 1; i < lines.length; i++) {
        const left = lines[i - 1];
        const right = lines[i];
        if (!left || !right) continue;
        const leftKey = searchKey(left);
        const boundary = leftKey.length;
        const at = (leftKey + ' ' + searchKey(right)).indexOf(needle, Math.max(0, boundary - needle.length + 2));
        if (at >= 0 && at < boundary) yield {line: left + ' ' + right, at};
    }
}

function searchPdfText(moduleBytes, input, query, full = false) {
    const terms = Array.isArray(query) ? query : [query];
    if (!terms.length || terms.length > 3 || (Array.isArray(query) && (terms.length < 2 || full)) ||
        terms.some(q => typeof q !== 'string' || q.trim() !== q || Array.from(q).length > 160 ||
                       !q || /[\p{C}\p{Zl}\p{Zp}]/u.test(q))) throw Error('invalid_pdf_search_query');
    const needles = terms.map(searchKey);
    if (new Set(needles).size !== needles.length) throw Error('duplicate_pdf_search_query');
    return withPdf(moduleBytes, input, full === true ? PDF_FULL_OCR_INPUT_BUDGET : PDF_SEARCH_INPUT_BUDGET, (e, doc, pageCount) => {
        if (pageCount > 200) throw Error('pdf_search_page_budget_exceeded');
        const results = needles.map(needle => ({needle, matches: [], unsearchedPages: 0, moreMatches: false}));
        const ocrCandidates = [];
        for (let page = 1; page <= pageCount; page++) {
            const text = readPage(e, doc, page, 16384);
            if (!text || !text.trim()) {
                if (text !== null && terms.length === 1) ocrCandidates.push(page);
                for (const result of results) result.unsearchedPages++;
                continue;
            }
            const lines = text.split(/\r\n|[\r\n\u2028\u2029]/u).map(line => line.trim());
            for (const result of results) {
                let hitWithoutExcerpt = false;
                let matched = false;
                for (const {line, at} of matchingLines(lines, result.needle)) {
                    if (matched) {
                        result.moreMatches = true;
                        break;
                    }
                    let start = Math.max(0, at - 32);
                    let end = Math.min(line.length, start + 240);
                    if (/[\uDC00-\uDFFF]/u.test(line.charAt(start))) start--;
                    if (/[\uD800-\uDBFF]/u.test(line.charAt(end - 1))) end++;
                    const excerpt = line.slice(start, end).trim();
                    if (!searchKey(excerpt).includes(result.needle) || /[\p{C}]/u.test(excerpt)) {
                        hitWithoutExcerpt = true;
                        continue;
                    }
                    if (result.matches.length === 12) result.moreMatches = true;
                    else result.matches.push({location: 'page:' + page, kind: 'text', text: excerpt});
                    matched = true;
                    if (hitWithoutExcerpt) result.moreMatches = true;
                }
                if (hitWithoutExcerpt && !matched) result.unsearchedPages++;
            }
        }
        const matchedPhrase = Math.max(0, results.findIndex(result => result.matches.length));
        const {matches, unsearchedPages, moreMatches} = results[matchedPhrase];
        return {matches, pageCount, unsearchedPages, moreMatches, ocrCandidates, matchedPhrase};
    }, full);
}

function indexPdfText(moduleBytes, input, range) {
    return withPdf(moduleBytes, input, PDF_SEARCH_INPUT_BUDGET, (e, doc, count) => {
        if (count > 200) throw Error('pdf_index_page_budget');
        const [first, last] = range ?? [1, count];
        if (range && (!Number.isInteger(first) || !Number.isInteger(last)
            || first < 1 || last < first || last > count || last - first >= 8))
            throw Error('invalid_pdf_text_range');
        const rows = [];
        let bytes = 0;
        for (let page = first; page <= last; page++) {
            const text = readPage(e, doc, page, 16384);
            if (text === null || !text.trim()) {
                if (!range) throw Error('pdf_index_incomplete');
                rows.push({location:'page:' + page, kind:'error', text:''});
                continue;
            }
            // Keep physical lines for evidence; the optional index can flatten them.
            const kept = text.split(/\r\n|[\r\n\u2028\u2029]/u).map(line => line.trim()).join('\n');
            if (/[\p{C}]/u.test(kept.replace(/[\t\n]/g, ''))) throw Error('pdf_index_incomplete');
            bytes += Buffer.byteLength(kept, 'utf8');
            if (bytes > 512*1024) throw Error('pdf_index_text_budget');
            rows.push({location:'page:' + page, kind:'text', text:kept});
        }
        return {rows, pageCount:count};
    });
}

function countPdfPages(moduleBytes, input) {
    return withPdf(moduleBytes, input, PDF_SEARCH_INPUT_BUDGET, (_e, _doc, count) => count);
}

module.exports = {readPdfPage, renderPdfPage, searchPdfText, indexPdfText, countPdfPages, PDF_SEARCH_INPUT_BUDGET, PDF_FULL_OCR_INPUT_BUDGET};

function pdf(first = 'BT /F1 12 Tf 20 100 Td (Page one marker) Tj ET'){
 const objs=['<< /Type /Catalog /Pages 2 0 R >>','<< /Type /Pages /Count 2 /Kids [3 0 R 4 0 R] >>','<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] /Resources << /Font << /F1 5 0 R >> >> /Contents 6 0 R >>','<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] /Resources << /Font << /F1 5 0 R >> >> /Contents 7 0 R >>','<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>'];
 for(const c of [first,'BT /F1 12 Tf 20 100 Td (Page two marker) Tj ET']){objs.push('<< /Length '+c.length+' >>\nstream\n'+c+'\nendstream')}
 let pdf='%PDF-1.4\n',offsets=[];
 objs.forEach((x,i)=>{offsets.push(pdf.length);pdf+=(i+1)+' 0 obj\n'+x+'\nendobj\n'});
 const start=pdf.length;pdf+='xref\n0 '+(objs.length+1)+'\n0000000000 65535 f \n'+offsets.map(i=>String(i).padStart(10,'0')+' 00000 n \n').join('')+'trailer\n<< /Size '+(objs.length+1)+' /Root 1 0 R >>\nstartxref\n'+start+'\n%%EOF\n';
 return Buffer.from(pdf,'ascii');
}

if (require.main === module) {
    const fs = require('node:fs');
    const buf = Buffer.alloc(WASM_LENGTH + 1);
    let length = 0;
    while (length < buf.length) {
        const n = fs.readSync(0, buf, length, buf.length - length);
        if (!n) break;
        length += n;
    }
    const bytes = buf.subarray(0, length);
    const {text, ...info} = readPdfPage(bytes, pdf(), 2);
    if (text !== 'Page two marker' || info.pageCount !== 2) throw Error('page_source_mismatch');
    const wrapped = pdf('BT /F1 12 Tf 14 TL 20 150 Td (A reference to water-) Tj T* ' +
                        '(proof and fire-rated material.) Tj ET');
    const expected = 'A reference to water-proof and fire-rated material.';
    if (readPdfPage(bytes, wrapped, 1).text !== expected ||
        indexPdfText(bytes, wrapped).rows[0].text !== expected ||
        searchPdfText(bytes, wrapped, 'water-proof').matches[0]?.text !== expected)
        throw Error('wrapped_hyphen_source_mismatch');
    const glyphs = 'one\x1ctwo\x1dthree\x1efour\x1ffive\x01';
    const fakeTextApi = {
        FPDF_LoadPage: () => 1, FPDFText_LoadPage: () => 1,
        FPDFText_CountChars: () => glyphs.length,
        FPDFText_GetUnicode: (_, index) => glyphs.charCodeAt(index),
        FPDFText_ClosePage() {}, FPDF_ClosePage() {}
    };
    if (readPage(fakeTextApi, 1, 1, 80) !== 'one two three four five\x01')
        throw Error('pdf_information_separator_mismatch');
    let malformedRejected = false;
    try {
        readPdfPage(bytes, Buffer.from('not a PDF'), 1);
    } catch (error) {
        if (error.message !== 'pdf_preview_unreadable') throw error;
        malformedRejected = true;
    }
    if (!malformedRejected) throw Error('invalid_pdf_accepted');
    console.log(JSON.stringify({...info, matchingText: true, malformedRejected}));
}

module.exports.geometry = (wasm,input,selected) => withPdf(wasm,input,PDF_SEARCH_INPUT_BUDGET,(e,doc,total) => {
  if (!Number.isSafeInteger(selected) || selected < 0 || selected > total ||
      total < 1 || total > (selected ? 200 : 10) || e.FPDF_GetSecurityHandlerRevision(doc) !== -1)
    throw Error("unsupported_pdf_export_pages");
  const malloc=e.malloc||e._malloc, free=e.free||e._free;
  const ptr=malloc(64); if(!ptr) throw Error("scratch");
  try {
    const pages=[];
    for(let page=selected ? selected-1 : 0;page<(selected||total);page++) {
      const h=e.FPDF_LoadPage(doc,page);
      if(!h) throw Error("page load");
      try {
        const objectOrder=new Map(), textLayers=[];
        const count=e.FPDFPage_CountObjects(h);
        if(count<0||count>1200) throw Error("object budget");
        if(selected)
          for(let z=0;z<count;z++) objectOrder.set(e.FPDFPage_GetObject(h,z),z);
        const text=e.FPDFText_LoadPage(h);
        if(!text) throw Error("no text handle");
        const chars=[];
        try {
          const n=e.FPDFText_CountChars(text);
          if(n<0||n>6000) throw Error("character budget");
          for(let k=0;k<n;k++) {
            const c=String.fromCodePoint(e.FPDFText_GetUnicode(text,k));
            if(c==="\r"||c==="\n") continue;
            if(!e.FPDFText_GetCharBox(text,k,ptr,ptr+8,ptr+16,ptr+24)) throw Error("char bounds");
            if (!e.FPDFText_GetCharOrigin(text,k,ptr+32,ptr+40) ||
                Math.abs(e.FPDFText_GetCharAngle(text,k)) > 0.01)
              throw Error("unsupported glyph orientation");
            const v=new DataView(e.memory.buffer);
            const glyph=[c,...[0,8,16,24,40].map(x=>+v.getFloat64(ptr+x,true).toFixed(3))];
            chars.push(glyph);
            if(selected && c.trim()) {
              const owner=typeof e.FPDFText_GetTextObject==="function" ? e.FPDFText_GetTextObject(text,k) : 0;
              textLayers.push({box:glyph.slice(1,5),z:objectOrder.get(owner)??null});
            }
          }
        } finally {e.FPDFText_ClosePage(text);}
        const objects=[];
        for(let k=0;k<count;k++) {
          const o=e.FPDFPage_GetObject(h,k), type=e.FPDFPageObj_GetType(o);
          if(type===1) continue;
          if(type!==2) { objects.push({type}); continue; }
          if(!e.FPDFPageObj_GetMatrix(o,ptr)) throw Error("path matrix");
          const v=new DataView(e.memory.buffer);
          const matrix=[0,4,8,12,16,20].map(i=>v.getFloat32(ptr+i,true));
          const m=e.FPDFPath_CountSegments(o); if(m<1||m>64) throw Error("segment budget");
          const points=[];
          for(let j=0;j<m;j++) {
            const seg=e.FPDFPath_GetPathSegment(o,j);
            if(!seg||!e.FPDFPathSegment_GetPoint(seg,ptr,ptr+4)) throw Error("segment bounds");
            const x=v.getFloat32(ptr,true), y=v.getFloat32(ptr+4,true), [a,b,c,d,t,u]=matrix;
            points.push([e.FPDFPathSegment_GetType(seg),+(a*x+c*y+t).toFixed(3),+(b*x+d*y+u).toFixed(3),
                         !!e.FPDFPathSegment_GetClose(seg)]);
          }
          if(!e.FPDFPath_GetDrawMode(o,ptr,ptr+4)) throw Error("draw mode");
          const fill=v.getInt32(ptr,true), stroke=!!v.getInt32(ptr+4,true);
          let rgba=null;
          if(selected && fill && typeof e.FPDFPageObj_GetFillColor==="function" &&
             e.FPDFPageObj_GetFillColor(o,ptr,ptr+4,ptr+8,ptr+12))
            rgba=[0,4,8,12].map(offset=>v.getUint32(ptr+offset,true));
          objects.push({type,fill,stroke,points,rgba,z:k});
        }
        const guard={unknownGlyphs:0, laterWhiteOverlaps:0};
        for(const text of textLayers) {
          if(text.z===null) guard.unknownGlyphs++;
          const [x0,x1,y0,y1]=text.box;
          for(const obj of objects) {
            if(!obj.rgba||!obj.rgba.every(n=>n===255)||obj.z<=text.z) continue;
            const xs=obj.points.map(p=>p[1]),ys=obj.points.map(p=>p[2]);
            if(Math.max(x0,Math.min(...xs))<Math.min(x1,Math.max(...xs)) &&
               Math.max(y0,Math.min(...ys))<Math.min(y1,Math.max(...ys)))
              guard.laterWhiteOverlaps++;
          }
        }
        pages.push({page:page+1,rot:e.FPDFPage_GetRotation(h),chars,objects,guard});
      } finally {e.FPDF_ClosePage(h);}
    }
    return {total,pages};
  } finally {free(ptr);}
});
