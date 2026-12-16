"""Read plain cells only. Never extract archives to disk or resolve relationships externally."""
import csv
import io
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile


def xml(archive, name):
    data = archive.read(name).decode("utf-8-sig")
    if "<!" in data or "\0" in data:
        raise ValueError("仅支持无 DTD 的普通规格表")
    return ET.fromstring(data)


def column(n):
    return (column((n - 1) // 26) if n > 26 else "") + chr(65 + (n - 1) % 26)


def excel(data):
    with ZipFile(io.BytesIO(data)) as z:
        entries = z.infolist()
        names = set(z.namelist())
        if len(entries) > 150 or len(names) != len(entries) or sum(i.file_size for i in entries) > 5_000_000:
            raise ValueError("Excel 解压内容过大或目录异常")
        if any(re.search(r"vba|externalLinks|embeddings|macrosheets", p, re.I) for p in names):
            raise ValueError("请移除宏、外链和嵌入对象")
        for path in names:
            if path.endswith(".rels"):
                if any(r.get("TargetMode") == "External" for r in xml(z, path)):
                    raise ValueError("请移除外部引用")
        links = {r.get("Id"): r.get("Target") for r in xml(z, "xl/_rels/workbook.xml.rels")}
        strings = []
        if "xl/sharedStrings.xml" in names:
            strings = [text_of(item) for item in xml(z, "xl/sharedStrings.xml")]
        for sheet in xml(z, "xl/workbook.xml").findall(".//{*}sheet"):
            rid = next(v for k, v in sheet.attrib.items() if k.endswith("}id"))
            path = links[rid]
            path = path.lstrip("/") if path.startswith("/") else "xl/" + path
            if not re.fullmatch(r"xl/worksheets/[^/]+\.xml", path) or sheet.get("state", "visible") != "visible":
                raise ValueError("请导入可见的普通工作表")
            root = xml(z, path)
            if root.find(".//{*}f") is not None or root.find(".//{*}mergeCell") is not None:
                raise ValueError("请取消合并单元格并将公式转换为静态值")
            rows = []
            last = 0
            for row in root.findall(".//{*}sheetData/{*}row"):
                n = int(row.attrib["r"])
                if n <= last or row.get("hidden") in ("1", "true"):
                    raise ValueError("存在错行或隐藏行")
                last = n
                values = []
                for cell in row.findall("{*}c"):
                    addr = cell.attrib["r"]
                    m = re.fullmatch(r"([A-Z]{1,2})" + str(n), addr)
                    if not m:
                        raise ValueError("单元格行号不一致")
                    col = 0
                    for ch in m[1]:
                        col = col * 26 + ord(ch) - 64
                    if not len(values) < col <= 48:
                        raise ValueError("重复、错位或超过 48 列")
                    kind = cell.get("t", "n")
                    value = cell.findtext("{*}v", "")
                    if kind == "s" and value.isdigit():
                        value = strings[int(value)]
                    elif kind == "inlineStr":
                        value = text_of(cell)
                    elif kind not in ("n", "str"):
                        raise ValueError("请仅保留普通文字和数字")
                    values.extend([""] * (col - len(values) - 1) + [value.strip()])
                if any(values):
                    rows.append((n, values))
            if rows:
                width = len(rows[0][1])
                yield sheet.attrib["name"], [(n, v + [""] * (width - len(v))) for n, v in rows]


def text_of(node):
    return "".join(t.text or "" for t in node.iterfind(".//{*}t"))


def tables(name, data):
    if name.lower().endswith(".xlsx"):
        yield from excel(data)
    elif name.lower().endswith(".csv"):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeError:
            text = data.decode("gb18030")
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        yield "CSV", [(reader.line_num, [v.strip() for v in row]) for row in reader if any(row)]
    else:
        raise ValueError("只支持带表头的 CSV/XLSX。图片、扫描件请人工核对录入")
