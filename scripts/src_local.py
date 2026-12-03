"""서울시청 '채용시험' 게시판과 경기도청 채용 게시판 수집."""
import os
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from common import clean, decode_html, dstr, one_line, parse_date

SEOUL = os.environ.get("SEOUL_BASE", "https://www.seoul.go.kr")
SEOUL_FILE = os.environ.get("SEOULFILE_BASE", "https://seoulboard.seoul.go.kr")
GG = os.environ.get("GG_BASE", "https://www.gg.go.kr")


def _soup(r):
    return BeautifulSoup(decode_html(r), "html.parser")


class Seoul:
    key = "seoul"
    label = "서울시"
    bbs = "166"

    def __init__(self, f):
        self.f = f
        self.list_url = f"{SEOUL}/news/news_employ.do"

    def probe(self):
        self.list_page(1, per=10)
        return True

    def list_page(self, page, per=50):
        r = self.f.get(self.list_url, params={"bbsNo": self.bbs, "curPage": str(page), "cntPerPage": str(per)})
        r.raise_for_status()
        soup = _soup(r)
        rows = []
        for tr in soup.select("table tbody tr"):
            a = tr.find("a")
            if not a:
                continue
            m = re.search(r"fnTbbsView\(\s*'?(\d+)'?\s*\)", (a.get("href") or "") + (a.get("onclick") or "")) \
                or re.search(r"nttNo=(\d+)", a.get("href") or "")
            if not m:
                continue
            tds = tr.find_all("td")
            if len(tds) < 5:
                continue
            for sp in a.select("span"):
                sp.decompose()
            posted, _ = parse_date(tds[3].get_text(" ", strip=True))
            dl, dlt = parse_date(tds[4].get_text(" ", strip=True))
            sid = m.group(1)
            dept = one_line(tds[2].get_text(" ", strip=True))
            rows.append({
                "src": "seoul", "via": "seoul", "sid": sid, "title": one_line(a.get_text(" ", strip=True)),
                "org": f"서울특별시 {dept}".strip(), "dept": dept, "org_type": "", "posted": dstr(posted),
                "deadline": dstr(dl), "deadline_time": dlt,
                "url": f"{SEOUL}/news/news_employ.do?bbsNo={self.bbs}&nttNo={sid}",
            })
        if not rows and not soup.select("table"):
            raise ValueError("채용시험 목록 표를 찾지 못했습니다 — 서울시 누리집 화면이 바뀌었을 수 있습니다")
        return rows

    def detail(self, row):
        r = self.f.get(row["url"])
        r.raise_for_status()
        soup = _soup(r)
        box = soup.select_one(".sib-viw-type-basic") or soup
        text = one_line(box.get_text(" ", strip=True))
        out = {"files": [], "grade": "", "region_text": "", "start": None}

        def grab(label, stop):
            m = re.search(rf"{label}\s+(.+?)\s+(?:{stop})", text)
            return m.group(1).strip() if m else ""

        out["status"] = grab("공고상태", "채용방식|담당부서")
        out["method"] = grab("채용방식", "담당부서|문의|등록일")
        dept = grab("담당부서", "문의|등록일")
        if dept:
            out["dept"] = dept
        m = re.search(r"채용마감일자\s+([\d\-.: ]+)", text)
        if m:
            d, dt = parse_date(m.group(1))
            out["deadline"], out["deadline_time"] = dstr(d), dt
        m = re.search(r"등록일\s+([\d\-.]+)", text)
        if m:
            out["posted"] = dstr(parse_date(m.group(1))[0])
        cont = box.select_one(".sib-viw-type-basic-content")
        out["body"] = clean(cont.get_text("\n")) if cont else ""
        for a in box.select("a[href*='getFile'], a[href*='FileDown'], a[href*='download']"):
            name = one_line(a.get_text(" ", strip=True))
            href = a.get("href") or ""
            if not name or name in ("바로보기", "바로듣기", "다운로드"):
                continue
            url = href if href.startswith("http") else urljoin(SEOUL_FILE + "/", href)
            if not any(x["url"] == url for x in out["files"]):
                out["files"].append({"name": name, "url": url})
        return out


