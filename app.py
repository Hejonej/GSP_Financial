# -----------------------------
# PwC 뉴스 분석기 (완성본)
# Code(보완) 전체 업데이트
# -----------------------------
import os
import re
import json
import io
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse, urlunparse

import streamlit as st

# 선택: 본문 스크랩 (환경에 따라 설치 필요)
try:
    import requests
    from bs4 import BeautifulSoup
    USE_BODY_SCRAPE = True
except Exception:
    USE_BODY_SCRAPE = False

# 타임존
KST = timezone(timedelta(hours=9))

# -----------------------------
# 외부 모듈 불러오기 (없으면 Fallback)
# -----------------------------
try:
    from news_ai import (
        collect_news,
        filter_valid_press,
        filter_excluded_keywords,
        filter_excluded_news,
        group_and_select_news,
        evaluate_importance,
    )
    NEWS_AI_AVAILABLE = True
except Exception:
    NEWS_AI_AVAILABLE = False

try:
    from config import (
        COMPANY_CATEGORIES,
        COMPANY_KEYWORD_MAP,
        TRUSTED_PRESS_ALIASES,
        ADDITIONAL_PRESS_ALIASES,
        SYSTEM_PROMPT_1,
        SYSTEM_PROMPT_2,
        get_system_prompt_3,
        SYSTEM_PROMPT_3_BASE,
        MAX_ARTICLES_BY_COMPANY,
        DEFAULT_MAX_ARTICLES,
        NO_LIMIT,
        EXCLUDED_KEYWORDS,
        EXCLUSION_CRITERIA,
        DUPLICATE_HANDLING,
        SELECTION_CRITERIA,
        GPT_MODELS,
        DEFAULT_GPT_MODEL,
        RELAXED_EXCLUSION_CRITERIA,
        RELAXED_DUPLICATE_HANDLING,
        RELAXED_SELECTION_CRITERIA,
    )
    CONFIG_AVAILABLE = True
except Exception:
    # ---- 최소 Fallback ----
    COMPANY_CATEGORIES = {
        "Financial": {
            "금융지주": ["KB금융", "신한금융", "우리금융", "하나금융", "NH금융"],
            "비지주금융그룹": ["삼성(금융)", "한화(금융)", "현대차(금융)", "기타"],
            "핀테크": ["카카오뱅크", "케이뱅크", "토스뱅크", "카카오페이", "토스", "트래블월렛"]
        }
    }
    COMPANY_KEYWORD_MAP = {}  # 업로드로 덮어씁니다
    TRUSTED_PRESS_ALIASES = {}  # 업로드로 덮어씁니다
    ADDITIONAL_PRESS_ALIASES = {}

    SYSTEM_PROMPT_1 = "1단계 제외 판단 시스템 프롬프트(기본)"
    SYSTEM_PROMPT_2 = "2단계 그룹핑 시스템 프롬프트(기본)"
    SYSTEM_PROMPT_3_BASE = "3단계 중요도 평가 템플릿 (최대 {max_articles}건)"
    def get_system_prompt_3(company: str) -> str:
        return SYSTEM_PROMPT_3_BASE.format(max_articles=3)

    MAX_ARTICLES_BY_COMPANY = {}
    DEFAULT_MAX_ARTICLES = 3
    NO_LIMIT = -1

    EXCLUDED_KEYWORDS = ["MOU", "출시", "프로모션", "특별대출", "채무감면", "유동성 지원",
                         "목표가", "투자의견", "리포트", "애널리스트", "주가", "워크숍", "시상"]
    EXCLUSION_CRITERIA = "기본 제외 기준"
    DUPLICATE_HANDLING = "기본 중복 처리 기준"
    SELECTION_CRITERIA = "기본 선택 기준"
    GPT_MODELS = {"gpt-4o": "균형형", "gpt-4.1": "정확도"}
    DEFAULT_GPT_MODEL = "gpt-4.1"

    RELAXED_EXCLUSION_CRITERIA = "완화 제외 기준"
    RELAXED_DUPLICATE_HANDLING = "완화 그룹핑 기준"
    RELAXED_SELECTION_CRITERIA = "완화 선택 기준"
    CONFIG_AVAILABLE = False

