"""나라일터(인사혁신처) 공고 수집.

나라일터(gojobs.go.kr)는 해외 서버에서 접속이 막혀 있을 수 있습니다. 그때는 나라일터 공고를
그대로 받아 싣는 정책브리핑(korea.kr) '채용정보'에서 같은 공고를 읽어 옵니다.
"""
import os
import re
from urllib.parse import urlencode

from bs4 import BeautifulSoup

from common import clean, decode_html, dstr, one_line, parse_date

GOJOBS = os.environ.get("GOJOBS_BASE", "https://www.gojobs.go.kr")
KOREA = os.environ.get("KOREA_BASE", "https://www.korea.kr")

_ICON = {"국가": "국가", "지자체": "지자체", "교육": "교육", "교육청": "교육", "공공": "공공"}


def _soup(r):
    return BeautifulSoup(decode_html(r), "html.parser")


class Gojobs:
    key = "gojobs"
    label = "나라일터"

    def __init__(self, f):
        self.f = f
        self.list_url = f"{GOJOBS}/apmList.do"

    def home(self):
        return f"{GOJOBS}/apmList.do?menuNo=401&mngrMenuYn=N&selMenuNo=400&upperMenuNo="

    def probe(self):
        r = self.f.get(self.home(), retries=1, timeout=(8, 25))
        r.raise_for_status()
        if "apmTbl" not in decode_html(r):
            raise ValueError("모집공고 목록 표(apmTbl)를 찾지 못했습니다")
        return True

    def _form(self, page, keyword=""):
        return {
            "flag": "", "searchDetail": "", "searchJobsecode": "020", "searchEmpmnsecode": "",
            "recentEmploy": "", "empmnsn": "0", "employStep": "", "prgl": "apmList",
            "searchWorkareaname": "전체", "areanm": "전국", "menuNo": "401", "selMenuNo": "400",
            "upperMenuNo": "", "wd": "", "isShowBtn": "N", "listViewYn": "N",
            "searchSelectninsttnm": "", "searchKeyword": keyword, "detailKeyword": "",
            "searchInsttsecode": "", "searchType": "", "serachAreaClassCd": "00000",
            "searchWorkareacode": "", "searchSdate": "", "searchEdate": "", "searchOrdr": "",
            "pageIndex": str(page),
        }

    def list_page(self, page, keyword=""):
        r = self.f.post(self.list_url, data=self._form(page, keyword),
                        headers={"Referer": self.home()})
        r.raise_for_status()
        soup = _soup(r)
        tbl = soup.select_one("#apmTbl")
        if tbl is None:
            raise ValueError("모집공고 목록 표(apmTbl)를 찾지 못했습니다 — 나라일터 화면이 바뀌었을 수 있습니다")
        rows = []
        for tr in tbl.select("tbody tr"):
            tds = tr.find_all("td")
            if len(tds) < 5:
                continue
            a = tds[1].find("a")
            if not a:
                continue
            href = (a.get("href") or "") + " " + (a.get("onclick") or "")
            m = re.search(r"fn_apmView\(\s*'([^']*)'\s*,\s*'(\d+)'", href) or re.search(
                r"empmnsn=(\d+)", href)
            if not m:
                continue
            if m.re.groups == 2:
                code, sid = m.group(1), m.group(2)
            else:
                code, sid = "020", m.group(1)
            img = tds[1].find("img")
            org_type = _ICON.get((img.get("alt") or "").strip(), "") if img else ""
            posted, _ = parse_date(tds[3].get_text(" ", strip=True))
            dl, dlt = parse_date(tds[4].get_text(" ", strip=True))
            rows.append({
                "src": "nara", "via": "gojobs", "sid": sid, "code": code,
                "title": one_line(a.get_text(" ", strip=True)),
                "org": one_line(tds[2].get_text(" ", strip=True)),
                "org_type": org_type, "posted": dstr(posted), "deadline": dstr(dl),
                "deadline_time": dlt, "url": self.view_url(code, sid),
            })
        return rows

    @staticmethod
    def view_url(code, sid):
        page = {"060": "smbView.do", "INJAE": "apmViewNew.do"}.get(code, "apmView.do")
        return f"{GOJOBS}/{page}?empmnsn={sid}"

    def detail(self, row):
        r = self.f.get(row["url"], headers={"Referer": self.home()})
        r.raise_for_status()
        soup = _soup(r)
        kv = {}
        for th in soup.select("#apmViewTbl th, table th"):
            k = one_line(th.get_text(" ", strip=True))
            td = th.find_next_sibling("td")
            if k and td is not None and k not in kv:
                kv[k] = td
        if not kv:
            raise ValueError("공고 상세 표를 찾지 못했습니다")
        out = {"files": []}

        def val(*names):
            for n in names:
                for k, td in kv.items():
                    if k.replace(" ", "").startswith(n):
                        return one_line(td.get_text(" ", strip=True))
            return ""

        out["grade"] = val("채용직급", "선발예정직급", "채용분야")
        out["region_text"] = val("근무지역", "근무지")
        s, _ = parse_date(val("접수시작일"))
        d, dt = parse_date(val("접수마감일", "마감일"))
        p, _ = parse_date(val("등록일", "게시일"))
        out.update(start=dstr(s), deadline=dstr(d), deadline_time=dt, posted=dstr(p))
        org = val("기관명")
        if org:
            out["org"] = re.sub(r"\s*조회\s*[\d,]+\s*$", "", org)
        ta = soup.select_one("textarea#content") or soup.select_one("textarea")
        body = ta.get_text("\n") if ta else ""
        out["body"] = clean(body)
        for a in soup.select("a"):
            h = (a.get("href") or "") + " " + (a.get("onclick") or "")
            m = re.search(r"gfn_fileDown\(\s*'((?:[^'\\]|\\.)*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'", h)
            if m:
                name, uuid, gbn = m.group(1), m.group(2), m.group(3)
                url = f"{GOJOBS}/downFile.do?" + urlencode({"filenm": name, "uuid": uuid, "saveGbn": gbn})
                if not any(x["url"] == url for x in out["files"]):
                    out["files"].append({"name": one_line(name), "url": url})
        return out


