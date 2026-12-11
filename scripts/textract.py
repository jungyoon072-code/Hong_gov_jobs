"""공고문 첨부파일(HWPX·HWP·PDF·DOCX)에서 글자만 뽑아냅니다."""
import io
import re
import shutil
import struct
import subprocess
import tempfile
import zipfile
import zlib
import xml.etree.ElementTree as ET

MAX_CHARS = 250_000


def sniff(name, data):
    head = data[:8]
    ext = (name or "").lower().rsplit(".", 1)[-1] if "." in (name or "") else ""
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "hwp" if ext != "doc" else "doc"
    if head.startswith(b"PK"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                names = z.namelist()
        except zipfile.BadZipFile:
            return ext or "zip"
        if any(n.startswith("Contents/") for n in names):
            return "hwpx"
        if "word/document.xml" in names:
            return "docx"
        return "zip"
    if ext in ("txt", "csv"):
        return "txt"
    return ext


def extract(name, data):
    """(글자, 방식, 메모) 를 돌려줍니다. 읽지 못하면 글자는 빈 문자열."""
    kind = sniff(name, data)
    try:
        if kind == "hwpx":
            return _cap(hwpx_text(data)), "hwpx", ""
        if kind == "hwp":
            t, note = hwp_text(data)
            return _cap(t), "hwp", note
        if kind == "pdf":
            t, note = pdf_text(data)
            return _cap(t), "pdf", note
        if kind == "docx":
            return _cap(docx_text(data)), "docx", ""
        if kind == "txt":
            for enc in ("utf-8", "cp949"):
                try:
                    return _cap(data.decode(enc)), "txt", ""
                except UnicodeDecodeError:
                    pass
        return "", kind or "?", "글자를 읽을 수 없는 파일 형식"
    except Exception as e:  # 파일이 깨졌거나 특이한 형식
        return "", kind or "?", f"읽기 실패: {type(e).__name__}"


_SURROGATE = re.compile("[\ud800-\udfff]")


def _fix_surrogates(t):
    """한글(HWP) 본문은 2바이트씩 읽어 글자로 바꾸므로, 이모지·특수기호 같은 글자가 반쪽짜리 글자 두 개로
    남을 수 있습니다. 그대로 두면 저장할 때 UnicodeEncodeError 가 나서 그 공고를 건너뛰게 되므로,
    짝이 맞는 것은 원래 글자로 합치고 짝 없는 것은 지웁니다."""
    if not _SURROGATE.search(t):
        return t
    return t.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace").replace("�", "")


def _cap(t):
    t = _fix_surrogates(t or "")
    t = re.sub(r"[ \t ]+", " ", t)
    t = re.sub(r"\n\s*\n+", "\n", t)
    return t[:MAX_CHARS].strip()


# ---------------------------------------------------------------- HWPX

def _local(tag):
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def hwpx_text(data):
    out = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = z.namelist()
        secs = sorted(
            (n for n in names if re.match(r"Contents/section\d+\.xml$", n)),
            key=lambda n: int(re.findall(r"\d+", n)[-1]),
        )
        for n in secs:
            _hx_walk(ET.fromstring(z.read(n)), out)
        if not out and "Preview/PrvText.txt" in names:
            return z.read("Preview/PrvText.txt").decode("utf-8", "ignore")
    return "\n".join(out)


def _hx_t(t):
    s = t.text or ""
    for ch in t:
        if _local(ch.tag) in ("tab", "fwSpace", "nbSpace", "lineBreak"):
            s += " "
        s += ch.tail or ""
    return s


def _hx_walk(el, out):
    for ch in el:
        lt = _local(ch.tag)
        if lt == "p":
            buf, nested = [], []
            for run in ch:
                for x in run:
                    lx = _local(x.tag)
                    if lx == "t":
                        buf.append(_hx_t(x))
                    else:
                        nested.append(x)
            line = "".join(buf).strip()
            if line:
                out.append(line)
            for x in nested:
                if _local(x.tag) == "tbl":
                    _hx_table(x, out)
                else:
                    _hx_walk(x, out)
        elif lt == "tbl":
            _hx_table(ch, out)
        else:
            _hx_walk(ch, out)


def _hx_table(tbl, out):
    """표는 한 줄에 한 행씩, 칸 사이를 ' | ' 로 이어 근거 문장이 행 단위로 보이게 합니다."""
    for tr in tbl:
        if _local(tr.tag) != "tr":
            continue
        cells = []
        for tc in tr:
            if _local(tc.tag) != "tc":
                continue
            sub = []
            _hx_walk(tc, sub)
            cells.append(" ".join(sub))
        line = " | ".join(c for c in cells if c)
        if line:
            out.append(line)


# ---------------------------------------------------------------- HWP 5.0

_HWPTAG_PARA_TEXT = 67
# 8글자(16바이트)를 차지하는 제어 문자: 인라인·확장 제어
_WIDE_CTRL = {1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23}


def hwp_text(data):
    import olefile
    ole = olefile.OleFileIO(io.BytesIO(data))
    try:
        header = ole.openstream("FileHeader").read()
        if not header.startswith(b"HWP Document File"):
            return "", "한글 파일 머리글이 아님"
        flags = struct.unpack("<I", header[36:40])[0]
        compressed = bool(flags & 1)
        password = bool(flags & 2)
        distribute = bool(flags & 4)
        if password:
            return _prv(ole), "암호가 걸린 한글 파일(미리보기 글자만 읽음)"
        sections = sorted(
            (e for e in ole.listdir() if len(e) == 2 and e[0] == "BodyText" and e[1].startswith("Section")),
            key=lambda e: int(re.findall(r"\d+", e[1])[0]),
        )
        if distribute or not sections:
            return _prv(ole), "배포용 한글 파일(미리보기 글자만 읽음)"
        out = []
        for e in sections:
            raw = ole.openstream(e).read()
            if compressed:
                try:
                    raw = zlib.decompress(raw, -15)
                except zlib.error:
                    raw = zlib.decompressobj(-15).decompress(raw)
            out.extend(_hwp_records(raw))
        text = "\n".join(t for t in out if t.strip())
        if not text.strip():
            return _prv(ole), "본문을 읽지 못해 미리보기 글자만 읽음"
        return text, ""
    finally:
        ole.close()


def _prv(ole):
    try:
        return ole.openstream("PrvText").read().decode("utf-16-le", "ignore")
    except OSError:
        return ""


def _hwp_records(buf):
    pos, n = 0, len(buf)
    while pos + 4 <= n:
        h = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        tag = h & 0x3FF
        size = (h >> 20) & 0xFFF
        if size == 0xFFF:
            if pos + 4 > n:
                break
            size = struct.unpack_from("<I", buf, pos)[0]
            pos += 4
        body = buf[pos:pos + size]
        pos += size
        if tag == _HWPTAG_PARA_TEXT:
            yield _hwp_para(body)


def _hwp_para(body):
    chars = []
    i, n = 0, len(body) // 2
    while i < n:
        c = struct.unpack_from("<H", body, i * 2)[0]
        if c < 32:
            if c in _WIDE_CTRL:
                if c == 9:
                    chars.append("\t")
                i += 8
                continue
            if c in (10, 13):
                chars.append("\n")
            elif c in (24, 30, 31):
                chars.append(" ")
            i += 1
            continue
        chars.append(chr(c))
        i += 1
    return "".join(chars)


# ---------------------------------------------------------------- PDF

def pdf_text(data, max_pages=40):
    text, note = "", ""
    try:
        from pypdf import PdfReader
        rd = PdfReader(io.BytesIO(data))
        if rd.is_encrypted:
            try:
                rd.decrypt("")
            except Exception:
                pass
        parts = []
        for pg in rd.pages[:max_pages]:
            try:
                parts.append(pg.extract_text() or "")
            except Exception:
                parts.append("")
        text = "\n".join(parts)
    except Exception as e:
        note = f"pypdf 실패: {type(e).__name__}"
    if _hangul_ratio(text) < 0.15 and shutil.which("pdftotext"):
        with tempfile.NamedTemporaryFile(suffix=".pdf") as tf:
            tf.write(data)
            tf.flush()
            try:
                r = subprocess.run(["pdftotext", "-l", str(max_pages), "-enc", "UTF-8", tf.name, "-"],
                                   capture_output=True, timeout=90)
                t2 = r.stdout.decode("utf-8", "ignore")
                if _hangul_ratio(t2) > _hangul_ratio(text):
                    text, note = t2, ""
            except (subprocess.TimeoutExpired, OSError):
                pass
    if len(text.strip()) < 40:
        note = note or "글자가 없는 PDF(스캔 이미지일 수 있음)"
    return text, note


def _hangul_ratio(t):
    if not t:
        return 0.0
    letters = [c for c in t if not c.isspace()]
    if not letters:
        return 0.0
    return sum(1 for c in letters if "가" <= c <= "힣") / len(letters)


# ---------------------------------------------------------------- DOCX

def docx_text(data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = ET.fromstring(z.read("word/document.xml"))
    out = []
    for p in root.iter():
        if _local(p.tag) != "p":
            continue
        line = "".join(el.text or "" for el in p.iter() if _local(el.tag) == "t")
        if line.strip():
            out.append(line)
    return "\n".join(out)
