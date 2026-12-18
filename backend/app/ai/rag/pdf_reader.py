"""Pure-Python PDF text extractor for PDF 1.4-1.7 files (including ObjStm).

Designed for clinical guideline booklets (such as the WHO IMCI Chart Booklet)
when external C libraries are unavailable. Preserves exact 1-indexed PDF page
numbers and extracts layout-ordered text using font encodings and ToUnicode
CMaps.
"""
from __future__ import annotations

import re
import zlib
from pathlib import Path
from typing import Any

_MAC_ROMAN_HIGH = {
    0x80: "Ä", 0x81: "Å", 0x82: "Ç", 0x83: "É", 0x84: "Ñ", 0x85: "Ö", 0x86: "Ü", 0x87: "á",
    0x88: "à", 0x89: "â", 0x8A: "ä", 0x8B: "ã", 0x8C: "å", 0x8D: "ç", 0x8E: "é", 0x8F: "è",
    0x90: "ê", 0x91: "ë", 0x92: "í", 0x93: "ì", 0x94: "î", 0x95: "ï", 0x96: "ñ", 0x97: "ó",
    0x98: "ò", 0x99: "ô", 0x9A: "ö", 0x9B: "õ", 0x9C: "ú", 0x9D: "ù", 0x9E: "û", 0x9F: "ü",
    0xA0: "†", 0xA1: "°", 0xA5: "•", 0xA7: "ß", 0xA8: "®", 0xA9: "©", 0xB1: "±", 0xB2: "≤",
    0xB3: "≥", 0xB5: "μ", 0xD0: "–", 0xD1: "—", 0xD2: '"', 0xD3: '"', 0xD4: "'", 0xD5: "'",
    0xCA: " ", 0xDE: "fi", 0xDF: "fl", 0xE1: "·",
}


def _decompress(body: bytes) -> tuple[bytes | None, bytes | None]:
    match = re.search(rb"<<(.*?)>>\s*stream\r?\n(.*?)\r?\nendstream", body, re.DOTALL)
    if not match:
        return None, None
    header, raw = match.group(1), match.group(2)
    if b"/FlateDecode" not in header and b"/Fl" not in header:
        return header, raw
    for wbits in (15, -15):
        try:
            return header, zlib.decompress(raw, wbits)
        except zlib.error:
            continue
    return header, None


def _load_objects(data: bytes) -> dict[int, bytes]:
    objs: dict[int, bytes] = {}
    for match in re.finditer(rb"(\d+)\s+\d+\s+obj\b(.*?)endobj", data, re.DOTALL):
        objs[int(match.group(1))] = match.group(2)
    for _, body in list(objs.items()):
        if b"/ObjStm" not in body:
            continue
        header, dec = _decompress(body)
        if not dec or not header:
            continue
        first_m = re.search(rb"/First\s+(\d+)", header)
        count_m = re.search(rb"/N\s+(\d+)", header)
        if not first_m or not count_m:
            continue
        first, count = int(first_m.group(1)), int(count_m.group(1))
        tokens = dec[:first].split()
        payload = dec[first:]
        pairs = [(int(tokens[2 * i]), int(tokens[2 * i + 1])) for i in range(count)]
        for idx, (obj_num, offset) in enumerate(pairs):
            end = pairs[idx + 1][1] if idx + 1 < len(pairs) else len(payload)
            objs.setdefault(obj_num, payload[offset:end])
    return objs


