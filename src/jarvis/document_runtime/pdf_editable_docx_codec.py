"""Rebuild bounded PDF text and strictly ruled grids inside the offline guest."""
from bisect import bisect_right
from collections import defaultdict
from io import BytesIO
import json
from math import isfinite
from pathlib import Path
import sys
from unicodedata import bidirectional
from xml.etree.ElementTree import fromstring
from zipfile import ZipFile

from jarvis.document_runtime.codec_protocol import digest
from jarvis.document_conversion import EXPORT_MAX_BYTES
from jarvis.file_documents import read_selected_bytes
from jarvis.file_identity import FileObservationError
from jarvis.documents.structured_documents import StructuredLimits, _office_preflight
from jarvis.windows_file_handles import observe_read_candidate
from jarvis.document_runtime.isolated_workspace import staging_directory
from jarvis.document_runtime.wasm_preview_session import PDF_SEARCH_PAGE_LIMIT, pdf_export_geometry, verified_pdf_geometry
from jarvis.document_runtime.windows_job import run_job

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
WRITER = "docx-writer.umd.cjs"
WRITER_BYTES = 1128766
WRITER_SHA = 'af80b93f11eee01e4bca5b0e26b4762979b10bd4ded30f65d347e32450346035'
WORD_WRITER = "\nconst fs=require('node:fs'),vm=require('node:vm'),crypto=require('node:crypto');\nif (!process.permission || process.permission.has('net')) throw Error('isolation');\n(async()=>{\n const bytes=fs.readFileSync('docx-writer.umd.cjs');\n if(bytes.length!==1128766||crypto.createHash('sha256').update(bytes).digest('hex')!==process.argv[1])\n    throw Error('writer identity');\n const holder={exports:{}};\n vm.compileFunction(bytes.toString('utf8'),['module','exports','require'])(\n    holder,holder.exports,()=>{throw Error('external imports prohibited')});\n const {Document,Paragraph,PageBreak,Table,TableRow,TableCell,Packer}=holder.exports;\n const blocks=JSON.parse(fs.readFileSync('layout.json','utf8'));\n const children=blocks.map(([kind,value])=>{\n   if(kind==='paragraph') return new Paragraph(value);\n   if(kind==='break') return new Paragraph({children:[new PageBreak()]});\n   if(kind!=='table') throw Error('unknown word block');\n   return new Table({rows:value.map(row=>new TableRow({children:row.map(cell=>\n      new TableCell({children:[new Paragraph(cell)]}))}))});\n });\n const doc=await Packer.toBuffer(new Document({sections:[{children}]}));\n if(!doc.length||doc.length>131072) throw Error('word budget');\n fs.writeFileSync('result.docx',doc,{flag:'wx'});\n})().catch(()=>{process.exitCode=1});\n"

def _box_rule(path):
    points = path["points"]
    if (len(points) != 5 or [p[0] for p in points] != [2, 0, 0, 0, 0]
            or points[0][1:3] != points[-1][1:3] or not points[-1][3]):
        raise ValueError("unrepresented graphics")
    xs = sorted({p[1] for p in points})
    ys = sorted({p[2] for p in points})
    if (len(xs) != 2 or len(ys) != 2
            or any(a[1] != b[1] and a[2] != b[2] for a, b in zip(points, points[1:]))):
        raise ValueError("unrepresented graphics")
    if path["rgba"] == [255, 255, 255, 255]:
        return None
    if path["rgba"] != [0, 0, 0, 255]:
        raise ValueError("unrepresented graphics")
    width, height = xs[1] - xs[0], ys[1] - ys[0]
    if 0 < width <= 1.5 < height:
        return ("v", round(sum(xs)/2, 1), round(ys[0], 1), round(ys[1], 1))
    if 0 < height <= 1.5 < width:
        return ("h", round(sum(ys)/2, 1), round(xs[0], 1), round(xs[1], 1))
    raise ValueError("unrepresented graphics")


def _join_rule_segments(segments):
    tracks = defaultdict(list)
    for direction, coordinate, start, end in segments:
        tracks[direction, coordinate].append((start, end))
    for (direction, coordinate), spans in tracks.items():
        merged = []
        for start, end in sorted(spans):
            if merged and start <= merged[-1][1]:
                merged[-1] = merged[-1][0], max(end, merged[-1][1])
            else:
                merged.append((start, end))
        for start, end in merged:
            yield direction, coordinate, start, end


