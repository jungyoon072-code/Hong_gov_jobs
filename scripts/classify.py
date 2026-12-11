"""심리 계열 전공자가 지원할 만한 공고인지 가려내는 규칙.

등급
  1  심리 직무        공고명·채용직급·공고 본문에 심리 직무가 바로 적혀 있음
  2  공고문에 근거    첨부 공고문(자격요건·직무)에 심리학·심리 직무가 나옴
  3  관련 가능        상담·정신건강·피해자 지원 등 가까운 분야 (심리학 언급은 확인 못 함)
  0  해당 없음
"""
import re

from common import clean, compact, compact_map, one_line

# ---------------------------------------------------------------- 낱말 목록(기본값; config.json 으로 더할 수 있음)

# '심리' 뒤에 이런 말이 붙으면 심리 직무로 봅니다. ('심리적', '인성·심리검사', 재판의 '심리' 는 제외)
_CORE_PREFIX = ("임상|상담|범죄|발달|산업|조직|인지|사회|교육|법정|수사|중독|재난|아동|청소년|"
                "피해자|노인|가족|학교|위기|특수|이상|성격|예술|놀이|미술")
_CORE_SUFFIX = ("학|상담|치료|평가|분석|지원|재활|연구|사(?![건항실안무])|전문|정서|방역|회복|분야|직(?!원)|"
                "업무|담당|요원|관련|극|부검|검사사|학자|서비스|프로그램|교육|진단|안정")
CORE_RX = re.compile(rf"(?:{_CORE_PREFIX})?심리(?:{_CORE_SUFFIX})")

CORE_LITERALS = [
    "정신건강임상심리사", "정신건강전문요원", "청소년상담사", "전문상담교사", "전문상담사", "상담심리사",
    "놀이치료", "미술치료", "인지행동치료", "범죄분석", "프로파일러", "프로파일링", "진술분석",
    "진술조력인", "행동분석", "위기협상", "심리부검", "범죄심리", "임상심리", "상담심리",
]

RELATED_LITERALS = [
    "상담사", "상담원", "상담전문", "상담관", "상담직", "상담업무", "상담분야", "상담센터", "상담복지",
    "청소년상담", "가족상담", "위기상담", "학교상담", "정신건강", "자살예방", "생명존중", "중독",
    "트라우마", "위기개입", "치료감호", "법무병원", "보호관찰", "소년원", "소년분류", "피해자",
    "범죄예방", "아동보호", "아동학대", "학대피해", "가정폭력", "성폭력", "성매매", "스토킹",
    "교제폭력", "학교폭력", "인권조사", "성희롱", "해바라기센터", "치매안심", "발달재활", "행동치료",
    "위클래스", "위센터", "wee클래스", "wee센터", "마음건강", "정서지원", "드림스타트", "청소년안전망",
    "교정심리", "심리치료과",
]

# '상담' 앞에 이런 말이 오면 심리 상담이 아닙니다
_NOT_COUNSEL = ("민원", "전화", "세무", "법률", "노무", "창업", "금융", "부동산", "고객", "관광", "통역",
                "취업", "채용", "입시", "진학", "기술", "보험", "소비자", "투자", "수출", "무역", "세무")

# '심리'가 이런 말과 가까이 붙으면 자격요건 근거로 봅니다
QUAL_WORDS = ("학위", "전공", "학과", "학사", "석사", "박사", "졸업", "관련분야", "관련학과", "자격",
              "응시요건", "우대", "경력", "취득", "학문")

# '심리' 근처에 이런 말이 있으면 심리 직무·자격과 상관없는 쓰임(선발 절차의 인성검사, 재판의 심리 등)
_PSY_NOISE = ("인성", "적성", "인적성", "심판", "재판", "기일", "절차", "불속행", "사건심리", "소송",
              "청구", "행정심", "조세심")

# 공고명에 이런 말이 있으면 새 공고가 아니라 합격자·일정 같은 뒤따르는 공고입니다
FOLLOW_RX = re.compile(
    r"(합격자|합격\s*발표|최종\s*합격|추가\s*합격|합격\s*취소|서류\s*전형\s*결과|"
    r"면접\s*(시험\s*)?(일정|계획|안내|장소|실시|대상|결과)|시험\s*장소|필기\s*시험\s*(장소|일정|결과)|"
    r"성적\s*(사전\s*)?공개|이의\s*신청|결과\s*(공고|알림|발표|안내)|채용\s*취소|시험\s*(연기|취소)|"
    r"응시\s*현황|경쟁률|임용\s*포기|등록\s*안내|합격\s*통지)")