class KoreaKr:
    """정책브리핑 '채용정보' — 나라일터 공고를 그대로 받아 싣는 곳(해외에서도 열림)."""
    key = "korea"
    label = "나라일터(정책브리핑 경유)"

    def __init__(self, f):
        self.f = f
        self.list_url = f"{KOREA}/archive/recruitInfoList.do"

    def probe(self):
        r = self.f.get(self.list_url, retries=1, timeout=(8, 25))
        r.raise_for_status()
        if "recruitInfoView" not in decode_html(r):
            raise ValueError("채용정보 목록을 찾지 못했습니다")
        return True

    def list_page(self, page, keyword="", since=None, until=None):
        params = {"pageIndex": str(page)}
        if keyword:
            params["srchWord"] = keyword
        if since:
            params.update(startDate=since, endDate=until or "", srchDateType="regiDate")
        r = self.f.get(self.list_url, params=params)
        r.raise_for_status()
        soup = _soup(r)
        rows = []
        for tr in soup.select("table tbody tr"):
            a = tr.select_one("td.subject a") or tr.find("a", href=re.compile(r"recruitInfoView"))
            if not a:
                continue
            m = re.search(r"dataId=(\d+)", (a.get("href") or "") + (a.get("onclick") or ""))
            if not m:
                continue
            tds = tr.find_all("td")
            org = one_line(tds[1].get_text(" ", strip=True)) if len(tds) > 1 else ""
            posted, _ = parse_date(tds[2].get_text(" ", strip=True)) if len(tds) > 2 else (None, None)
            dl, dlt = parse_date(tds[3].get_text(" ", strip=True)) if len(tds) > 3 else (None, None)
            sid = m.group(1)
            rows.append({
                "src": "nara", "via": "korea", "sid": sid, "code": "",
                "title": one_line(a.get_text(" ", strip=True)), "org": org, "org_type": "",
                "posted": dstr(posted), "deadline": dstr(dl), "deadline_time": dlt,
                "url": f"{KOREA}/archive/recruitInfoView.do?dataId={sid}",
            })
        return rows

    def detail(self, row):
        r = self.f.get(row["url"])
        r.raise_for_status()
        soup = _soup(r)
        out = {"files": [], "grade": "", "region_text": "", "start": None}
        t = soup.select_one("input#titleText")
        if t and t.get("value"):
            out["title"] = one_line(t["value"])
        h2 = soup.select_one(".article_head h2") or soup.find("h2", string=re.compile("기관명"))
        if h2:
            out["org"] = one_line(re.sub(r"^\s*기관명\s*:?", "", h2.get_text(" ", strip=True)))
        info = soup.select_one(".article_head .info") or soup
        txt = info.get_text(" ", strip=True)
        m = re.search(r"등록일\s*:?\s*([\d.\-\s]+)", txt)
        if m:
            out["posted"] = dstr(parse_date(m.group(1))[0])
        m = re.search(r"마감일\s*:?\s*([\d.\-\s:]+)", txt)
        if m:
            d, dt = parse_date(m.group(1))
            out["deadline"], out["deadline_time"] = dstr(d), dt
        body = soup.select_one("div.view_cont") or soup.select_one("div.article_body")
        out["body"] = clean(body.get_text("\n")) if body else ""
        out["body"] = re.sub(r"<?\s*자료\s*제공\s*=.*$", "", out["body"], flags=re.S).strip()
        for a in soup.select("a[href*='/common/download.do']"):
            name = one_line(a.get_text(" ", strip=True))
            if not name or name in ("내려받기", "다운로드", "바로보기"):
                continue
            href = a["href"]
            url = href if href.startswith("http") else KOREA + href
            if not any(x["url"] == url for x in out["files"]):
                out["files"].append({"name": name, "url": url})
        if not out["files"]:  # 파일 이름 고리가 없고 '내려받기'만 있는 화면
            for a in soup.select("a[href*='/common/download.do']"):
                href = a["href"]
                url = href if href.startswith("http") else KOREA + href
                if not any(x["url"] == url for x in out["files"]):
                    out["files"].append({"name": "공고문", "url": url})
        return out