# -----------------------------
# 유틸
# -----------------------------
def to_kst(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=KST)
    return dt.astimezone(KST)

def normalize_url(url: str) -> str:
    try:
        p = urlparse(url)
        # Google RSS 중계 → 원문으로
        if "news.google.com" in p.netloc and "url=" in url:
            # 구글 RSS는 보통 파라미터에 원문이 들어있는데, 여기서는 단순화
            return url
        # UTM 등 트래킹 파라미터 제거
        clean = p._replace(query="")
        return urlunparse(clean)
    except Exception:
        return url

def clean_title(title: str) -> str:
    if not title:
        return ""
    t = re.sub(r'^\s*\[.*?\]\s*', '', title).strip()
    t = re.sub(r'\s*-\s*조선비즈\s*-\s*Chosun\s*[Bb]iz\s*$', '', t, flags=re.IGNORECASE)
    t = re.sub(r'\s*-\s*fnnews\.com\s*$', '', t, flags=re.IGNORECASE)
    # 일반 패턴 제거
    t = re.sub(r"\s*-\s*[가-힣A-Za-z0-9\s\|\.\,]+$", "", t).strip()
    return t

def format_date_for_badge(date_str: str) -> str:
    # UI 뱃지용 MM/DD
    if not date_str:
        return "날짜 정보 없음"
    # 시도 1: YYYY-MM-DD
    for fmt in ["%Y-%m-%d", "%a, %d %b %Y %H:%M:%S %Z", "%a, %d %b %Y %H:%M:%S GMT"]:
        try:
            d = datetime.strptime(date_str, fmt)
            d = d if d.tzinfo else d.replace(tzinfo=timezone.utc)
            d = d.astimezone(KST)
            return d.strftime("%m/%d")
        except Exception:
            pass
    return date_str

def get_max_articles_for_company(company: str) -> int:
    if company in MAX_ARTICLES_BY_COMPANY:
        return MAX_ARTICLES_BY_COMPANY[company]
    return DEFAULT_MAX_ARTICLES

# Dealsite 날짜보정: -1일 보정 대상
DELAYED_DOMAINS = {"dealsite.co.kr", "dealsitetv.com", "news.dealsitetv.com"}

def should_offset_domain(url: str) -> bool:
    try:
        host = urlparse(url).netloc
        return any(host.endswith(d) for d in DELAYED_DOMAINS)
    except Exception:
        return False

# 본문 스크랩 & 키워드 카운트
def fetch_text_and_count(url: str, keywords: list[str]) -> int:
    if not USE_BODY_SCRAPE:
        return 0
    try:
        res = requests.get(url, timeout=8)
        if res.status_code >= 400:
            return 0
        soup = BeautifulSoup(res.text, "html.parser")
        for tag in soup(["script", "style", "noscript", "header", "footer", "aside"]):
            tag.extract()
        text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
        cnt = 0
        for kw in set(keywords):
            if not kw: 
                continue
            # 한글/영문/기호 섞임 보정
            cnt += len(re.findall(re.escape(kw), text, flags=re.IGNORECASE))
        return cnt
    except Exception:
        return 0

# -----------------------------
# 엑셀 업로드 → 룰 동기화/학습
# -----------------------------
def parse_press_whitelist_from_sheet(df_press):
    """
    '언론사' 시트: '추가 필요' 목록을 기본 화이트리스트에 편입
    """
    trusted = {}
    # 기본 As-Is는 이미 config에 있을 수 있으므로 그대로 유지하고,
    # '추가 필요' 행을 읽어 도메인 매핑을 추가한다.
    for _, row in df_press.iterrows():
        name = str(row.get("언론사 이름", "")).strip()
        domain = str(row.get("Domain", "")).strip()
        if not name:
            continue
        aliases = [name]
        # 도메인/브랜드 약칭 분리
        for token in re.split(r"[\/\s,]+", domain):
            t = token.strip().strip("()")
            if t:
                aliases.append(t)
        aliases = sorted(set([a for a in aliases if a]))
        if aliases:
            trusted[name] = aliases
    return trusted