# 공고명만 보고도 심리 쪽과 거리가 먼 일(본문·공고문을 열어 보지 않음)
_FAR_RX = re.compile(
    r"(환경미화|미화원|청소|조리|배식|급식|시설관리|시설물|경비|당직|운전원|운전직|운전|집배|소포|배달|"
    r"주차|방호|청원경찰|검침|산불|녹색순찰|숲해설|매표|주방|세탁|간호조무|요양보호|사서|도서관|수영|"
    r"시간강사|방과후|돌봄|원어민|통역|번역|측량|토목|건축|전기|기계|정비|운항|선원|항해|영양사|"
    r"위생|방제|축산|농업|어업|산림|조경|공원|녹지|도로|하천|상하수|수도|가스|소방차|구급|"
    r"체육|스포츠|조교|강사|학예|발굴|문화해설|해설사|안전요원|감시원|단속원|지도단속|모니터링요원|"
    r"홍보|디자인|영상|사진|촬영|전산|정보보호|정보화|개발자|프로그래머|회계|세무|감사|법무사|변호사|"
    r"의사|약사|치과|한의|수의|간호사|방사선|임상병리|물리치료|작업치료|치위생|응급구조)")

GOV_HINT_RX = re.compile(r"(임기제|공무원|경력경쟁|공개경쟁|경채|별정직|시간선택제|개방형|공모직위|연구관|"
                         r"연구사|군무원|전문경력관|임용시험|채용시험|의료기술|보건직|사회복지직)")

# ---------------------------------------------------------------- 고용형태

TYPE_ORDER = ["임기제", "시간선택제", "일반직", "별정직", "개방형·공모", "군무원", "특정직",
              "공무원(구분 미상)", "공무직·기간제", "교원", "공공기관", "교육청", "전입·파견", "기타"]
# 사이트를 열었을 때 처음부터 켜져 있는 고용형태(공무원 공고 + 공무직·기간제·공공기관·교육청).
# 교원·전입·파견·기타는 꺼 둡니다. RSS 에도 이 고용형태만 실립니다.
DEFAULT_VISIBLE_TYPES = ["임기제", "시간선택제", "일반직", "별정직", "개방형·공모", "군무원", "특정직",
                         "공무원(구분 미상)", "공무직·기간제", "공공기관", "교육청"]


def employment_types(title, grade="", org_type="", method="", board="", org=""):
    t = compact(f"{title} {grade or ''}")
    tags = []
    if "임기제" in t:
        tags.append("임기제")
    if "시간선택제" in t:
        tags.append("시간선택제")
    if re.search(r"일반직|연구사|연구관|연구직|전문경력관|의료기술|보건직|사회복지직|교정직|보호직|간호직|"
                 r"지도사|지도관|행정직|공업직|시설직|전산직", t):
        tags.append("일반직")
    if "별정직" in t:
        tags.append("별정직")
    if re.search(r"개방형|공모직위", t):
        tags.append("개방형·공모")
    if "군무원" in t:
        tags.append("군무원")
    if re.search(r"경찰공무원|소방공무원|경찰관|순경|경장|경위|소방사|소방교|소방장|해양경찰공무원|"
                 r"경찰행정|경찰특채|소방특채|경찰경력|경력경쟁채용경찰|경찰청경력", t) or (
            re.search(r"^(경찰청|해양경찰청|소방청)", compact(org)) and re.search(r"경력경쟁|경채|특채|경력채용", t)
            and "일반직" not in tags and "임기제" not in tags):
        tags.append("특정직")
    if not tags and re.search(r"경력경쟁|공개경쟁|경채|공채|신규임용", t):
        tags.append("일반직")
    gov = bool(tags)
    if re.search(r"교사|교원|교육공무원", t) and not gov:
        tags.append("교원")
    if not gov and (re.search(r"공무직|기간제|계약직|무기계약|근로자|노동자|대체인력|청원경찰|위촉|단시간|"
                              r"인턴|아르바이트|촉탁|자체직원|대학회계|직원채용|직원모집|사원", t)
                    or method in ("공무직", "기간제")):
        tags.append("공무직·기간제")
    if re.search(r"전입|전출|파견근무|인사교류|희망자모집|공무원대상|현직공무원|전보|겸임", t):
        tags.append("전입·파견")
    if org_type == "공공" or board == "공공기관" or (method == "기타" and not gov):
        tags.append("공공기관")
    if org_type == "교육" and not gov and "교원" not in tags:
        tags.append("교육청")
    if not gov and not any(x in tags for x in ("공무직·기간제", "공공기관", "교육청", "교원")):
        if org_type in ("국가", "지자체") or method == "공무원" or re.search(r"공무원|임용시험|채용시험", t):
            tags.append("공무원(구분 미상)")
        elif "전입·파견" not in tags:
            tags.append("기타")
    return [x for x in TYPE_ORDER if x in tags]


