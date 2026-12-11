#!/usr/bin/env python3
"""심리 계열 공무원 채용 모니터 — 수집기.

  python3 scripts/collect.py              평소 수집
  python3 scripts/collect.py --rescan     최근 공고를 처음부터 다시 훑기
  python3 scripts/collect.py --diagnose   접속·읽기 점검(데이터는 바꾸지 않음)
"""
import argparse
import json
import os
import re
import sys
import time
import traceback
from datetime import datetime, timedelta
from email.utils import format_datetime
from xml.sax.saxutils import escape

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from classify import (DEFAULT_VISIBLE_TYPES, Rules, classify, employment_types,  # noqa: E402
                      fields_of, grade_hint, guess_org_type, region_of)
from common import (Fetcher, SiteDown, TextCache, compact, iso_now, now_kst,  # noqa: E402
                    norm_key, read_json, sha1, to_date, today_kst, write_json)
from src_local import GG_BOARDS, Gyeonggi, Seoul  # noqa: E402
from src_nara import Gojobs, KoreaKr  # noqa: E402
import textract  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG = os.path.join(ROOT, "config.json")
STATE = os.path.join(ROOT, "state", "state.json")
DOCS = os.path.join(ROOT, "docs")
DATA = os.path.join(DOCS, "data")
JOBS = os.path.join(DATA, "jobs.json")
STATUS = os.path.join(DATA, "status.json")
ARCHIVE = os.path.join(DATA, "archive")
FEED = os.path.join(DOCS, "feed.xml")
CACHE = os.environ.get("TEXT_CACHE_DIR", os.path.join(ROOT, ".cache", "texts"))

DEFAULT_CFG = {
    "site_title": "심리 계열 공무원 채용 모니터",
    "sources": {"나라일터": True, "서울시": True, "경기도": True},
    "watch_orgs": [],
    "core_terms": [],
    "related_terms": [],
    "exclude_title_words": [],
    "backfill_days": 30,
    "keep_closed_days": 14,
    "max_checks_per_run": 220,
    "max_downloads_per_run": 120,
    "time_budget_minutes": 22,
    "deep_scan_minutes": 20,
}
RULE_KEYS = ("watch_orgs", "core_terms", "related_terms", "exclude_title_words")
SEARCH_TERMS = ["심리", "상담", "정신건강", "범죄", "진술", "피해자", "중독", "아동보호", "학대", "위기",
                "트라우마", "자살"]
SRC_LABEL = {"nara": "나라일터", "seoul": "서울시", "gg": "경기도"}
DL_LIMIT = 25 * 1024 * 1024


def log(*a):
    print(*a, flush=True)


# ---------------------------------------------------------------- 설정

def load_config():
    """config.json 을 읽습니다. 끝에 남은 쉼표 정도는 봐 줍니다."""
    try:
        raw = open(CONFIG, encoding="utf-8").read()
    except FileNotFoundError:
        return dict(DEFAULT_CFG), None
    fixed = re.sub(r",(\s*[\]}])", r"\1", raw)
    try:
        user = json.loads(fixed)
    except json.JSONDecodeError as e:
        line = raw.splitlines()[e.lineno - 1] if 0 < e.lineno <= len(raw.splitlines()) else ""
        return None, (f"config.json {e.lineno}번째 줄을 읽지 못했습니다: {line.strip()[:80]} "
                      "— 따옴표(\")나 쉼표, 대괄호([ ])가 빠지지 않았는지 확인해 주세요.")
    cfg = dict(DEFAULT_CFG)
    for k, v in user.items():
        if k.startswith("_"):
            continue
        if k in cfg and isinstance(cfg[k], list) and not isinstance(v, list):
            return None, f"config.json 의 {k} 는 [\"낱말\", \"낱말\"] 처럼 대괄호 목록이어야 합니다."
        cfg[k] = v
    src = dict(DEFAULT_CFG["sources"])
    src.update(cfg.get("sources") or {})
    cfg["sources"] = src
    return cfg, None


# ---------------------------------------------------------------- 상태 기록

class Status:
    def __init__(self, mode):
        self.d = {"generated_at": None, "mode": mode, "sources": {}, "messages": [],
                  "queue_left": 0, "checked": 0, "downloaded": 0, "new_items": 0}

    def src(self, name, **kw):
        self.d["sources"].setdefault(name, {}).update(kw)

    def msg(self, level, text):
        log(("[주의] " if level == "warn" else "[오류] " if level == "error" else "[알림] ") + text)
        self.d["messages"].append({"level": level, "text": text})

    def save(self, extra=None):
        self.d["generated_at"] = iso_now()
        if extra:
            self.d.update(extra)
        write_json(STATUS, self.d)


# ---------------------------------------------------------------- 잠시 접속이 안 되는 경우

def is_temporary(e):
    """접속 시간 초과·연결 끊김·서버 장애처럼, 잠시 뒤나 다른 서버에서 다시 하면 풀릴 만한 문제인지."""
    if isinstance(e, (requests.ConnectionError, requests.Timeout, SiteDown)):
        return True
    if isinstance(e, requests.HTTPError):
        code = getattr(getattr(e, "response", None), "status_code", 0) or 0
        return code in (403, 429) or code >= 500
    return False


def short_reason(e):
    if isinstance(e, SiteDown):
        return "접속 안 됨"
    if isinstance(e, requests.exceptions.ConnectTimeout):
        return "응답 없음"
    if isinstance(e, requests.exceptions.ReadTimeout):
        return "응답 늦음"
    if isinstance(e, requests.exceptions.SSLError):
        return "보안 연결 실패"
    if isinstance(e, requests.ConnectionError):
        return "연결 끊김"
    if isinstance(e, requests.HTTPError):
        code = getattr(getattr(e, "response", None), "status_code", None)
        return f"서버 응답 {code}" if code else "서버 오류"
    return type(e).__name__