def parse_keyword_map_from_sheet(df_kw):
    """
    'Keyword' 시트: 회사별 As-Is/To-be Added를 합쳐서 키워드 맵 생성
    """
    company_kw = {}
    current_company = None
    # 엑셀 구조상, ‘기업’ 열이 명시된 행 이후로 키워드가 개행 형태로 나올 수 있음
    for _, row in df_kw.iterrows():
        company = str(row.get("기업", "")).strip()
        asis = str(row.get("As-Is", "")).strip()
        tobe = str(row.get("To-be Added", "")).strip()
        if company:
            current_company = company
            company_kw.setdefault(current_company, [])
        if not current_company:
            continue
        def split_kw(s):
            # 쉼표/개행/공백/· 구분
            parts = re.split(r"[\n,／/·\s]+", s)
            return [p.strip() for p in parts if p.strip()]
        merged = split_kw(asis) + split_kw(tobe)
        if merged:
            company_kw[current_company].extend(merged)
    # 회사명 자체도 포함
    for c in list(company_kw.keys()):
        arr = list(sorted(set([c] + company_kw[c])))
        company_kw[c] = arr
    return company_kw

def learn_rules_from_review(df_review):
    """
    '검토' 탭에서 반복 패턴을 학습해 보완 제안 생성
    - 언론사 미포함 → press_add
    - 제목 키워드 미포함/본문 확인 필요 → body_count_rule
    - Dealsite 지연 → domain_offset
    - 금융지원성/상품출시/주가분석/리포트 → exclude_rules 강화
    """
    press_add = {}
    exclude_signals = {"금융지원성": 0, "상품출시": 0, "주가분석": 0, "리포트인용": 0, "정치권/홍보성": 0}
    domain_offset = set()
    body_rule_companies = set()

    for _, row in df_review.iterrows():
        press = str(row.get("언론사", "")).strip()
        reason = (str(row.get("이유", "")) + " " + str(row.get("보완", ""))).lower()
        url = str(row.get("링크", "")).strip()
        company = str(row.get("기업", "")).strip()

        if "언론사 미포함" in row.get("이유", "") or "언론사 확인" in row.get("이유", ""):
            if press:
                press_add[press] = press_add.get(press, 0) + 1

        if ("제목에 기업명 키워드 미포함" in reason) or ("본문에서 기업명 확인" in reason):
            if company:
                body_rule_companies.add(company)

        if "dealsite" in url:
            domain_offset.add("dealsite")

        # 제외 신호 카운트
        if "금융지원" in reason or "특별대출" in reason or "채무감면" in reason or "유동성" in reason:
            exclude_signals["금융지원성"] += 1
        if "단순 금융상품 출시" in reason or "상품 출시" in reason:
            exclude_signals["상품출시"] += 1
        if "주가분석" in reason:
            exclude_signals["주가분석"] += 1
        if "증권사" in reason or "리포트" in reason or "애널리스트" in reason or "목표가" in reason or "투자의견" in reason:
            exclude_signals["리포트인용"] += 1
        if "정치권" in reason or "홍보성" in reason or "워크숍" in reason or "행사" in reason:
            exclude_signals["정치권/홍보성"] += 1

    return {
        "press_to_add": press_add,
        "companies_need_body_count": sorted(body_rule_companies),
        "need_domain_offset": list(domain_offset),
        "exclude_signal_counts": exclude_signals
    }

# -----------------------------
# Streamlit UI
# -----------------------------
st.set_page_config(page_title="PwC 뉴스 분석기", page_icon="📊", layout="wide")