def guess_org_type(org):
    """정책브리핑 경유 공고처럼 기관 구분이 없을 때 기관 이름으로 짐작합니다."""
    o = one_line(org)
    if not o:
        return ""
    if re.search(r"교육청|교육지원청|초등학교|중학교|고등학교|유치원|특수학교", o):
        return "교육"
    head = o.split(" ")[0]
    if re.search(r"^\((재|사|주)\)|주식회사|공단$|공사$|재단$|진흥원$|진흥회$|개발원$|평가원$|정보원$|연구원$|"
                 r"의료원$|협회$|기술원$|공제회$|^한국", head):
        return "공공"
    if re.search(r"(특별시|광역시|특별자치시|특별자치도|통합특별시|도)$", head):
        return "지자체"
    return "국가"


_GRADE_RX = re.compile(
    r"((?:일반|전문|한시|시간선택제\s*|지방\s*)?임기제(?:\s*공무원)?\s*\(?\s*(?:[가-마]\s*급|\d\s*급(?:\s*상당)?|\d+\s*호)"
    r"|(?:[가-마]|\d)\s*급\s*(?:상당)?|\d+\s*호|연구관|연구사|전문경력관\s*[가-다]\s*군|[가-다]\s*군)")


def grade_hint(title, grade=""):
    """채용 등급(라급, 7급 상당, 7호, 연구사…)을 짧게 뽑습니다."""
    src = f"{grade or ''} {title or ''}"
    found = []
    for m in _GRADE_RX.finditer(src):
        g = re.sub(r"\s+", "", m.group(1)).replace("(", "").replace("공무원", "")
        g = re.sub(r"(임기제)([가-마]급|\d급|\d+호)", r"\1 \2", g)
        g = re.sub(r"(\d급)상당", r"\1 상당", g)
        if g and g not in found and not any(g in x for x in found):
            found.append(g)
    return found[:3]


# ---------------------------------------------------------------- 분야

FIELDS = [
    ("범죄·수사", r"범죄|수사|진술|프로파일|행동분석|경찰|검찰|수사청|공소청|과학수사|위기협상"),
    ("교정·보호", r"교정|교도소|구치소|보호관찰|소년원|소년분류|치료감호|법무병원|소년보호|보호직|갱생"),
    ("임상·정신건강", r"임상|정신건강|중독|자살|치매|병원|의료|트라우마|마음건강|심리치료|재활"),
    ("상담", r"상담|위클래스|wee|위센터"),
    ("피해자·인권", r"피해자|인권|성폭력|가정폭력|스토킹|교제폭력|성희롱|해바라기|성매매|학대피해"),
    ("아동·청소년", r"아동|청소년|학대|드림스타트|보육|학교폭력|소년|학교"),
    ("연구", r"연구관|연구사|연구원|연구직|연구소|연구위원|연구관리"),
    ("군·병무", r"군무원|국군|국방|병무|육군|해군|공군|해병|병영"),
]


def fields_of(text):
    t = re.sub(r"민원상담|상담전화|상담문의|문의및상담|전화상담", "", compact(text))
    return [name for name, rx in FIELDS if re.search(rx, t)]


# ---------------------------------------------------------------- 지역