def grid_for_page(page, include_boxes=False, *, selected_table=False):
    chars = _glyphs(page)
    segments=[]
    for path in page["objects"]:
        if selected_table and path["type"] == 2 and path["fill"] and not path["stroke"]:
            if page.get("guard") != {"unknownGlyphs": 0, "laterWhiteOverlaps": 0}:
                raise ValueError("unverified table fill")
            line = _box_rule(path)
            if line is not None:
                segments.append(line)
            continue
        if path["type"]!=2 or path["fill"] or not path["stroke"]:
            raise ValueError("unrepresented graphics")
        prev=first=None
        path_lines=[]
        for mode,x,y,close in path["points"]:
            if mode==2:
                prev=first=(x,y)
                if close: raise ValueError("unsupported closed move")
                continue
            if mode!=0 or prev is None:
                raise ValueError("unsupported path segment")
            for dest in ([(x,y),first] if close else [(x,y)]):
                u,v=prev; a,b=dest
                if abs(b-v)<.01 and abs(a-u)>1:
                    path_lines.append(("h",round(v,1),round(min(a,u),1),round(max(a,u),1)))
                elif abs(a-u)<.01 and abs(b-v)>1:
                    path_lines.append(("v",round(u,1),round(min(b,v),1),round(max(b,v),1)))
                elif prev != dest:
                    raise ValueError("unrepresented graphics")
                prev=dest
        else:
            segments.extend(path_lines)
    segments=sorted(set(segments))
    if len(segments)>1200: raise ValueError("path budget")
    if selected_table:
        segments = list(_join_rule_segments(segments))
    parent=list(range(len(segments)))
    def root(i):
        while parent[i]!=i:
            parent[i]=parent[parent[i]];i=parent[i]
        return i
    for i,(direction,y,x0,x1) in enumerate(segments):
        if direction!="h":continue
        for j,(d,x,y0,y1) in enumerate(segments):
            if d=="v" and x0<=x<=x1 and y0<=y<=y1:
                parent[root(i)]=root(j)
    components={}
    for i,line in enumerate(segments):components.setdefault(root(i),[]).append(line)
    out=[]
    decorations=[]
    for line_set in components.values():
        if selected_table and len(line_set) == 1 and line_set[0][0] == "h":
            decorations.append(line_set[0])
            continue
        horizontal={y:(x0,x1) for direction,y,x0,x1 in line_set if direction=="h"}
        vertical={x:(y0,y1) for direction,x,y0,y1 in line_set if direction=="v"}
        xs,ys=sorted(vertical),sorted(horizontal)
        if not (3<=len(xs)<=33 and 3<=len(ys)<=101 and len(xs)+len(ys)==len(line_set)):
            raise ValueError("ambiguous grid")
        limit = 1.0 if selected_table else 0.0
        def covers(extent, coordinates):
            return 0 <= coordinates[0] - extent[0] <= limit and 0 <= extent[1] - coordinates[-1] <= limit
        if (not all(covers(extent,xs) for extent in horizontal.values())
                or not all(covers(extent,ys) for extent in vertical.values())):
            raise ValueError("broken grid")
        if any(max(left,xs[0]) < min(right,xs[-1]) and max(low,ys[0]) < min(high,ys[-1])
               for (high,left,low,right),_ in out):
            raise ValueError("overlapping grids")
        cells=[[[] for _ in xs[1:]] for _ in ys[1:]]
        for c,left,right,bottom,top,base in chars:
            x,y=(left+right)/2,(bottom+top)/2
            if not (xs[0]<=x<xs[-1] and ys[0]<=y<ys[-1]):
                if not c.isspace() and max(left,xs[0])<min(right,xs[-1]) and max(bottom,ys[0])<min(top,ys[-1]):
                    raise ValueError("glyph crosses the table boundary")
                continue
            col=bisect_right(xs,x)-1
            row=bisect_right(ys,y)-1
            if not c.isspace() and not (xs[col]<=left<=right<=xs[col+1] and ys[row]<=bottom<=top<=ys[row+1]):
                raise ValueError("glyph crosses a table boundary")
            cells[row][col].append((c,left,right,bottom,top,base))
        if selected_table:
            result=tuple(tuple(_ordered_cell(cell, header=(i == 0)) for cell in row)
                         for i,row in enumerate(reversed(cells)))
        else:
            result=tuple(tuple(_cell_text(cell) for cell in row) for row in reversed(cells))
        if not any(any(row) for row in result):
            raise ValueError("empty ruled grid")
        out.append(((ys[-1],xs[0],ys[0],xs[-1]),result))
    for _,y,start,end in decorations:
        if not any(left < start < end < right and low < y < high for (high,left,low,right),_ in out):
            raise ValueError("unrepresented graphics")
    if len(out)>16: raise ValueError("table count budget")
    ordered=sorted(out,key=lambda q:(-q[0][0],q[0][1]))
    return ordered if include_boxes else [result for _,result in ordered]