# 헤더
c1, c2 = st.columns([1, 6])
with c1:
    logo_path = "pwc_logo.png"
    if os.path.exists(logo_path):
        st.image(logo_path, width=90)
with c2:
    st.markdown("## PwC 뉴스 분석기")
    st.caption("회계법인 관점에서 중요한 뉴스를 자동으로 분석하는 AI 도구 (완성본)")

# 파일 업로드
st.markdown("### 📁 데이터/설정 업로드")
up = st.file_uploader("`금융Intelligence 점검_0905.xlsx` 또는 동형식 파일을 업로드하세요 (검토/Keyword/언론사 시트)", type=["xlsx"])

import pandas as pd
df_review = df_kw = df_press = None

PRESS_ALIASES = dict(TRUSTED_PRESS_ALIASES) if TRUSTED_PRESS_ALIASES else {}
KEYWORD_MAP = dict(COMPANY_KEYWORD_MAP) if COMPANY_KEYWORD_MAP else {}

if up:
    try:
        xls = pd.ExcelFile(up)
        # sheet names can contain localized names; align by visible titles in your file
        for sn in xls.sheet_names:
            if "검토" in sn:
                df_review = xls.parse(sn, header=2)  # 3행부터 헤더라고 하셨음
            if "Keyword" in sn:
                df_kw = xls.parse(sn)
            if "언론사" in sn:
                df_press = xls.parse(sn)
    except Exception as e:
        st.error(f"엑셀 파싱 오류: {e}")

# 언론사/키워드 동기화
if df_press is not None:
    press_from_xlsx = parse_press_whitelist_from_sheet(df_press)
    # 업로드 파일의 도메인 매핑을 화이트리스트에 병합
    for k, v in press_from_xlsx.items():
        PRESS_ALIASES[k] = sorted(set(PRESS_ALIASES.get(k, []) + v))

if df_kw is not None:
    kw_from_xlsx = parse_keyword_map_from_sheet(df_kw)
    for company, kws in kw_from_xlsx.items():
        KEYWORD_MAP[company] = sorted(set(KEYWORD_MAP.get(company, []) + kws + [company]))

# 사이드바 — 기간
st.sidebar.subheader("📅 기간 설정 (KST)")
now_kst = datetime.now(KST)
# 월요일이면 토~월 3일치 고려 (요청 사항 반영)
default_start = (now_kst - timedelta(days=2) if now_kst.weekday() == 0 else now_kst - timedelta(days=1))
start_date = st.sidebar.date_input("시작 날짜", value=default_start.date())
end_date = st.sidebar.date_input("종료 날짜", value=now_kst.date())
start_time = st.sidebar.time_input("시작 시간", value=datetime.strptime("08:00", "%H:%M").time())
end_time = st.sidebar.time_input("종료 시간", value=datetime.strptime("08:00", "%H:%M").time())

start_dt = datetime.combine(start_date, start_time, tzinfo=KST)
end_dt = datetime.combine(end_date, end_time, tzinfo=KST)

# 사이드바 — 모델
st.sidebar.subheader("🤖 GPT 모델")
model = st.sidebar.selectbox("모델 선택", options=list(GPT_MODELS.keys()),
                             index=list(GPT_MODELS.keys()).index(DEFAULT_GPT_MODEL) if DEFAULT_GPT_MODEL in GPT_MODELS else 0,
                             format_func=lambda x: f"{x} - {GPT_MODELS[x]}")

# 사이드바 — 카테고리/회사
st.sidebar.subheader("🏢 기업 선택")
main_cat = "Financial"
subcat = st.sidebar.selectbox("세부 카테고리", options=list(COMPANY_CATEGORIES[main_cat].keys()), index=0)
companies = COMPANY_CATEGORIES[main_cat][subcat]
selected_companies = st.sidebar.multiselect("분석 대상 기업", options=companies, default=companies[:min(10, len(companies))])

# 키