class NetTrouble:
    """관공서 누리집에 잠시 접속이 안 된 일을 기록합니다.

    GitHub 서버(해외)에서 한국 관공서 누리집에 접속하면, 서버에 따라 가끔 연결이 안 될 때가 있습니다.
    그럴 때는 빨간 '수집 실패' 대신 노란 안내를 하나 띄우고, 새 GitHub 서버에서 한 번 더 수집하도록 알립니다.
    언제부터 몇 번 연달아 안 됐는지는 state.json 의 net_fail 에 남기고, 반나절 넘게 이어질 때만 빨간 안내로 올립니다.
    """

    ESCALATE_HOURS = 12
    WHERE = {"나라일터": "나라일터·정책브리핑", "서울시": "서울시 누리집", "경기도": "경기도청 누리집"}

    def __init__(self, state, status, retry_run):
        if not isinstance(state.get("net_fail"), dict):
            state["net_fail"] = {}
        self.streak = state["net_fail"]
        self.status = status
        self.retry_run = retry_run
        self.now = []  # 이번 실행에서 접속이 안 된 곳
        self.any_fail = False
        self.want_retry = False

    def ok(self, name):
        self.streak.pop(name, None)

    def fail(self, name, reason):
        cur = self.streak.get(name)
        if not isinstance(cur, dict) or not cur.get("since"):
            cur = {"n": 0, "since": iso_now()}
        cur["n"] = int(cur.get("n") or 0) + 1
        self.streak[name] = cur
        try:
            since = datetime.fromisoformat(cur["since"])
            hours = (now_kst() - since).total_seconds() / 3600
            since_txt = f"{since.month}월 {since.day}일 {since:%H:%M}"
        except (TypeError, ValueError):
            hours, since_txt = 0, "얼마 전"
        self.now.append({"name": name, "reason": reason, "n": cur["n"], "hours": hours, "since": since_txt})
        self.any_fail = True
        self.want_retry = True

    def _report(self):
        calm = []
        for x in self.now:
            if x["n"] < 2 or x["hours"] < self.ESCALATE_HOURS:
                calm.append(x)
                continue
            long_ = f"{x['since']}부터 {int(x['hours'])}시간 넘게(연달아 {x['n']}번) 접속하지 못하고 있습니다."
            if x["name"] == "나라일터":
                self.status.msg("error", f"나라일터와 정책브리핑에 {long_} 그동안 올라온 나라일터 공고는 이 사이트에 빠져 있을 수 "
                                         "있으니 나라일터에서 직접 확인해 주세요. 하루 넘게 이어지면 Actions 탭에서 '연결점검'을 "
                                         f"실행해 로그를 Claude에게 보여 주세요. ({x['reason']})")
            else:
                where = "서울시" if x["name"] == "서울시" else "경기도청"
                self.status.msg("warn", f"{where} 누리집에 {long_} {where} 게시판에만 올라오는 공고는 빠질 수 있습니다. "
                                        f"({x['reason']})")
        if not calm:
            return
        names = [x["name"] for x in calm]
        text = "이번 확인에서 " + ", ".join(self.WHERE[n] for n in names) + "에 접속하지 못했습니다."
        top = max(calm, key=lambda x: x["n"])
        if top["n"] >= 2:
            text += f" {top['since']}부터 연달아 {top['n']}번째입니다."
        if "나라일터" in names:
            text += " 나라일터 공고는 이번에 새로 모으지 못했지만, 이미 모아 둔 공고는 그대로 보입니다."
        else:
            text += " " + "·".join(names) + " 공고 가운데 나라일터에 함께 올라온 것은 그대로 모읍니다."
        if self.retry_run and top["n"] >= 2:
            text += " 다른 GitHub 서버에서 다시 확인해도 접속되지 않아, 다음 정기 확인 때 다시 시도합니다."
        elif self.retry_run:
            text += " 다음 정기 확인 때 다시 시도합니다."
        else:
            text += (" GitHub 서버(해외)에서 한국 관공서 누리집에 접속할 때 가끔 생기는 일이라, "
                     "몇 분 뒤 다른 GitHub 서버에서 자동으로 한 번 더 확인합니다.")
        why = [x["reason"] if x["name"] == "나라일터" else f"{'서울시' if x['name'] == '서울시' else '경기도청'}: {x['reason']}"
               for x in calm if x["reason"]]
        if why:
            text += " (" + ", ".join(why) + ")"
        self.status.msg("warn", text)

    def finish(self, state):
        """안내를 남기고, 새 서버에서 다시 수집해야 하는지 돌려줍니다."""
        self._report()
        if not self.streak:
            state.pop("net_fail", None)
        return self.want_retry and not self.retry_run


# ---------------------------------------------------------------- 공고 열쇠

def pkey(row):
    if row["src"] == "nara":
        return "nara|" + norm_key(row["title"]) + "|" + norm_key(row.get("org", ""))[:40] + "|" + (row.get("deadline") or "")
    return f"{row['src']}|{row['sid']}"


def uid(row):
    if row["src"] == "nara":
        return ("ng:" if row.get("via") == "gojobs" else "nk:") + row["sid"]
    return {"seoul": "se:", "gg": "gg:"}[row["src"]] + row["sid"]


# ---------------------------------------------------------------- 첨부 고르기·읽기

_FORM_RX = re.compile(r"원서|이력서|자기소개|서약|동의서|확인서|증명|양식|서식|신청서|제출서류|위임|체크리스트|"
                      r"개인정보|평가표|채점|명단|합격|응시표|추천서|별지|경력기술|직무수행계획|블라인드|"
                      r"응시자\s*유의|유의사항")
_POST_RX = re.compile(r"공고|모집|채용|계획|안내|직무기술서|직무명세|자격|분야|요강")
_EXT_PREF = {"hwpx": 4, "hwp": 3, "docx": 2, "pdf": 1, "txt": 0}


