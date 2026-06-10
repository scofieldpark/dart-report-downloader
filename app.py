"""
DART 사업보고서 다운로더 - Streamlit 웹 UI
"""

import streamlit as st
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

from dart_downloader import (
    extract_company_from_query,
    search_company,
    get_business_reports,
    download_report,
    OUTPUT_DIR,
    DART_API_KEY,
    OPENAI_API_KEY,
)

# ── 페이지 설정 ────────────────────────────────────────────────────────────

st.set_page_config(
    page_title="DART 사업보고서 다운로더",
    page_icon="📊",
    layout="centered",
)

st.title("📊 DART 사업보고서 다운로더")
st.caption("자연어로 검색하면 DART에서 사업보고서를 자동으로 다운로드합니다.")

# ── API 키 확인 ────────────────────────────────────────────────────────────

missing = []
if not DART_API_KEY:
    missing.append("DART_API_KEY")
if not OPENAI_API_KEY:
    missing.append("OPENAI_API_KEY")
if missing:
    st.error(f"⚠️ .env 파일에 다음 키를 설정해주세요: {', '.join(missing)}")
    st.stop()

# ── 세션 상태 초기화 ───────────────────────────────────────────────────────

def reset_state():
    st.session_state.companies = []
    st.session_state.selected_corp = None
    st.session_state.reports = []
    st.session_state.extracted_info = {}
    st.session_state.step = 1

for key, default in {
    "step": 1,
    "companies": [],
    "selected_corp": None,
    "reports": [],
    "extracted_info": {},
}.items():
    if key not in st.session_state:
        st.session_state[key] = default

# ── STEP 1: 검색 ──────────────────────────────────────────────────────────

st.subheader("1단계 — 검색어 입력")
query = st.text_input(
    "검색어",
    placeholder="예: 삼성전자 2023년 사업보고서 / 카카오 최근 보고서",
    label_visibility="collapsed",
)

col_search, col_reset = st.columns([2, 1])
with col_search:
    search_clicked = st.button("🔍 검색", type="primary", use_container_width=True)
with col_reset:
    if st.button("초기화", use_container_width=True):
        reset_state()
        st.rerun()

if search_clicked:
    if not query.strip():
        st.warning("검색어를 입력해주세요.")
    else:
        with st.spinner("OpenAI로 기업 정보 분석 중..."):
            try:
                extracted = extract_company_from_query(query)
            except Exception as e:
                st.error(f"OpenAI 호출 실패: {e}")
                st.stop()

        company_name = extracted.get("company_name", "").strip()
        year = extracted.get("year")

        if not company_name:
            st.warning("기업명을 인식하지 못했습니다. 다시 입력해주세요.")
        else:
            info = f"인식된 기업명: **{company_name}**"
            if year:
                info += f"　연도: **{year}**"
            st.info(info)

            with st.spinner(f"'{company_name}' 검색 중..."):
                companies = search_company(company_name)

            if not companies:
                st.warning(f"'{company_name}'에 해당하는 기업이 없습니다.")
            else:
                st.session_state.extracted_info = extracted
                st.session_state.companies = companies[:10]
                st.session_state.selected_corp = None
                st.session_state.reports = []
                st.session_state.step = 2
                st.rerun()

# ── STEP 2: 기업 선택 ─────────────────────────────────────────────────────

if st.session_state.step >= 2 and st.session_state.companies:
    st.divider()
    st.subheader("2단계 — 기업 선택")

    companies = st.session_state.companies
    corp_labels = [
        f"{c['corp_name']}  (코드: {c['corp_code']} / 종목: {c['stock_code'] or '비상장'})"
        for c in companies
    ]
    corp_map = dict(zip(corp_labels, companies))

    selected_label = st.radio(
        f"검색 결과 {len(companies)}개",
        options=corp_labels,
        label_visibility="collapsed",
    )

    if st.button("보고서 목록 조회 →", type="primary"):
        corp = corp_map[selected_label]
        year = st.session_state.extracted_info.get("year")

        with st.spinner(f"{corp['corp_name']} 사업보고서 목록 조회 중..."):
            reports = get_business_reports(corp["corp_code"], year)

        if not reports:
            msg = "사업보고서를 찾을 수 없습니다."
            if year:
                msg += f" ({year}년 범위로 검색)"
            st.warning(msg)
        else:
            st.session_state.selected_corp = corp
            st.session_state.reports = reports[:10]
            st.session_state.step = 3
            st.rerun()

# ── STEP 3: 보고서 선택 및 다운로드 ──────────────────────────────────────

if st.session_state.step >= 3 and st.session_state.reports:
    st.divider()
    corp = st.session_state.selected_corp
    reports = st.session_state.reports

    st.subheader("3단계 — 보고서 선택 및 다운로드")
    st.write(f"**{corp['corp_name']}** 사업보고서 목록 ({len(reports)}건)")

    checks = {}
    for r in reports:
        label = f"[{r['rcept_dt']}]  {r['report_nm']}"
        checks[r["rcept_no"]] = st.checkbox(label, value=True, key=f"chk_{r['rcept_no']}")

    selected = [r for r in reports if checks.get(r["rcept_no"])]
    st.caption(f"선택된 보고서: {len(selected)}개")

    if st.button(
        f"⬇️ {len(selected)}개 다운로드",
        type="primary",
        disabled=len(selected) == 0,
    ):
        progress = st.progress(0, text="준비 중...")
        errors = []

        for i, report in enumerate(selected):
            progress.progress(
                (i + 1) / len(selected),
                text=f"({i + 1}/{len(selected)}) {report['report_nm']}",
            )
            try:
                download_report(
                    rcept_no=report["rcept_no"],
                    corp_name=corp["corp_name"],
                    rcept_dt=report["rcept_dt"],
                    report_nm=report["report_nm"],
                )
            except Exception as e:
                errors.append(f"{report['report_nm']}: {e}")

        progress.empty()

        if errors:
            for err in errors:
                st.error(f"다운로드 실패: {err}")

        output_path = OUTPUT_DIR.resolve()
        st.success(f"✅ 완료!　저장 위치: `{output_path}`")

        if st.button("📁 저장 폴더 열기"):
            import subprocess
            subprocess.Popen(f'explorer "{output_path}"')