_PROV = [
    ("서울특별시", "서울"), ("경기도", "경기"), ("인천광역시", "인천"), ("세종특별자치시", "세종"),
    ("부산광역시", "부산"), ("대구광역시", "대구"), ("광주광역시", "광주"), ("대전광역시", "대전"),
    ("울산광역시", "울산"), ("강원특별자치도", "강원"), ("강원도", "강원"), ("충청북도", "충북"),
    ("충청남도", "충남"), ("전북특별자치도", "전북"), ("전라북도", "전북"), ("전라남도", "전남"),
    ("경상북도", "경북"), ("경상남도", "경남"), ("제주특별자치도", "제주"),
]
_GG_CITIES = ["수원", "성남", "고양", "용인", "부천", "안산", "안양", "남양주", "화성", "평택", "의정부",
              "시흥", "파주", "김포", "광명", "군포", "하남", "오산", "이천", "안성", "의왕", "양주", "구리",
              "포천", "여주", "동두천", "과천", "가평", "양평", "연천", "경기"]
_OTHER_CITIES = ["부산", "대구", "광주", "대전", "울산", "세종", "제주", "서귀포", "춘천", "원주", "강릉",
                 "속초", "청주", "충주", "제천", "천안", "공주", "아산", "서산", "논산", "홍성", "전주",
                 "익산", "군산", "정읍", "남원", "목포", "여수", "순천", "나주", "광양", "포항", "경주",
                 "안동", "구미", "김천", "영주", "상주", "창원", "진주", "김해", "통영", "거제", "양산",
                 "밀양", "사천", "강원", "충북", "충남", "전북", "전남", "경북", "경남", "영남", "호남"]
# 본부만 적힌 중앙기관의 근무지(하위 기관 이름이 붙으면 쓰지 않음)
HQ = {
    "대검찰청": "서울", "경찰청": "서울", "법무부": "경기", "국가인권위원회": "서울", "국민권익위원회": "세종",
    "보건복지부": "세종", "교육부": "세종", "성평등가족부": "서울", "여성가족부": "서울", "국방부": "서울",
    "병무청": "대전", "인사혁신처": "세종", "행정안전부": "세종", "고용노동부": "세종", "해양경찰청": "인천",
    "질병관리청": "충북", "식품의약품안전처": "충북", "통일부": "서울", "외교부": "서울", "법제처": "세종",
    "국무조정실": "세종", "국가보훈부": "세종", "소방청": "세종", "문화체육관광부": "세종",
    "과학기술정보통신부": "세종", "기획재정부": "세종", "기획예산처": "세종", "재정경제부": "세종",
    "환경부": "세종", "기후에너지환경부": "세종", "국토교통부": "세종", "농림축산식품부": "세종",
    "해양수산부": "부산", "중소벤처기업부": "세종", "산업통상자원부": "세종", "산업통상부": "세종",
    "대법원": "서울", "헌법재판소": "서울", "감사원": "서울", "공정거래위원회": "세종",
    "개인정보보호위원회": "서울", "방송미디어통신위원회": "경기", "국가데이터처": "대전",
}


def region_of(region_text="", org="", hint=None):
    """('서울'·'경기'·'인천'·'그 외'·'전국' 목록, 보여 줄 글자)"""
    regs, label = [], []
    if region_text:
        for part in re.split(r"\s*[,，/]\s*", one_line(region_text)):
            if not part:
                continue
            if "전국" in part:
                regs.append("전국")
                label.append("전국")
                continue
            code = None
            for full, short in _PROV:
                if part.startswith(full):
                    code = short
                    break
            if not code:
                head = part.split(" ")[0]
                m = re.match(r"(.+?)(특별시|광역시|특별자치시|특별자치도|통합특별시|도)$", head)
                code = m.group(1)[:4] if m else None
            if code:
                regs.append(code)
                label.append(part)
    if not regs and org:
        o = one_line(org)
        for full, short in _PROV:
            if o.startswith(full):
                regs.append(short)
                break
        if not regs:
            head = o.split(" ")[0]
            m = re.match(r"(.+?)(특별시|광역시|특별자치시|특별자치도|통합특별시)$", head)
            if m:
                regs.append(m.group(1)[:4])
        if not regs:
            for tok in reversed(o.split(" ")):
                if "서울" in tok:
                    regs.append("서울")
                elif "인천" in tok:
                    regs.append("인천")
                elif any(c in tok for c in _GG_CITIES):
                    regs.append("경기")
                elif any(c in tok for c in _OTHER_CITIES):
                    regs.append("그 외")
                if regs:
                    break
        if not regs and o in HQ:
            regs.append(HQ[o])
    if not regs and hint:
        regs.append(hint)
    codes = []
    for r in regs:
        c = r if r in ("서울", "경기", "인천", "전국") else "그 외"
        if c not in codes:
            codes.append(c)
    text = ", ".join(dict.fromkeys(label)) if label else ""
    return codes, text