def _glyphs(page):
    glyphs=page["chars"]
    if page["rot"] or not 1<=len(glyphs)<=6000 or len(page["objects"])>1200:
        raise ValueError("unsupported PDF page")
    for c,left,right,low,high,base in glyphs:
        if (len(c)!=1 or not c.isprintable() or bidirectional(c) in ("R","AL","AN")
                or not all(type(x) in (int,float) and isfinite(x) and abs(x)<=100_000
                           for x in (left,right,low,high,base))
                or left>right or low>high):
            raise ValueError("unsupported PDF glyph")
    return glyphs


def _lines(glyphs):
    groups=[]
    for g in sorted(glyphs,key=lambda g:(-g[5],g[1])):
        compatible=[row for row in groups if abs(row[0]-g[5])<=1.25]
        if len(compatible)>1:
            raise ValueError("ambiguous baselines")
        if compatible:
            compatible[0][1].append(g)
        elif not g[0].isspace():
            groups.append((g[5],[g]))
    for y,row in groups:
        row.sort(key=lambda g:g[1])
        visible=[g for g in row if not g[0].isspace()]
        if any(b[1]-a[2]>max(36,3*max(a[4]-a[3],b[4]-b[3])) or a[2]-b[1]>2
               for a,b in zip(visible,visible[1:])):
            raise ValueError("ambiguous columns or overprinted glyph")
        yield y,"".join(g[0] for g in row).strip()


def _cell_text(glyphs):
    values=list(_lines(glyphs))
    if len(values)>1:
        raise ValueError("multiline cell is ambiguous")
    return values[0][1] if values else ""


def _ordered_cell(glyphs, *, header):
    baselines = [y for y,_ in _lines(glyphs)]
    if len(baselines) > 1 and not header:
        raise ValueError("multiline cell is ambiguous")
    if any(sum(abs(y-g[5]) <= 1.25 for y in baselines) != 1 for g in glyphs if not g[0].isspace()):
        raise ValueError("ambiguous baselines")
    return " ".join("".join(g[0] for g in glyphs if abs(y-g[5]) <= 1.25).strip() for y in baselines)


def _table_grid(page,index):
    grids=grid_for_page(page, selected_table=True)
    if type(index) is not int or not 1<=index<=len(grids):
        raise ValueError("unavailable table")
    return grids[index-1]


def _page_blocks(page):
    grids=grid_for_page(page,True)
    def outside(g):
        x,y=(g[1]+g[2])/2,(g[3]+g[4])/2
        return not any(left<=x<right and low<=y<high for (high,left,low,right),_ in grids)
    paragraphs=list(_lines(g for g in _glyphs(page) if outside(g)))
    if any(low<y<high for y,_ in paragraphs for (high,_,low,_),_ in grids):
        raise ValueError("ambiguous text alongside table")
    ordered=[(y,"paragraph",text) for y,text in paragraphs]
    ordered.extend((box[0],"table",grid) for box,grid in grids)
    if not ordered or len({y for y,_,_ in ordered})!=len(ordered):
        raise ValueError("ambiguous page order")
    return tuple((kind,val) for _,kind,val in sorted(ordered,key=lambda block:-block[0]))


def _write_workbook(grid,page,index):
    sys.path.insert(0,str(Path(__file__).resolve().parent/"docling_site"))
    from openpyxl import Workbook, load_workbook
    if sum(len(c) for row in grid for c in row)>30_000:
        raise ValueError("table text budget")
    out = BytesIO()
    book = Workbook()
    try:
        sheet = book.active
        sheet.title = f"PDF {page}-{index}"
        for row, values in enumerate(grid, 1):
            for col, value in enumerate(values, 1):
                cell = sheet.cell(row, col, value)
                cell.data_type = "s"
        book.save(out)
    finally:
        book.close()
    result = out.getvalue()
    if not 0 < len(result) <= 128 * 1024:
        raise ValueError("output budget")
    restored = load_workbook(BytesIO(result), data_only=False, keep_links=False)
    try:
        sheet = restored.active
        if ((sheet.max_row, sheet.max_column) != (len(grid), len(grid[0]))
                or any((cell.value or "") != original or (original and cell.data_type != "s")
                       for cells, values in zip(sheet.rows, grid)
                       for cell, original in zip(cells, values))):
            raise ValueError("Excel readback differs")
    finally:
        restored.close()
    return result