GG_BOARDS = [
    # (bsIdx, menuId, 이름, 기본 고용형태 힌트)
    ("677", "2210", "임기제·개방형", ""),
    ("638", "2468", "경력경쟁", ""),
    ("585", "2423", "공개경쟁", ""),
    ("849", "1534028", "공무직·청원경찰", "공무직"),
    ("475", "1563", "공공기관", "공공기관"),
    ("476", "1564", "기타 채용", ""),
]


class Gyeonggi:
    key = "gg"
    label = "경기도"

    def __init__(self, f):
        self.f = f

    def probe(self):
        self.list_board(GG_BOARDS[0], 0, 5)
        return True

    def list_board(self, board, offset, limit=50):
        bs, menu, name, hint = board
        r = self.f.post(f"{GG}/ajax/board/getList.do", data={
            "bsIdx": bs, "bcIdx": "0", "menuId": menu, "isManager": "false", "isCharge": "false",
            "offset": str(offset), "limit": str(limit),
        }, headers={"X-Requested-With": "XMLHttpRequest",
                    "Referer": f"{GG}/bbs/board.do?bsIdx={bs}&menuId={menu}"})
        r.raise_for_status()
        try:
            j = r.json()
        except ValueError:
            raise ValueError("경기도 게시판 목록을 읽지 못했습니다(JSON 아님) — 화면이 바뀌었을 수 있습니다")
        rows = []
        for it in j.get("items") or []:
            sid = str(it.get("B_IDX") or "")
            title = one_line(it.get("SUBJECT") or "")
            if not sid or not title:
                continue
            posted, _ = parse_date(it.get("WRITE_DATE2") or it.get("WRITE_DATE3") or "")
            dl, dlt = parse_date(it.get("ADD_COLUMN01") or "")
            dept = one_line(it.get("WRITER") or "")
            if re.search(r"^\(재\)|재단|공사|공단|진흥원|의료원|연구원|센터|병원|경기도", dept):
                org = dept  # 산하기관이 직접 올린 공고
            elif dept:
                org = f"경기도 {dept}"
            else:
                org = "경기도"
            rows.append({
                "src": "gg", "via": "gg", "sid": sid, "title": title,
                "org": org,
                "dept": dept, "board": name, "board_hint": hint, "org_type": "",
                "posted": dstr(posted), "deadline": dstr(dl), "deadline_time": dlt,
                "url": (f"{GG}/bbs/boardView.do?bIdx={sid}&bsIdx={bs}&bcIdx=0&menuId={menu}"
                        "&isManager=false&isCharge=false&page=1"),
                "first_file": ({"name": one_line(it.get("IMAGE_STR") or "") or "첨부파일",
                                "url": urljoin(GG + "/", it["IMAGE_URL"])} if it.get("IMAGE_URL") else None),
            })
        return rows, int(j.get("total") or 0)

    def detail(self, row):
        r = self.f.get(row["url"])
        r.raise_for_status()
        soup = _soup(r)
        box = soup.select_one("div.s-v-board-default") or soup.select_one("#content") or soup
        out = {"files": [], "grade": "", "region_text": "", "start": None}
        head = box.select_one(".header")
        if head:
            ht = head.get_text(" ", strip=True)
            m = re.search(r"접수마감일\s*([\d\-.: ]+)", ht)
            if m:
                d, dt = parse_date(m.group(1))
                if d:
                    out["deadline"], out["deadline_time"] = dstr(d), dt
        cont = box.select_one(".content")
        out["body"] = clean(cont.get_text("\n")) if cont else ""
        for a in box.select("a.filename, dl.file a[href*='download.do']"):
            href = a.get("href") or ""
            if "download.do" not in href:
                continue
            name = re.sub(r"\s*\[[\d.,]+\s*[KMG]?B\]\s*$", "", one_line(a.get_text(" ", strip=True)), flags=re.I)
            if not name or name in ("바로보기", "듣기"):
                continue
            url = href if href.startswith("http") else urljoin(GG + "/", href)
            if not any(x["url"] == url for x in out["files"]):
                out["files"].append({"name": name, "url": url})
        if not out["files"] and row.get("first_file"):
            out["files"].append(row["first_file"])
        return out