def pick_files(files):
    groups = {}
    for f in files or []:
        name = f.get("name") or ""
        ext = name.lower().rsplit(".", 1)[-1] if "." in name else ""
        if ext and ext not in _EXT_PREF:
            continue
        stem = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", name)
        score = 0
        if _POST_RX.search(name):
            score += 10
        if re.search(r"직무기술서|직무명세", name):
            score += 4
        if _FORM_RX.search(name):
            score -= 25
        g = groups.setdefault(compact(stem) or name, {"score": score, "files": []})
        g["files"].append((_EXT_PREF.get(ext, 0), f))
    ranked = sorted(groups.values(), key=lambda g: -g["score"])
    chosen = [g for g in ranked if g["score"] > -10][:2] or ranked[:1]
    out = []
    for g in chosen:
        out.append([f for _, f in sorted(g["files"], key=lambda x: -x[0])])
    return out


def read_docs(fetcher, files, budget, notes):
    """(공고문 글자 목록, 끝까지 확인했는지) — 내려받기 한도에 걸리면 끝까지 확인 못 한 것으로 봅니다."""
    docs = []
    for group in pick_files(files):
        for f in group:
            if budget["dl"] <= 0:
                return docs, False
            budget["dl"] -= 1
            budget["downloaded"] += 1
            try:
                r = fetcher.get(f["url"], stream_limit=DL_LIMIT, timeout=(10, 90))
                r.raise_for_status()
                data = r.content
                if data[:200].lstrip().lower().startswith((b"<!doctype", b"<html", b"<script")):
                    raise ValueError("파일 대신 안내 화면이 왔습니다")
                text, how, note = textract.extract(f.get("name", ""), data)
            except SiteDown:
                raise
            except Exception as e:  # 한 파일이 안 되면 같은 공고문의 다른 형식으로
                notes.append(f"{f.get('name', '')[:40]}: {type(e).__name__}")
                continue
            if note:
                notes.append(f"{f.get('name', '')[:40]}: {note}")
            if len(text) >= 40:
                docs.append((f.get("name", ""), text))
                break
    return docs, True


# ---------------------------------------------------------------- 목록 훑기

def pick_nara(f, status, cfg):
    """(읽을 곳, 실패 정보). 나라일터에 직접 안 되면 정책브리핑으로, 둘 다 안 되면 (None, 실패 정보)."""
    tried, short, temporary = [], [], True
    for cls in (Gojobs, KoreaKr):
        b = cls(f)
        try:
            b.probe()
            if cls is KoreaKr:
                status.msg("info", "나라일터(gojobs.go.kr)에 직접 접속하지 못해, 나라일터 공고를 그대로 싣는 "
                                   "정책브리핑(korea.kr) 채용정보에서 같은 공고를 읽었습니다. 이 경로로 온 공고는 "
                                   "근무지역·채용직급 칸이 비어 있을 수 있습니다.")
            return b, None
        except Exception as e:
            tried.append(f"{cls.label}: {type(e).__name__} {str(e)[:120]}")
            short.append(f"{'나라일터' if cls is Gojobs else '정책브리핑'}: {short_reason(e)}")
            temporary = temporary and is_temporary(e)
            f.mark_down(b.list_url, str(e)[:80])
            log(f"  - {cls.label} 접속 실패: {type(e).__name__} {str(e)[:200]}")
    return None, {"temporary": temporary, "detail": " / ".join(tried), "short": ", ".join(short)}


