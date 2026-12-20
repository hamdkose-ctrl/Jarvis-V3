"""Developer-only, bounded PDF reconstruction. Run inside the offline document guest."""

from collections import Counter
from io import BytesIO


def _characters(text):
    return Counter(char for char in text if not char.isspace())


def _inside(edge, box, slack=2):
    return (box[0] - slack <= edge["x0"] <= edge["x1"] <= box[2] + slack
            and box[1] - slack <= edge["top"] <= edge["bottom"] <= box[3] + slack)


def _table_edge(edge, cell):
    if edge.get("orientation") == "h":
        return (any(abs(edge["top"] - y) <= 2 for y in (cell[1], cell[3]))
                and min(edge["x1"], cell[2]) > max(edge["x0"], cell[0]))
    if edge.get("orientation") == "v":
        return (any(abs(edge["x0"] - x) <= 2 for x in (cell[0], cell[2]))
                and min(edge["bottom"], cell[3]) > max(edge["top"], cell[1]))
    return False


def _page_blocks(page):
    if page.images or page.rotation or not page.chars or len(page.chars) > 6000:
        raise ValueError("image-only, mixed-image or unsupported page")
    if any(not char.get("upright") for char in page.chars):
        raise ValueError("unsupported text orientation")
    if len(page.edges) > 1200:
        raise ValueError("page geometry limit")
    tables = sorted(page.find_tables({"vertical_strategy": "lines", "horizontal_strategy": "lines"}),
                    key=lambda item: (item.bbox[1], item.bbox[0]))
    if len(tables) > 12:
        raise ValueError("table limit")
    boxes = [table.bbox for table in tables]
    for i, (x0, y0, x1, y1) in enumerate(boxes):
        if any(max(x0, a) < min(x1, c) and max(y0, b) < min(y1, d) for a,b,c,d in boxes[:i]):
            raise ValueError("overlapping tables")
    if page.curves or any(not any(_inside(edge, table.bbox)
                                  and any(_table_edge(edge, cell) for cell in table.cells)
                                  for table in tables)
                          for edge in page.edges):
        raise ValueError("unrepresented graphics")

    def outside(element):
        if element.get("object_type") != "char":
            return True
        x = (element["x0"] + element["x1"]) / 2
        y = (element["top"] + element["bottom"]) / 2
        return not any(a <= x <= c and b <= y <= d for a,b,c,d in boxes)

    entries = []
    for line in page.filter(outside).extract_text_lines(return_chars=True):
        ordered = sorted(line["chars"], key=lambda char: char["x0"])
        for left,right in zip(ordered, ordered[1:]):
            if right["x0"] - left["x1"] > max(36, 3 * max(left["size"], right["size"])):
                raise ValueError("ambiguous columns")
        if line["text"].strip():
            entries.append((line["top"], line["x0"], "paragraph", line["text"]))
    for table in tables:
        rows = table.extract()
        if not rows or len(rows) > 100 or not 1 <= len(rows[0]) <= 32 or any(
                len(row) != len(rows[0]) or any(cell is None for cell in row) for row in rows):
            raise ValueError("uncertain table grid")
        entries.append((table.bbox[1], table.bbox[0], "table", tuple(tuple(row) for row in rows)))
    if not entries:
        raise ValueError("no editable text")
    expected = _characters("".join(char["text"] for char in page.chars))
    found = Counter()
    for _,_,kind,value in entries:
        found.update(_characters(value if kind == "paragraph" else "".join(cell for row in value for cell in row)))
    if found != expected:
        raise ValueError("source text could not be fully represented")
    return tuple((kind,value) for _,_,kind,value in sorted(entries,key=lambda item: item[:2]))


def convert_pdf_editable_docx(data):
    """Rebuild text and clear grids or refuse; never claim visual equivalence."""
    if type(data) is not bytes or not 8 <= len(data) <= 2*1024**2 or not data.startswith(b"%PDF-"):
        raise ValueError("invalid PDF")
    import pdfplumber
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = Document()
    blocks = []
    characters = tables = 0
    with pdfplumber.open(BytesIO(data)) as source:
        if not 1 <= len(source.pages) <= 10:
            raise ValueError("page limit")
        for number,page in enumerate(source.pages):
            if number:
                document.add_page_break()
                blocks.append(("break", None))
            for kind,value in _page_blocks(page):
                blocks.append((kind,value))
                if kind == "paragraph":
                    characters += len(value)
                    document.add_paragraph(value)
                else:
                    tables += 1
                    characters += sum(len(cell) for row in value for cell in row)
                    t = document.add_table(rows=len(value), cols=len(value[0]))
                    t.style = "Table Grid"
                    for r,record in zip(t.rows,value):
                        for cell,text in zip(r.cells,record):
                            cell.text = text
                if characters > 30_000 or tables > 24:
                    raise ValueError("document budget")
    output = BytesIO()
    document.save(output)
    data = output.getvalue()
    if not 0 < len(data) <= 128*1024:
        raise ValueError("output budget")
    reopened = Document(BytesIO(data))
    observed = []
    for block in reopened.iter_inner_content():
        if isinstance(block, Paragraph):
            observed.append(("break",None) if block._p.xpath(".//w:br[@w:type='page']")
                            else ("paragraph",block.text))
        elif isinstance(block, Table):
            observed.append(("table",tuple(tuple(cell.text for cell in row.cells) for row in block.rows)))
        else:
            raise ValueError("unverified Word block")
    if observed != blocks or reopened.inline_shapes:
        raise ValueError("Word readback differs")
    return data
