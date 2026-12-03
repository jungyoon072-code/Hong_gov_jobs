"""공통 도구: 접속, 날짜, 글자 정리."""
import gzip
import hashlib
import json
import os
import re
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse

import requests

KST = timezone(timedelta(hours=9))

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def now_kst():
    return datetime.now(KST)


def today_kst():
    return now_kst().date()


def iso_now():
    return now_kst().isoformat(timespec="seconds")


class SiteDown(Exception):
    """이번 실행에서 접속이 안 되는 사이트."""


class Fetcher:
    """사이트마다 간격을 두고 차례로 부르는 접속기."""

    def __init__(self, delay=0.45, timeout=(10, 45)):
        self.s = requests.Session()
        self.s.headers.update({
            "User-Agent": UA,
            "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.5",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        })
        self.delay = delay
        self.timeout = timeout
        self.last = {}
        self.count = 0
        self.bytes = 0
        self.down = {}

    def _wait(self, host):
        gap = self.delay - (time.time() - self.last.get(host, 0))
        if gap > 0:
            time.sleep(gap)
        self.last[host] = time.time()

    def mark_down(self, url, why):
        self.down[urlparse(url).netloc] = why

    def request(self, method, url, retries=2, stream_limit=None, **kw):
        host = urlparse(url).netloc
        if host in self.down:
            raise SiteDown(f"{host}: {self.down[host]}")
        kw.setdefault("timeout", self.timeout)
        last_err = None
        for attempt in range(retries + 1):
            self._wait(host)
            try:
                if stream_limit:
                    r = self.s.request(method, url, stream=True, **kw)
                    chunks, size = [], 0
                    for ch in r.iter_content(65536):
                        size += len(ch)
                        if size > stream_limit:
                            r.close()
                            raise ValueError(f"파일이 너무 큽니다({size // 1048576}MB 넘음)")
                        chunks.append(ch)
                    r._content = b"".join(chunks)
                else:
                    r = self.s.request(method, url, **kw)
                self.count += 1
                self.bytes += len(r.content or b"")
                if r.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                    last_err = requests.HTTPError(f"HTTP {r.status_code}")
                    time.sleep(2.0 * (attempt + 1))
                    continue
                return r
            except (requests.ConnectionError, requests.Timeout) as e:
                last_err = e
                if attempt < retries:
                    time.sleep(1.5 * (attempt + 1))
        raise last_err

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)


def decode_html(r):
    """한국 관공서 페이지는 UTF-8과 EUC-KR이 섞여 있어 직접 가려 읽습니다."""
    raw = r.content or b""
    ctype = (r.headers.get("content-type") or "").lower()
    m = re.search(r"charset=([\w-]+)", ctype)
    cands = []
    if m:
        cands.append(m.group(1))
    m2 = re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", raw[:4096], re.I)
    if m2:
        cands.append(m2.group(1).decode("ascii", "ignore"))
    cands += ["utf-8", "cp949"]
    for enc in cands:
        enc = enc.lower()
        if enc in ("euc-kr", "ks_c_5601-1987", "x-windows-949"):
            enc = "cp949"
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", "replace")


# ---------------------------------------------------------------- 글자 정리

_ZW = dict.fromkeys(map(ord, "​‌‍﻿⁠"), None)


def clean(s):
    if not s:
        return ""
    s = unicodedata.normalize("NFC", str(s)).translate(_ZW)
    s = s.replace(" ", " ").replace("　", " ")
    s = re.sub(r"[ \t\f\v]+", " ", s)
    s = re.sub(r"\s*\n\s*", "\n", s)
    return s.strip()


def one_line(s):
    return re.sub(r"\s+", " ", clean(s)).strip()


_STRIP = set(" \t\r\n 　·ㆍ•‧∙・‐-‑–—_/\\.,()[]{}<>「」『』〈〉《》'\"“”‘’:;!?~|*※○●◦▪■□◆◇▶▷►-+=#&")


def compact_map(s):
    """띄어쓰기·문장부호를 뺀 글자열과, 그 글자가 원문 몇 번째였는지의 목록."""
    out, idx = [], []
    for i, ch in enumerate(s or ""):
        if ch in _STRIP:
            continue
        out.append(ch.lower())
        idx.append(i)
    return "".join(out), idx


def compact(s):
    return compact_map(s)[0]


def norm_key(s):
    """같은 공고인지 견줄 때 쓰는 이름(띄어쓰기·괄호·문장부호 무시)."""
    return compact(s)


def sha1(s):
    return hashlib.sha1(s.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- 날짜

def parse_date(s):
    """'2026-12-03', '2026.12.03', '2026. 12. 3.', '20261203' → (date, '18:00' 또는 None)"""
    if not s:
        return None, None
    s = str(s).strip()
    m = re.search(r"(20\d{2})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})", s)
    if not m:
        m = re.search(r"(20\d{2})(\d{2})(\d{2})", s)
    if not m:
        return None, None
    try:
        d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None, None
    t = None
    mt = re.search(r"(\d{1,2}):(\d{2})", s[m.end():])
    if mt:
        t = f"{int(mt.group(1)):02d}:{mt.group(2)}"
    return d, t


def dstr(d):
    return d.isoformat() if d else None


def to_date(s):
    if not s:
        return None
    try:
        return date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


# ---------------------------------------------------------------- 파일

def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as fp:
            return json.load(fp)
    except FileNotFoundError:
        return default
    except json.JSONDecodeError:
        return default


def write_json(path, obj, compact_out=False):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fp:
        if compact_out:
            json.dump(obj, fp, ensure_ascii=False, separators=(",", ":"))
        else:
            json.dump(obj, fp, ensure_ascii=False, indent=1)
        fp.write("\n")
    os.replace(tmp, path)


class TextCache:
    """내려받은 공고문에서 뽑은 글자를 보관합니다(GitHub 캐시에 저장, 저장소에는 올리지 않음)."""

    def __init__(self, root):
        self.root = root
        os.makedirs(root, exist_ok=True)

    def _p(self, key):
        return os.path.join(self.root, sha1(key)[:2], sha1(key) + ".json.gz")

    def get(self, key):
        p = self._p(key)
        if not os.path.exists(p):
            return None
        try:
            with gzip.open(p, "rt", encoding="utf-8") as fp:
                return json.load(fp)
        except (OSError, json.JSONDecodeError):
            return None

    def put(self, key, obj):
        p = self._p(key)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with gzip.open(p, "wt", encoding="utf-8") as fp:
            json.dump(obj, fp, ensure_ascii=False)

    def prune(self, keep_keys):
        keep = {sha1(k) for k in keep_keys}
        removed = 0
        for d, _, files in os.walk(self.root):
            for fn in files:
                if fn.endswith(".json.gz") and fn[:-8] not in keep:
                    os.remove(os.path.join(d, fn))
                    removed += 1
        return removed