def scan_pages(fetch_page, since, max_pages, deadline_ts, label):
    """최신순 목록을 since 날짜 이전 공고가 나올 때까지 넘깁니다."""
    rows, page, done = [], 1, False
    while page <= max_pages and time.time() < deadline_ts:
        got = fetch_page(page)
        if not got:
            done = True
            break
        fresh = [r for r in got if not r.get("posted") or r["posted"] >= since]
        rows.extend(fresh)
        olds = [r for r in got if r.get("posted") and r["posted"] < since]
        if olds and len(olds) >= max(1, len(got) // 2):
            done = True
            break
        page += 1
    if not done and page > max_pages:
        log(f"  - {label}: 쪽 수 한도({max_pages})까지 훑었습니다")
        done = True
    return rows, done


# ---------------------------------------------------------------- 공고 정리

def _md(d):
    """'2026-12-15' → '12.15'"""
    return f"{d[5:7]}.{d[8:10]}" if d and len(d) >= 10 else (d or "?")


def make_item(row, det, res, rules, prev=None):
    title = det.get("title") or row["title"]
    org = det.get("org") or row.get("org", "")
    grade = det.get("grade", "")
    body = det.get("body", "")
    hint = row.get("board_hint", "")
    method = det.get("method", "") or ("공무직" if hint == "공무직" else "")
    org_type = row.get("org_type") or guess_org_type(org)
    regions, rtext = region_of(det.get("region_text", ""), org,
                               hint={"seoul": "서울", "gg": "경기"}.get(row["src"]))
    types = employment_types(title, grade, org_type, method, "공공기관" if hint == "공공기관" else "", org)
    ev_text = " ".join(e["text"] for e in res["evidence"])
    item = {
        "id": prev["id"] if prev else uid(row),
        "key": row["key"],
        "src": [SRC_LABEL[row["src"]]],
        "via": row.get("via"),
        "title": title,
        "org": org,
        "org_type": org_type,
        "posted": det.get("posted") or row.get("posted"),
        "start": det.get("start"),
        "deadline": det.get("deadline") or row.get("deadline"),
        "deadline_time": det.get("deadline_time") or row.get("deadline_time"),
        "grade": grade,
        "grades": grade_hint(title, grade),
        "region": regions,
        "region_text": rtext,
        "types": types,
        "fields": fields_of(f"{title} {grade} {body[:1500]} {ev_text}"),
        "level": res["level"],
        "reason": res["reason"],
        "terms": res["terms"],
        "evidence": res["evidence"],
        "url": row["url"],
        "links": [{"label": SRC_LABEL[row["src"]] + (" (정책브리핑)" if row.get("via") == "korea" else ""),
                   "url": row["url"]}],
        "files": [{"name": x["name"], "url": x["url"]} for x in (det.get("files") or [])][:8],
        "method": det.get("method") or None,
        "board": row.get("board"),
        "watch": rules.watched(org),
        "notes": det.get("notes") or [],
        "first_seen": prev["first_seen"] if prev else iso_now(),
        "updated": iso_now(),
        "alias": prev.get("alias", []) if prev else [],
        "changes": prev.get("changes", []) if prev else [],
    }
    if prev and prev.get("deadline") and item["deadline"] and prev["deadline"] != item["deadline"]:
        item["changes"] = (item["changes"] + [{"at": iso_now(),
                                               "text": f"마감이 {_md(prev['deadline'])}에서 {_md(item['deadline'])}로 바뀌었습니다"}])[-3:]
    return item


def merge_dupes(items):
    """같은 공고가 나라일터와 서울시·경기도 게시판에 함께 올라온 경우 하나로 묶습니다."""
    by_title = {}
    for it in sorted(items.values(), key=lambda x: x["first_seen"]):
        k = norm_key(re.sub(r"\(?\s*재\s*공고\s*\)?", "재공고", it["title"]))
        by_title.setdefault(k, []).append(it)
    for k, group in by_title.items():
        if len(group) < 2:
            continue
        base = group[0]
        for other in group[1:]:
            pb, po = to_date(base.get("posted")), to_date(other.get("posted"))
            if pb and po and abs((pb - po).days) > 7:
                continue
            if base["id"] == other["id"] or other["id"] not in items:
                continue
            for s in other["src"]:
                if s not in base["src"]:
                    base["src"].append(s)
            for ln in other["links"]:
                if all(ln["url"] != x["url"] for x in base["links"]):
                    base["links"].append(ln)
            for fld in ("grade", "region_text", "start", "deadline_time", "method"):
                if not base.get(fld) and other.get(fld):
                    base[fld] = other[fld]
            for fld in ("region", "types", "fields", "terms", "grades"):
                for v in other.get(fld) or []:
                    if v not in base[fld]:
                        base[fld].append(v)
            if other["level"] and (not base["level"] or other["level"] < base["level"]):
                base["level"], base["reason"] = other["level"], other["reason"]
            for ev in other["evidence"]:
                if all(compact(ev["text"])[:60] != compact(x["text"])[:60] for x in base["evidence"]):
                    base["evidence"].append(ev)
            base["evidence"] = base["evidence"][:6]
            if not base["files"]:
                base["files"] = other["files"]
            base["alias"] = sorted(set(base.get("alias", []) + [other["id"]] + other.get("alias", [])))
            del items[other["id"]]
    return items


def is_relevant_follow(rules, row, orgs):
    if rules.core_hits(row["title"]) or rules.related_hits(row["title"]):
        return True
    if rules.watched(row.get("org", "")):
        return True
    o = row.get("org", "")
    return any(o == x or (len(x) > 3 and x in o) for x in orgs)


# ---------------------------------------------------------------- 내보내기

def write_feed(cfg, items, saved_at):
    vis = [x for x in items if not x.get("closed") and x["level"] in (1, 2)
           and any(t in DEFAULT_VISIBLE_TYPES for t in x["types"]) and "전입·파견" not in x["types"]]
    vis.sort(key=lambda x: x["first_seen"], reverse=True)
    now = format_datetime(datetime.fromisoformat(saved_at))
    out = ['<?xml version="1.0" encoding="UTF-8"?>', '<rss version="2.0"><channel>',
           f"<title>{escape(cfg.get('site_title', ''))}</title>",
           "<link>./</link>", "<description>심리 계열 전공자가 지원할 만한 공무원 채용 공고</description>",
           "<language>ko</language>", f"<lastBuildDate>{now}</lastBuildDate>"]
    for x in vis[:60]:
        tag = "/".join(x["types"][:2])
        dl = f" (마감 {x['deadline']})" if x.get("deadline") else ""
        desc = f"{x['org']} · {x['reason']}" + "".join(f"\n{e['text']}" for e in x["evidence"][:2])
        try:
            pub = format_datetime(datetime.fromisoformat(x["first_seen"]))
        except ValueError:
            pub = now
        out.append("<item>"
                   f"<title>{escape(f'[{tag}] ' + x['title'] + dl)}</title>"
                   f"<link>{escape(x['url'])}</link><guid isPermaLink=\"false\">{escape(x['id'])}</guid>"
                   f"<pubDate>{pub}</pubDate><description>{escape(desc)}</description></item>")
    out.append("</channel></rss>")
    with open(FEED, "w", encoding="utf-8") as fp:
        fp.write("\n".join(out) + "\n")


def archive_items(old):
    by_year = {}
    for it in old:
        y = (it.get("deadline") or it.get("posted") or "0000")[:4]
        by_year.setdefault(y, []).append(it)
    for y, lst in by_year.items():
        p = os.path.join(ARCHIVE, f"{y}.json")
        cur = read_json(p, {"items": []})
        ids = {x["id"] for x in cur["items"]}
        for it in lst:
            slim = {k: it.get(k) for k in ("id", "title", "org", "posted", "deadline", "types", "region",
                                           "level", "reason", "terms", "url", "grade", "fields")}
            if slim["id"] in ids:
                cur["items"] = [slim if x["id"] == slim["id"] else x for x in cur["items"]]
            else:
                cur["items"].append(slim)
        cur["items"].sort(key=lambda x: x.get("posted") or "", reverse=True)
        write_json(p, cur)


# ---------------------------------------------------------------- 점검 모드

def diagnose(cfg, rules):
    f = Fetcher(delay=0.3)
    log("■ 연결 점검을 시작합니다. 데이터는 바꾸지 않습니다.\n")
    ok_any = False
    for cls in (Gojobs, KoreaKr, Seoul, Gyeonggi):
        b = cls(f)
        log(f"[{b.label}]")
        try:
            if cls is Gyeonggi:
                rows = []
                for bd in GG_BOARDS[:2]:
                    got, total = b.list_board(bd, 0, 5)
                    log(f"  게시판 '{bd[2]}': 전체 {total}건, 첫 쪽 {len(got)}건")
                    rows += got
            elif cls is Seoul:
                rows = b.list_page(1, per=10)
            else:
                b.probe()
                rows = b.list_page(1)
            log(f"  목록 읽기 성공: {len(rows)}건")
            for r in rows[:4]:
                log(f"   · {r.get('posted')} ~ {r.get('deadline')} | {r['title'][:60]} | {r.get('org', '')[:30]}")
            if rows:
                pick = next((r for r in rows if not rules.is_followup(r["title"])), rows[0])
                det = b.detail(pick)
                log(f"  상세 읽기: 본문 {len(det.get('body', ''))}자, 첨부 {len(det.get('files', []))}개, "
                    f"채용직급 '{det.get('grade', '')[:40]}', 근무지역 '{det.get('region_text', '')[:30]}'")
                docs = []
                if det.get("files"):
                    notes = []
                    docs, _ = read_docs(f, det["files"], {"dl": 2, "downloaded": 0}, notes)
                    for name, text in docs:
                        log(f"  공고문 글자 읽기: '{name[:40]}' → {len(text)}자")
                    for n in notes:
                        log(f"  (참고) {n}")
                res = classify(rules, pick["title"], det.get("grade", ""), det.get("body", ""), docs)
                log(f"  판별 예시: 등급 {res['level']} {res['reason']}")
            ok_any = True
        except Exception as e:
            log(f"  실패: {type(e).__name__}: {str(e)[:300]}")
        log("")
    log(f"요청 {f.count}회, 받은 양 {f.bytes // 1024}KB")
    log("이 로그를 복사해 Claude에게 보여 주시면 원인을 찾을 수 있습니다.")
    return 0 if ok_any else 1


# ---------------------------------------------------------------- 본 수집

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rescan", action="store_true")
    ap.add_argument("--diagnose", action="store_true")
    args = ap.parse_args()
    t_start = time.time()
    mode = "연결점검" if args.diagnose else ("다시훑기" if args.rescan else "수집")
    status = Status(mode)
    cfg, err = load_config()
    if err:
        status.msg("error", err)
        if not args.diagnose:
            status.save()
        return 1
    rules = Rules(cfg)
    if args.diagnose:
        return diagnose(cfg, rules)

    today = today_kst()
    tstr = today.isoformat()
    budget_end = t_start + float(cfg["time_budget_minutes"]) * 60
    scan_end = t_start + float(cfg["time_budget_minutes"]) * 60 * 0.55
    state = read_json(STATE, {})
    state.setdefault("seen", {})
    state.setdefault("queue", [])
    state.setdefault("scan", {})
    state.setdefault("orgs", [])
    cfg_hash = sha1(json.dumps({k: cfg.get(k) for k in RULE_KEYS}, ensure_ascii=False, sort_keys=True))
    first_run = not state.get("scan")
    rescan = args.rescan or (bool(state.get("config_hash")) and state["config_hash"] != cfg_hash)
    if rescan and not args.rescan:
        status.msg("info", "config.json 의 낱말·기관 목록이 바뀌어 최근 공고를 새 조건으로 다시 확인했습니다.")
    backfill = int(cfg["backfill_days"])
    since_full = (today - timedelta(days=backfill)).isoformat()

    jobs = read_json(JOBS, {"items": [], "followups": []})
    items = {it["id"]: it for it in jobs.get("items", [])}
    by_key = {it["key"]: it for it in items.values()}
    followups = {x["id"]: x for x in jobs.get("followups", [])}

    if rescan:
        keep = {}
        for k, v in state["seen"].items():
            dl = v.get("dl")
            if v.get("s") in ("f", "c") or (dl and dl < tstr):
                keep[k] = v
        state["seen"] = keep
        state["scan"] = {}
        state["queue"] = []

    f = Fetcher()
    cache = TextCache(CACHE)
    found = []
    new_rows = 0
    trouble = NetTrouble(state, status, retry_run=os.environ.get("RETRY") == "true")
    if trouble.retry_run:
        log("(앞선 실행에서 접속이 안 된 곳이 있어, 새 GitHub 서버에서 다시 확인하는 실행입니다)\n")

    def scan_since(name):
        last = state["scan"].get(name)
        if not last:
            return since_full, True
        d = to_date(last) - timedelta(days=2)
        return max(d.isoformat(), since_full), False

    # ---------------- 나라일터
    nara = None
    if cfg["sources"].get("나라일터", True):
        log("■ 나라일터")
        nara, why = pick_nara(f, status, cfg)
        if nara:
            trouble.ok("나라일터")
            since, deep = scan_since("nara")
            per = 10 if nara.key == "gojobs" else 20
            maxp = (backfill * 140 // per + 20) if deep else 30
            nara_end = scan_end
            if deep:
                # 처음 실행·다시훑기처럼 30일 치 목록(2,000~3,000건)을 처음부터 넘길 때는 시간을 더 주고,
                # 공고문을 확인할 시간도 그만큼 뒤로 늘립니다.
                nara_end = max(scan_end, t_start + float(cfg["deep_scan_minutes"]) * 60)
                budget_end = max(budget_end, nara_end + 6 * 60)
            try:
                rows, done = scan_pages(lambda p: nara.list_page(p), since, maxp, nara_end, "나라일터")
                found += rows
                status.src("나라일터", ok=True, via=nara.key, rows=len(rows))
                log(f"  {since} 이후 공고 {len(rows)}건")
                if done:
                    state["scan"]["nara"] = tstr
                else:
                    status.msg("info", "나라일터 목록을 시간 안에 다 넘기지 못해, 다음 실행에서 이어서 훑습니다.")
            except Exception as e:
                status.src("나라일터", ok=False, via=nara.key, message=str(e)[:200])
                status.msg("warn", f"나라일터 목록을 읽다가 멈췄습니다: {type(e).__name__} {str(e)[:160]}")
                if is_temporary(e):
                    trouble.want_retry = True
        else:
            status.src("나라일터", ok=False, message="접속 실패")
            if why["temporary"]:
                trouble.fail("나라일터", why["short"])
            else:
                status.msg("error", "나라일터와 정책브리핑 목록을 둘 다 읽지 못했습니다(누리집 화면이 바뀌었을 수 있습니다). "
                                    "나라일터 공고는 이번에 새로 모으지 못했습니다. Actions 탭에서 '연결점검'을 실행해 "
                                    "로그를 Claude에게 보여 주세요. (" + why["detail"] + ")")

    # ---------------- 서울시
    if cfg["sources"].get("서울시", True):
        log("■ 서울시 채용시험 게시판")
        se = Seoul(f)
        since, deep = scan_since("seoul")
        try:
            # 나라일터 목록을 넘기느라 시간을 다 써도 서울시 게시판은 꼭 훑도록 최소 2분 30초를 줍니다
            seoul_end = max(scan_end, time.time() + 150)
            rows, done = scan_pages(lambda p: se.list_page(p, per=50), since, 60 if deep else 4, seoul_end, "서울시")
            found += rows
            status.src("서울시", ok=True, rows=len(rows))
            trouble.ok("서울시")
            log(f"  {since} 이후 공고 {len(rows)}건")
            if done:
                state["scan"]["seoul"] = tstr
        except Exception as e:
            status.src("서울시", ok=False, message=str(e)[:200])
            log(f"  - 서울시 접속 실패: {type(e).__name__} {str(e)[:200]}")
            if is_temporary(e):
                trouble.fail("서울시", short_reason(e))
            else:
                status.msg("warn", "서울시 누리집 채용시험 게시판을 읽지 못했습니다. 서울시 공고 가운데 나라일터에 함께 "
                                   f"올라온 것만 보입니다. ({type(e).__name__} {str(e)[:120]})")

    # ---------------- 경기도
    if cfg["sources"].get("경기도", True):
        log("■ 경기도청 채용 게시판")
        gg = Gyeonggi(f)
        ok_boards, fail = 0, None
        gg_end = max(scan_end, time.time() + 180)  # 경기도 게시판도 최소 3분은 훑습니다
        for bd in GG_BOARDS:
            name = "gg:" + bd[0]
            since, deep = scan_since(name)
            try:
                rows, done = scan_pages(lambda p, bd=bd: gg.list_board(bd, (p - 1) * 50, 50)[0], since,
                                        12 if deep else 2, gg_end, f"경기도 {bd[2]}")
                found += rows
                ok_boards += 1
                log(f"  '{bd[2]}' {since} 이후 {len(rows)}건")
                if done:
                    state["scan"][name] = tstr
            except Exception as e:
                fail = e
                log(f"  '{bd[2]}' 실패: {type(e).__name__} {str(e)[:160]}")
                if not ok_boards:
                    break
        if ok_boards:
            status.src("경기도", ok=True, boards=ok_boards)
            trouble.ok("경기도")
        else:
            status.src("경기도", ok=False, message=str(fail)[:200])
            if is_temporary(fail):
                trouble.fail("경기도", short_reason(fail))
            else:
                status.msg("warn", "경기도청 채용 게시판을 읽지 못했습니다(누리집 화면이 바뀌었을 수 있습니다). "
                                   "경기도·시군 공고 가운데 나라일터에 함께 올라온 것은 그대로 모읍니다. "
                                   f"({type(fail).__name__} {str(fail)[:120]})")

    # ---------------- 공고명으로 먼저 가르기
    queued = {q["key"] for q in state["queue"]}
    seen = state["seen"]
    orgs = set(state["orgs"])
    for row in found:
        row["key"] = pkey(row)
        k = row["key"]
        it = by_key.get(k)
        if it and row.get("deadline") and it.get("deadline") != row["deadline"] and row["src"] != "nara":
            it["changes"] = (it.get("changes", []) + [{"at": iso_now(), "text": f"마감이 {_md(it['deadline'])}에서 {_md(row['deadline'])}로 바뀌었습니다"}])[-3:]
            it["deadline"] = row["deadline"]
        if k in seen or k in queued:
            continue
        new_rows += 1
        if rules.is_followup(row["title"]):
            if is_relevant_follow(rules, row, orgs):
                fid = uid(row)
                followups[fid] = {"id": fid, "title": row["title"], "org": row.get("org", ""),
                                  "posted": row.get("posted"), "url": row["url"], "src": SRC_LABEL[row["src"]]}
            seen[k] = {"s": "f", "d": tstr, "dl": row.get("deadline")}
            continue
        if rules.excluded(row["title"]):
            seen[k] = {"s": "k", "d": tstr, "dl": row.get("deadline")}
            continue
        if row.get("deadline") and row["deadline"] < tstr:
            seen[k] = {"s": "c", "d": tstr, "dl": row["deadline"]}
            continue
        pri = rules.priority(row["title"], row.get("org", ""), row.get("org_type") or guess_org_type(row.get("org", "")))
        if row["src"] in ("seoul", "gg") and pri:
            pri += 5
        if not pri:
            seen[k] = {"s": "k", "d": tstr, "dl": row.get("deadline")}
            continue
        row["pri"] = pri
        row["added"] = tstr
        state["queue"].append(row)
        queued.add(k)

    # ---------------- 낱말 검색으로 우선순위 올리기(정책브리핑은 본문까지 검색)
    last_search = state.get("last_search")
    need_search = nara is not None and (first_run or rescan or not last_search or
                                        (now_kst() - datetime.fromisoformat(last_search)).total_seconds() > 12 * 3600)
    if need_search and time.time() < scan_end:
        log("■ 낱말 검색으로 놓친 공고 찾기")
        qindex = {q["key"]: q for q in state["queue"]}
        extra = 0
        for term in SEARCH_TERMS + list(cfg.get("core_terms", []))[:6]:
            for page in (1, 2, 3):
                if time.time() > scan_end:
                    break
                try:
                    if nara.key == "korea":
                        rows = nara.list_page(page, keyword=term, since=since_full, until=tstr)
                    else:
                        rows = nara.list_page(page, keyword=term)
                except Exception as e:
                    log(f"  '{term}' 검색 실패: {type(e).__name__}")
                    break
                if not rows:
                    break
                for row in rows:
                    if row.get("posted") and row["posted"] < since_full:
                        continue
                    row["key"] = pkey(row)
                    k = row["key"]
                    if k in qindex:
                        qindex[k]["pri"] = max(qindex[k]["pri"], 80)
                        continue
                    if seen.get(k, {}).get("s") in ("m", "n", "f", "c", "e"):
                        continue
                    if rules.is_followup(row["title"]) or (row.get("deadline") and row["deadline"] < tstr):
                        continue
                    row["pri"] = 80
                    row["added"] = tstr
                    row["hit"] = term
                    seen.pop(k, None)
                    state["queue"].append(row)
                    qindex[k] = row
                    extra += 1
                if all(r.get("posted") and r["posted"] < since_full for r in rows):
                    break
        state["last_search"] = iso_now()
        log(f"  검색으로 더한 확인 대상 {extra}건")

    # ---------------- 상세·공고문 확인
    log("■ 공고 상세·공고문 확인")
    backends = {"seoul": Seoul(f), "gg": Gyeonggi(f)}
    if nara:
        backends[nara.key] = nara
    budget = {"checks": int(cfg["max_checks_per_run"]), "dl": int(cfg["max_downloads_per_run"]), "downloaded": 0}
    state["queue"].sort(key=lambda q: (-q.get("pri", 0), q.get("deadline") or "9999-12-31"))
    remaining, checked, new_items, doc_fail = [], 0, 0, 0
    cache_changed = False
    for q in state["queue"]:
        k = q["key"]
        if q.get("deadline") and q["deadline"] < tstr:
            seen[k] = {"s": "c", "d": tstr, "dl": q["deadline"]}
            continue
        if budget["checks"] <= 0 or time.time() > budget_end:
            remaining.append(q)
            continue
        cached = cache.get(k)
        be_key = q["src"] if q["src"] != "nara" else q.get("via")
        be = backends.get(be_key)
        det = None
        if cached and cached.get("det"):
            det = cached["det"]
        elif be is None:
            if q["src"] == "nara" and nara and nara.key != q.get("via"):
                # 나라일터 접속 경로가 바뀐 경우: 같은 공고를 지금 경로에서 찾아봅니다
                try:
                    hits = nara.list_page(1, keyword=q["title"][:40])
                    alt = next((h for h in hits if norm_key(h["title"]) == norm_key(q["title"])), None)
                except Exception:
                    alt = None
                if alt:
                    alt.update(key=k, pri=q.get("pri"), added=q.get("added"))
                    q, be = alt, nara
            if be is None:
                q["tries"] = q.get("tries", 0) + 1
                if q["tries"] < 48:
                    remaining.append(q)
                else:
                    seen[k] = {"s": "e", "d": tstr, "dl": q.get("deadline")}
                continue
        try:
            if det is None:
                budget["checks"] -= 1
                det = be.detail(q)
                cache.put(k, {"det": det, "files": [x["url"] for x in det.get("files", [])], "docs": None, "t": tstr})
                cache_changed = True
                cached = {"det": det, "docs": None}
            checked += 1
            notes = []
            res = classify(rules, det.get("title") or q["title"], det.get("grade", ""), det.get("body", ""))
            want_docs = q.get("pri", 0) >= 50 or res["level"] > 0 or bool(rules.qual_hits(det.get("body", "")))
            docs = []
            if want_docs and det.get("files"):
                if cached and cached.get("docs") is not None and cached.get("files") == [x["url"] for x in det["files"]]:
                    docs = [tuple(d) for d in cached["docs"]]
                else:
                    docs, complete = read_docs(f, det["files"], budget, notes)
                    if not complete and not docs:
                        q["retry"] = True
                        remaining.append(q)
                        continue
                    if complete and not docs and notes:
                        doc_fail += 1
                    cache.put(k, {"det": det, "files": [x["url"] for x in det["files"]], "docs": docs, "t": tstr})
                    cache_changed = True
                res = classify(rules, det.get("title") or q["title"], det.get("grade", ""), det.get("body", ""), docs)
            if notes:
                det = dict(det, notes=notes[:3])
            if res["level"] > 0:
                prev = by_key.get(k) or items.get(uid(q))
                it = make_item(q, det, res, rules, prev)
                if it.get("deadline") and it["deadline"] < tstr:
                    it["closed"] = True
                if not prev:
                    new_items += 1
                items[it["id"]] = it
                by_key[k] = it
                orgs.add(it["org"])
                seen[k] = {"s": "m", "d": tstr, "dl": it.get("deadline")}
                log(f"  ✔ [{res['level']}] {it['title'][:60]} | {it['org'][:24]} | {res['reason']}")
            else:
                prev = by_key.get(k) or items.get(uid(q))
                if prev:
                    items.pop(prev["id"], None)
                    by_key.pop(prev.get("key"), None)
                seen[k] = {"s": "n", "d": tstr, "dl": det.get("deadline") or q.get("deadline")}
        except SiteDown:
            remaining.append(q)
        except Exception as e:
            q["tries"] = q.get("tries", 0) + 1
            log(f"  ! {q['title'][:50]}: {type(e).__name__} {str(e)[:120]}")
            if q["tries"] < 3:
                remaining.append(q)
            else:
                seen[k] = {"s": "e", "d": tstr, "dl": q.get("deadline")}
    state["queue"] = remaining
    log(f"  확인 {checked}건, 공고문 내려받기 {budget['downloaded']}회, 새로 잡힌 공고 {new_items}건, 남은 확인 대상 {len(remaining)}건")
    if remaining:
        status.msg("info", f"확인할 공고가 {len(remaining)}건 남아 다음 실행들에서 이어서 확인합니다"
                           + (" (처음 실행이라 최근 공고를 한꺼번에 훑는 중입니다)." if first_run or rescan else "."))
    if doc_fail:
        status.msg("info", f"공고문을 글자로 읽지 못한 공고가 {doc_fail}건 있습니다(스캔 이미지 PDF 등). "
                           "이런 공고는 공고명·본문만으로 판별했습니다.")

    # ---------------- 정리: 묶기, 마감, 보관
    items = merge_dupes(items)
    run_started = datetime.fromtimestamp(t_start, now_kst().tzinfo).isoformat(timespec="seconds")
    new_items = sum(1 for it in items.values() if it["first_seen"] >= run_started)
    keep_closed = int(cfg["keep_closed_days"])
    cutoff_closed = (today - timedelta(days=keep_closed)).isoformat()
    to_archive = []
    for iid, it in list(items.items()):
        dl = it.get("deadline")
        it["closed"] = bool(dl and dl < tstr)
        if dl and dl < cutoff_closed:
            to_archive.append(it)
            del items[iid]
        elif not dl and (it.get("posted") or tstr) < (today - timedelta(days=60)).isoformat():
            to_archive.append(it)
            del items[iid]
    if to_archive:
        archive_items(to_archive)
    fcut = (today - timedelta(days=90)).isoformat()
    followups = {k: v for k, v in followups.items() if (v.get("posted") or tstr) >= fcut}

    # 상태 기록 정리
    old = (today - timedelta(days=backfill + 45)).isoformat()
    state["seen"] = {k: v for k, v in seen.items() if v.get("d", tstr) >= old or (v.get("dl") or "") >= tstr}
    state["orgs"] = sorted(o for o in orgs if o)[-400:]
    state["config_hash"] = cfg_hash
    state.pop("updated", None)
    retry_needed = trouble.finish(state)
    if json.dumps(state, ensure_ascii=False, sort_keys=True) != json.dumps(read_json(STATE, {}), ensure_ascii=False, sort_keys=True):
        write_json(STATE, state, compact_out=True)
    keep_keys = {it["key"] for it in items.values()} | {q["key"] for q in state["queue"]} | {
        k for k, v in state["seen"].items() if (v.get("dl") or "9999") >= tstr}
    removed = cache.prune(keep_keys)
    if removed:
        cache_changed = True

    out_items = sorted(items.values(), key=lambda x: (x.get("posted") or "", x["first_seen"]), reverse=True)
    followups_out = sorted(followups.values(), key=lambda x: x.get("posted") or "", reverse=True)
    body_hash = sha1(json.dumps({"i": out_items, "f": followups_out}, ensure_ascii=False, sort_keys=True))
    prev_meta = jobs.get("meta") or {}
    changed = body_hash != prev_meta.get("hash")
    saved_at = iso_now() if changed or not prev_meta.get("saved_at") else prev_meta["saved_at"]
    meta = {
        "saved_at": saved_at,
        "hash": body_hash,
        "site_title": cfg.get("site_title"),
        "watch_orgs": cfg.get("watch_orgs", []),
        "core_terms": cfg.get("core_terms", []),
        "related_terms": cfg.get("related_terms", []),
        "exclude_title_words": cfg.get("exclude_title_words", []),
        "sources": [k for k, v in cfg["sources"].items() if v],
        "default_types": DEFAULT_VISIBLE_TYPES,
        "backfill_days": backfill,
        "archive_years": sorted((f[:-5] for f in os.listdir(ARCHIVE) if re.match(r"^\d{4}\.json$", f)),
                                reverse=True) if os.path.isdir(ARCHIVE) else [],
        "repo": os.environ.get("GITHUB_REPOSITORY", ""),
        "branch": os.environ.get("GITHUB_REF_NAME", "main"),
    }
    new_doc = {"meta": meta, "items": out_items, "followups": followups_out}
    if changed or json.dumps(prev_meta, sort_keys=True, ensure_ascii=False) != json.dumps(meta, sort_keys=True, ensure_ascii=False):
        write_json(JOBS, new_doc)
        write_feed(cfg, out_items, saved_at)
    elif not os.path.exists(FEED):
        write_feed(cfg, out_items, saved_at)
    ok_sources = [k for k, v in status.d["sources"].items() if v.get("ok")]
    status.save({"queue_left": len(state["queue"]), "checked": checked, "downloaded": budget["downloaded"],
                 "new_items": new_items, "new_rows": new_rows, "requests": f.count,
                 "duration_sec": round(time.time() - t_start), "first_run": first_run,
                 "rescan": rescan, "items": len(out_items),
                 "retry_run": trouble.retry_run, "retry_scheduled": retry_needed,
                 "net_fail": dict(trouble.streak)})
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as fp:
            fp.write(f"cache_changed={'true' if cache_changed else 'false'}\n")
            fp.write(f"retry_needed={'true' if retry_needed else 'false'}\n")
    log(f"\n완료: 공고 {len(out_items)}건(새 {new_items}건), 요청 {f.count}회, {round(time.time() - t_start)}초")
    if retry_needed:
        log("접속이 안 된 곳이 있어, 몇 분 뒤 새 GitHub 서버에서 한 번 더 수집하도록 알립니다.")
    if any(m["level"] == "error" for m in status.d["messages"]):
        return 1
    if not ok_sources and not trouble.any_fail:
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        try:
            st = Status("수집")
            st.msg("error", "수집기가 예상하지 못한 문제로 멈췄습니다. Actions 로그의 '공고 수집' 단계를 Claude에게 보여 주세요.")
            st.save()
        except Exception:
            pass
        sys.exit(1)