# ---------------------------------------------------------------- 낱말 찾기

def _literal_rx(words):
    ws = sorted({compact(w) for w in words if compact(w)}, key=len, reverse=True)
    if not ws:
        return None
    return re.compile("|".join(re.escape(w) for w in ws))


class Rules:
    def __init__(self, cfg=None):
        cfg = cfg or {}
        self.core_lit = _literal_rx(CORE_LITERALS + list(cfg.get("core_terms", [])))
        self.related_lit = _literal_rx(RELATED_LITERALS + list(cfg.get("related_terms", [])))
        self.exclude = [compact(w) for w in cfg.get("exclude_title_words", []) if compact(w)]
        self.watch = [one_line(w) for w in cfg.get("watch_orgs", []) if one_line(w)]

    # -------------------------------------------- 공고명만 보고 정하는 순서
    def is_followup(self, title):
        return bool(FOLLOW_RX.search(title or ""))

    def excluded(self, title):
        t = compact(title)
        return next((w for w in self.exclude if w in t), None)

    def watched(self, org):
        o = one_line(org)
        for w in self.watch:
            if w.startswith("="):
                if o == w[1:]:
                    return w[1:]
            elif w in o:
                return w
        return None

    def priority(self, title, org="", org_type=""):
        """0이면 열어 보지 않음. 50 이상이면 첨부 공고문까지 내려받아 확인."""
        core = self.core_hits(title)
        rel = self.related_hits(title)
        if core:
            return 100
        p = 0
        if rel:
            p = 75
        gov = bool(GOV_HINT_RX.search(compact(title)))
        if gov:
            p = max(p, 60)
        if self.watched(org):
            p = max(p, 55) + 10
        if p == 0:
            if org_type == "교육":
                return 0
            if _FAR_RX.search(compact(title)):
                return 0
            p = 30
        elif not core and not rel and _FAR_RX.search(compact(title)) and not self.watched(org):
            p = min(p, 40)
        return p

    # -------------------------------------------- 낱말 찾기
    def core_hits(self, text):
        c, _ = compact_map(text or "")
        return [(m.start(), m.end(), m.group(0)) for m in self._core_iter(c)]

    def _core_iter(self, c):
        spans = []
        for m in CORE_RX.finditer(c):
            if any(n in c[max(0, m.start() - 6):m.end() + 4] for n in ("인성", "적성", "심판", "재판")):
                continue
            spans.append(m)
        if self.core_lit:
            spans.extend(self.core_lit.finditer(c))
        spans.sort(key=lambda m: (m.start(), -m.end()))
        out, last = [], -1
        for m in spans:
            if m.start() < last:
                continue
            out.append(m)
            last = m.end()
        return out

    def related_hits(self, text):
        if not self.related_lit:
            return []
        c, _ = compact_map(text or "")
        out = []
        for m in self.related_lit.finditer(c):
            w = m.group(0)
            if w.startswith("상담"):
                before = c[max(0, m.start() - 4):m.start()]
                if any(before.endswith(x) for x in _NOT_COUNSEL):
                    continue
                if c[m.end():m.end() + 2] in ("문의", "전화"):
                    continue
            out.append((m.start(), m.end(), w))
        return out

    def qual_hits(self, text):
        """'심리학 석사', '심리 관련 학과' 처럼 자격요건으로 쓰인 자리."""
        c, _ = compact_map(text or "")
        out = []
        for m in re.finditer("심리", c):
            s, e = m.start(), m.end()
            near = c[max(0, s - 10):e + 10]
            if c[e:e + 1] == "적" or any(n in near for n in _PSY_NOISE):
                continue
            win = c[max(0, s - 40):e + 45]
            if c[e:e + 1] == "학" or any(q in win for q in QUAL_WORDS):
                end = e + (1 if c[e:e + 1] == "학" else 0)
                out.append((s, end, c[s:end + 2]))
        return out