def _parse_cmap(cmap_bytes: bytes) -> tuple[dict[int, str], int]:
    mapping: dict[int, str] = {}
    width = 2 if b"<0000>" in cmap_bytes or b"<FFFF>" in cmap_bytes.upper() else 1

    def decode_hex(hex_bytes: bytes) -> str:
        raw = bytes.fromhex(hex_bytes.decode("ascii"))
        return raw.decode("utf-16-be", errors="ignore") if len(raw) >= 2 else raw.decode("latin1")

    for block in re.findall(rb"beginbfchar(.*?)endbfchar", cmap_bytes, re.DOTALL):
        for src, dst in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
            if len(src) == 4:
                width = 2
            mapping[int(src, 16)] = decode_hex(dst)

    for block in re.findall(rb"beginbfrange(.*?)endbfrange", cmap_bytes, re.DOTALL):
        for line in block.strip().splitlines():
            arr_m = re.search(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*\[(.*)\]", line)
            if arr_m:
                start = int(arr_m.group(1), 16)
                for offset, dst in enumerate(re.findall(rb"<([0-9A-Fa-f]+)>", arr_m.group(3))):
                    mapping[start + offset] = decode_hex(dst)
                continue
            rng_m = re.search(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", line)
            if rng_m:
                start, end = int(rng_m.group(1), 16), int(rng_m.group(2), 16)
                if len(rng_m.group(1)) == 4:
                    width = 2
                base = decode_hex(rng_m.group(3))
                if len(base) == 1:
                    code = ord(base)
                    for offset in range(end - start + 1):
                        mapping[start + offset] = chr(code + offset)
    return mapping, width


class _FontDecoder:
    def __init__(self, font_dict: bytes, objs: dict[int, bytes]) -> None:
        self.cmap: dict[int, str] = {}
        self.width = 2 if b"/Identity-H" in font_dict else 1
        self.gid_ascii = False
        tu = re.search(rb"/ToUnicode\s+(\d+)\s+\d+\s+R", font_dict)
        if tu and int(tu.group(1)) in objs:
            _, dec = _decompress(objs[int(tu.group(1))])
            if dec:
                self.cmap, cmap_w = _parse_cmap(dec)
                if b"/Identity-H" not in font_dict:
                    self.width = cmap_w
        if self.width == 2 and not any(3 <= k <= 93 for k in self.cmap):
            # TrueType Identity-H without ASCII ToUnicode uses Apple/MS standard GIDs (ASCII = CID + 29).
            self.gid_ascii = True

    def decode(self, raw: bytes) -> str:
        out: list[str] = []
        if self.width == 2:
            for idx in range(0, len(raw) - 1, 2):
                code = (raw[idx] << 8) | raw[idx + 1]
                if code in self.cmap:
                    out.append(self.cmap[code])
                elif self.gid_ascii and 3 <= code <= 97:
                    out.append(chr(code + 29))
                elif 32 <= code <= 126:
                    out.append(chr(code))
        else:
            for b in raw:
                if b in self.cmap:
                    out.append(self.cmap[b])
                elif b in _MAC_ROMAN_HIGH:
                    out.append(_MAC_ROMAN_HIGH[b])
                elif 32 <= b <= 126:
                    out.append(chr(b))
        return "".join(out)


def _unescape_pdf_literal(raw: bytes) -> bytes:
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch != 0x5C:  # backslash
            out.append(ch)
            i += 1
            continue
        i += 1
        if i >= n:
            break
        esc = raw[i]
        if esc in b"nrtbf":
            out.append({ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12}[esc])
            i += 1
        elif esc in (ord("\r"), ord("\n")):
            if esc == ord("\r") and i + 1 < n and raw[i + 1] == ord("\n"):
                i += 2
            else:
                i += 1
        elif 48 <= esc <= 55:  # octal
            oct_digits = bytes([esc])
            i += 1
            for _ in range(2):
                if i < n and 48 <= raw[i] <= 55:
                    oct_digits += bytes([raw[i]])
                    i += 1
                else:
                    break
            out.append(int(oct_digits, 8) & 0xFF)
        else:
            out.append(esc)
            i += 1
    return bytes(out)


def _iter_pdf_strings(expr: bytes) -> list[tuple[str, bytes | float]]:
    """Parse literals ``(...)``, hex ``<...>``, and kerning numbers inside TJ/Tj."""
    items: list[tuple[str, bytes | float]] = []
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        if ch == ord("("):
            depth = 1
            i += 1
            buf = bytearray()
            while i < n and depth > 0:
                c = expr[i]
                if c == 0x5C and i + 1 < n:
                    buf.extend(expr[i : i + 2])
                    i += 2
                    continue
                if c == ord("("):
                    depth += 1
                elif c == ord(")"):
                    depth -= 1
                    if depth == 0:
                        i += 1
                        break
                buf.append(c)
                i += 1
            items.append(("str", _unescape_pdf_literal(bytes(buf))))
        elif ch == ord("<") and (i + 1 >= n or expr[i + 1] != ord("<")):
            end = expr.find(b">", i + 1)
            if end == -1:
                break
            hex_str = re.sub(rb"\s+", b"", expr[i + 1 : end])
            if len(hex_str) % 2 == 1:
                hex_str += b"0"
            try:
                items.append(("str", bytes.fromhex(hex_str.decode("ascii"))))
            except ValueError:
                pass
            i = end + 1
        else:
            m = re.match(rb"[-+]?(?:\d+\.?\d*|\.\d+)", expr[i:])
            if m:
                items.append(("num", float(m.group(0))))
                i += len(m.group(0))
            else:
                i += 1
    return items


def _page_fonts(page_dict: bytes, objs: dict[int, bytes]) -> dict[bytes, _FontDecoder]:
    res = page_dict
    rm = re.search(rb"/Resources\s+(\d+)\s+\d+\s+R", page_dict)
    if rm and int(rm.group(1)) in objs:
        res = objs[int(rm.group(1))]
    fonts: dict[bytes, _FontDecoder] = {}
    fm = re.search(rb"/Font\s*<<(.*?)>>", res, re.DOTALL)
    font_block = fm.group(1) if fm else b""
    if not fm:
        fm_ref = re.search(rb"/Font\s+(\d+)\s+\d+\s+R", res)
        if fm_ref and int(fm_ref.group(1)) in objs:
            font_block = objs[int(fm_ref.group(1))]
    for name, ref in re.findall(rb"/([A-Za-z0-9_+-]+)\s+(\d+)\s+\d+\s+R", font_block):
        if int(ref) in objs:
            fonts[name] = _FontDecoder(objs[int(ref)], objs)
    return fonts


def _page_stream(page_dict: bytes, objs: dict[int, bytes]) -> bytes:
    arr = re.search(rb"/Contents\s*\[(.*?)\]", page_dict, re.DOTALL)
    refs = (
        [int(r) for r in re.findall(rb"(\d+)\s+\d+\s+R", arr.group(1))]
        if arr
        else [int(r) for r in re.findall(rb"/Contents\s+(\d+)\s+\d+\s+R", page_dict)]
    )
    chunks: list[bytes] = []
    for r in refs:
        if r in objs:
            _, dec = _decompress(objs[r])
            if dec:
                chunks.append(dec)
    return b"\n".join(chunks)


def _extract_page_text(stream: bytes, fonts: dict[bytes, _FontDecoder]) -> str:
    # Collect positioned spans (y, x, text) across BT..ET blocks
    spans: list[tuple[float, float, str]] = []
    default_decoder = _FontDecoder(b"", {})
    for block_m in re.finditer(rb"\bBT\b(.*?)\bET\b", stream, re.DOTALL):
        block = block_m.group(1)
        cur_font = default_decoder
        x, y = 0.0, 0.0
        leading = 12.0
        font_size = 10.0
        # Tokenize operators inside BT..ET sequentially
        pos = 0
        n = len(block)
        tokens: list[bytes] = []
        while pos < n:
            ws = re.match(rb"\s+", block[pos:])
            if ws:
                pos += len(ws.group(0))
                if pos >= n:
                    break
            ch = block[pos]
            if ch == ord("("):
                depth = 1
                start = pos
                pos += 1
                while pos < n and depth > 0:
                    if block[pos] == 0x5C:
                        pos += 2
                        continue
                    if block[pos] == ord("("):
                        depth += 1
                    elif block[pos] == ord(")"):
                        depth -= 1
                    pos += 1
                tokens.append(block[start:pos])
            elif ch == ord("["):
                depth = 1
                start = pos
                pos += 1
                while pos < n and depth > 0:
                    if block[pos] == ord("("):
                        p_depth = 1
                        pos += 1
                        while pos < n and p_depth > 0:
                            if block[pos] == 0x5C:
                                pos += 2
                                continue
                            if block[pos] == ord("("):
                                p_depth += 1
                            elif block[pos] == ord(")"):
                                p_depth -= 1
                            pos += 1
                        continue
                    if block[pos] == ord("["):
                        depth += 1
                    elif block[pos] == ord("]"):
                        depth -= 1
                    pos += 1
                tokens.append(block[start:pos])
            elif ch == ord("<") and (pos + 1 >= n or block[pos + 1] != ord("<")):
                end = block.find(b">", pos + 1)
                if end == -1:
                    break
                tokens.append(block[pos : end + 1])
                pos = end + 1
            else:
                m = re.match(rb"[^\s\[\]()<>]+", block[pos:])
                if not m:
                    pos += 1
                    continue
                tokens.append(m.group(0))
                pos += len(m.group(0))

            op = tokens[-1]
            if op == b"Tf" and len(tokens) >= 3:
                fname = tokens[-3].lstrip(b"/")
                cur_font = fonts.get(fname, default_decoder)
                try:
                    font_size = abs(float(tokens[-2])) or 10.0
                except ValueError:
                    pass
                tokens.clear()
            elif op == b"Tm" and len(tokens) >= 7:
                try:
                    x = float(tokens[-3])
                    y = float(tokens[-2])
                    scale_y = abs(float(tokens[-4]))
                    if scale_y > 1:
                        font_size = scale_y
                except ValueError:
                    pass
                tokens.clear()
            elif op in (b"Td", b"TD") and len(tokens) >= 3:
                try:
                    dx, dy = float(tokens[-3]), float(tokens[-2])
                    x += dx * (font_size if abs(dx) < 5 else 1.0)
                    y += dy * (font_size if abs(dy) < 5 else 1.0)
                    if op == b"TD":
                        leading = -dy
                except ValueError:
                    pass
                tokens.clear()
            elif op == b"TL" and len(tokens) >= 2:
                try:
                    leading = float(tokens[-2])
                except ValueError:
                    pass
                tokens.clear()
            elif op == b"T*":
                y -= leading
                tokens.clear()
            elif op in (b"Tj", b"TJ", b"'", b'"') and len(tokens) >= 2:
                if op in (b"'", b'"'):
                    y -= leading
                arg = tokens[-2]
                pieces: list[str] = []
                for kind, val in _iter_pdf_strings(arg):
                    if kind == "str":
                        pieces.append(cur_font.decode(val))  # type: ignore[arg-type]
                    elif kind == "num" and val < -180:  # type: ignore[operator]
                        pieces.append(" ")
                txt = "".join(pieces)
                if txt.strip():
                    spans.append((round(y, 1), round(x, 1), txt))
                tokens.clear()
            elif re.fullmatch(rb"[A-Za-z*'\"]+", op):
                tokens.clear()

    if not spans:
        return ""
    # Sort top-to-bottom (descending y), then left-to-right (ascending x)
    spans.sort(key=lambda s: (-s[0], s[1]))
    lines: list[str] = []
    cur_y: float | None = None
    cur_parts: list[tuple[float, str]] = []
    for y, x, txt in spans:
        if cur_y is None or abs(y - cur_y) <= 3.5:
            cur_parts.append((x, txt))
            if cur_y is None:
                cur_y = y
        else:
            cur_parts.sort(key=lambda p: p[0])
            lines.append(_join_row(cur_parts))
            cur_y = y
            cur_parts = [(x, txt)]
    if cur_parts:
        cur_parts.sort(key=lambda p: p[0])
        lines.append(_join_row(cur_parts))
    return "\n".join(line for line in lines if line.strip())


def _join_row(parts: list[tuple[float, str]]) -> str:
    out = ""
    prev_x: float | None = None
    for x, txt in parts:
        if prev_x is not None and x - prev_x > 12 and not out.endswith(" ") and not txt.startswith(" "):
            out += " "
        out += txt
        prev_x = x + len(txt) * 4.5
    return re.sub(r"[ \t]{2,}", " ", out).strip()


def extract_pdf_pages(path: str | Path) -> list[dict[str, Any]]:
    data = Path(path).read_bytes()
    objs = _load_objects(data)
    catalogs = [n for n, b in objs.items() if re.search(rb"/Type\s*/Catalog\b", b)]
    if not catalogs:
        raise ValueError("PDF catalog not found.")
    pages_m = re.search(rb"/Pages\s+(\d+)\s+\d+\s+R", objs[catalogs[0]])
    if not pages_m:
        raise ValueError("PDF Pages root not found.")

    def collect(node_num: int) -> list[int]:
        body = objs.get(node_num, b"")
        if re.search(rb"/Type\s*/Page\b", body):
            return [node_num]
        kids_m = re.search(rb"/Kids\s*\[(.*?)\]", body, re.DOTALL)
        if not kids_m:
            return []
        result: list[int] = []
        for ref in re.findall(rb"(\d+)\s+\d+\s+R", kids_m.group(1)):
            result.extend(collect(int(ref)))
        return result

    ordered = collect(int(pages_m.group(1)))
    pages: list[dict[str, Any]] = []
    for idx, pnum in enumerate(ordered, start=1):
        pdict = objs[pnum]
        fonts = _page_fonts(pdict, objs)
        stream = _page_stream(pdict, objs)
        text = _extract_page_text(stream, fonts)
        pages.append({"page": idx, "text": text, "empty": not bool(text.strip())})
    return pages