def _verify_word(data, expected):
    _office_preflight(data,StructuredLimits(4_000_000,256,1,1,1))
    with ZipFile(BytesIO(data)) as z:
        body=fromstring(z.read("word/document.xml")).find(W+"body")
    if body is None:
        raise ValueError("Word body unavailable")
    def text(node):
        return "".join(t.text or "" for t in node.iter(W+"t"))
    blocks=[]
    for node in body:
        if node.tag==W+"p":
            value=text(node)
            page_break=any(br.get(W+"type")=="page" for br in node.iter(W+"br"))
            blocks.append(("break",None) if page_break and not value else ("paragraph",value))
        elif node.tag==W+"tbl":
            blocks.append(("table",tuple(tuple(text(c) for c in row.findall(W+"tc"))
                                         for row in node.findall(W+"tr"))))
        elif node.tag!=W+"sectPr":
            raise ValueError("unknown Word block")
    if tuple(blocks)!=expected:
        raise ValueError("Word readback differs")


def _write_word(node, library_path, blocks, *, profile, approved):
    library=read_selected_bytes(observe_read_candidate(library_path),byte_budget=WRITER_BYTES)
    if len(library)!=WRITER_BYTES or digest(library)!=WRITER_SHA:
        raise FileObservationError("unverified_word_writer")
    with staging_directory(profile,approved) as root:
        lib,layout,out=(root/name for name in (WRITER,"layout.json","result.docx"))
        lib.write_bytes(library)
        layout.write_text(json.dumps(blocks,ensure_ascii=False),encoding="utf-8")
        args=("--permission",*(f"--allow-fs-read={path}" for path in (lib,layout)),
              f"--allow-fs-write={out}","-e",WORD_WRITER,"--",WRITER_SHA)
        if run_job(node,args,cwd=root,memory_bytes=192*1024*1024,timeout_ms=8000,
                   appcontainer_profile=profile,fresh_environment=True)!=0:
            raise FileObservationError("word_writer_failed")
        payload=read_selected_bytes(observe_read_candidate(out),byte_budget=EXPORT_MAX_BYTES)
    _verify_word(payload,blocks)
    return payload


def convert_pdf_export(lab,data,*,table=None):
    selected,index=table if table is not None else (0,0)
    layout=pdf_export_geometry(lab,data,selected)
    pages = _checked_pages(layout, selected)
    if selected:
        return _write_workbook(_table_grid(pages[0],index),selected,index)
    return _write_word(lab/"bin/node.exe", lab/"assets"/WRITER, _word_blocks(pages),
                       profile="Jarvis.Readers.Fixture", approved=lab/"approved")


def convert_verified_pdf_docx(node, assets, guest_assets, data, *, profile, approved):
    layout = verified_pdf_geometry(node, assets, data, 0, profile=profile, approved=approved)
    return _write_word(node, guest_assets / WRITER, _word_blocks(_checked_pages(layout, 0)),
                       profile=profile, approved=approved)


def _checked_pages(layout, selected):
    total,pages=layout["total"],layout["pages"]
    if (type(total) is not int or not max(1,selected)<=total<=(PDF_SEARCH_PAGE_LIMIT if selected else 10)
            or type(pages) is not list
            or [page["page"] for page in pages]!=([selected] if selected else list(range(1,total+1)))):
        raise ValueError("incomplete PDF layout")
    return pages


def _word_blocks(pages):
    blocks=[]
    for page in pages:
        if blocks:
            blocks.append(("break",None))
        blocks.extend(_page_blocks(page))
    text_size=sum(len(v) if k=="paragraph" else sum(len(c) for r in v for c in r)
                  for k,v in blocks if k!="break")
    if text_size>30_000 or len(blocks)>1024 or sum(k=="table" for k,_ in blocks)>24:
        raise ValueError("Word reconstruction budget")
    return tuple(blocks)