def _snippet(text, cspan, idx, width=70):
    """띄어쓰기를 뺀 글자열 위치(cspan)를 원문 위치로 바꿔 앞뒤 문맥을 잘라 옵니다."""
    cs, ce = cspan
    if not idx or cs >= len(idx):
        return ""
    a = idx[cs]
    b = idx[min(ce, len(idx)) - 1] + 1
    lo = max(0, a - width)
    hi = min(len(text), b + width)
    nl = text.rfind("\n", lo, a)
    if nl != -1 and a - nl > 12:
        lo = nl + 1
    nr = text.find("\n", b, hi)
    if nr != -1 and nr - b > 12:
        hi = nr
    s = one_line(text[lo:hi])
    if lo > 0:
        s = "…" + s
    if hi < len(text):
        s = s + "…"
    return s


def _pretty(term):
    return term


def classify(rules, title, grade="", body="", docs=None):
    """docs: [(파일이름, 글자)] — 내려받은 공고문들"""
    docs = docs or []
    head = f"{title or ''}\n{grade or ''}"
    terms, evidence = [], []
    level = 0
    reason = ""

    def add_terms(hits):
        for _, _, w in hits:
            if w not in terms:
                terms.append(w)

    # 1) 공고명·채용직급
    for where, txt in (("공고명", title), ("채용직급", grade)):
        h = rules.core_hits(txt)
        if h:
            add_terms(h)
            level = 1
            reason = reason or f"{where}에 심리 직무"
    # 2) 공고 본문(나라일터·서울시·경기도 누리집에 적힌 글)
    body = clean(body)
    if body:
        c, idx = compact_map(body)
        h = rules.core_hits(body)
        spots = []
        if h:
            add_terms(h)
            if level != 1:
                level, reason = 1, "공고 본문에 심리 직무"
            for s, e, w in h:
                if len(spots) >= 2:
                    break
                if any(abs(s - x) < 110 for x in spots):
                    continue
                spots.append(s)
                evidence.append({"where": "본문", "text": _snippet(body, (s, e), idx)})
        q = rules.qual_hits(body)
        if q and level == 0:
            level, reason = 2, "공고 본문 자격요건에 심리학"
        for s, e, w in q[:2]:
            if any(abs(s - x) < 110 for x in spots):
                continue
            spots.append(s)
            evidence.append({"where": "본문", "text": _snippet(body, (s, e), idx)})
    # 3) 첨부 공고문
    for name, txt in docs:
        if not txt:
            continue
        c, idx = compact_map(txt)
        q = rules.qual_hits(txt)
        h = rules.core_hits(txt)
        label = "공고문" if not name else f"공고문 「{name}」"
        picked, spots = 0, []

        def near(pos):
            return any(abs(pos - x) < 110 for x in spots)

        for s, e, w in q:
            if picked >= 2:
                break
            if near(s):
                continue
            spots.append(s)
            evidence.append({"where": label, "text": _snippet(txt, (s, e), idx), "kind": "자격"})
            picked += 1
        seen_w = set()
        for s, e, w in h:
            if picked >= 4:
                break
            if w in seen_w or near(s):
                continue
            seen_w.add(w)
            spots.append(s)
            evidence.append({"where": label, "text": _snippet(txt, (s, e), idx)})
            picked += 1
        if q or h:
            add_terms(h)
            if q and "심리학" not in terms:
                terms.append("심리학")
            if level == 0 or level == 3:
                level = 2
                reason = "공고문 자격요건에 심리학" if q else "공고문에 심리 직무"
    # 4) 가까운 분야(공고명·채용직급·본문에서만; 첨부의 결격사유 문구는 세지 않음)
    if level == 0:
        rel = rules.related_hits(head) + rules.related_hits(body)
        if rel:
            add_terms(rel)
            level, reason = 3, "가까운 분야(상담·정신건강 등)"
            if body:
                c, idx = compact_map(body)
                for s, e, w in rules.related_hits(body)[:1]:
                    evidence.append({"where": "본문", "text": _snippet(body, (s, e), idx)})
    # 근거 문장 정리(같은 문장 반복 빼기)
    uniq, keys = [], []
    for ev in evidence:
        k = compact(ev["text"])
        if not k or any(k in x or x in k for x in keys):
            continue
        keys.append(k)
        uniq.append(ev)
    return {"level": level, "reason": reason, "terms": terms[:8], "evidence": uniq[:5]}
