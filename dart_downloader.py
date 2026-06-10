"""
DART 사업보고서 자동 다운로더
금융감독원 DART OpenAPI + OpenAI를 활용한 자연어 기업 검색 및 PDF 다운로드
"""

import os
import sys
import json
import zipfile
import requests
import xml.etree.ElementTree as ET
from pathlib import Path
from datetime import datetime
from typing import Optional, List, Dict, Any
from openai import OpenAI
from dotenv import load_dotenv

load_dotenv()

DART_API_KEY = os.environ.get("DART_API_KEY")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY")
DART_BASE_URL = "https://opendart.fss.or.kr/api"
CORP_CODE_CACHE = Path("corp_codes.xml")
OUTPUT_DIR = Path("reports")


def check_env():
    missing = []
    if not DART_API_KEY:
        missing.append("DART_API_KEY")
    if not OPENAI_API_KEY:
        missing.append("OPENAI_API_KEY")
    if missing:
        print(f"[오류] .env 파일에 다음 키가 없습니다: {', '.join(missing)}")
        print("  .env.example 파일을 참고하세요.")
        sys.exit(1)


# ── OpenAI: 자연어 → 기업명/연도 추출 ──────────────────────────────────────

def extract_company_from_query(query: str) -> dict:
    """OpenAI로 자연어 입력에서 기업명과 연도를 추출."""
    client = OpenAI(api_key=OPENAI_API_KEY)

    response = client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[
            {
                "role": "system",
                "content": (
                    "사용자 입력에서 기업명과 연도를 추출해 JSON으로 반환하세요.\n"
                    "형식: {\"company_name\": \"기업명\", \"year\": 연도_정수_또는_null}\n"
                    "연도가 명시되지 않으면 year를 null로 설정하세요."
                ),
            },
            {"role": "user", "content": query},
        ],
        response_format={"type": "json_object"},
    )

    result = json.loads(response.choices[0].message.content)
    return result


# ── DART: 기업 코드 관리 ───────────────────────────────────────────────────

def ensure_corp_codes():
    """기업 코드 XML을 캐시에서 불러오거나 DART에서 다운로드."""
    if CORP_CODE_CACHE.exists():
        age_days = (datetime.now().timestamp() - CORP_CODE_CACHE.stat().st_mtime) / 86400
        if age_days < 30:
            return

    print("기업 코드 목록을 DART에서 다운로드 중... (최초 1회 또는 30일마다)")
    resp = requests.get(
        f"{DART_BASE_URL}/corpCode.xml",
        params={"crtfc_key": DART_API_KEY},
        timeout=30,
    )
    resp.raise_for_status()

    zip_path = Path("corp_codes.zip")
    zip_path.write_bytes(resp.content)

    with zipfile.ZipFile(zip_path) as z:
        xml_files = [f for f in z.namelist() if f.endswith(".xml")]
        z.extract(xml_files[0], ".")
        extracted = Path(xml_files[0])
        if extracted != CORP_CODE_CACHE:
            extracted.rename(CORP_CODE_CACHE)

    zip_path.unlink(missing_ok=True)
    print("완료.\n")


def search_company(company_name: str) -> List[Dict[str, Any]]:
    """기업명으로 DART 기업 코드 목록 검색."""
    ensure_corp_codes()
    tree = ET.parse(CORP_CODE_CACHE)
    root = tree.getroot()

    results = []
    query = company_name.strip().lower()

    for corp in root.findall("list"):
        name = corp.findtext("corp_name", "")
        if query in name.lower():
            results.append(
                {
                    "corp_code": corp.findtext("corp_code", ""),
                    "corp_name": name,
                    "stock_code": corp.findtext("stock_code", "").strip(),
                }
            )

    # 완전 일치 항목을 앞으로
    results.sort(key=lambda c: (c["corp_name"].lower() != query, c["corp_name"]))
    return results


# ── DART: 공시 목록 조회 ────────────────────────────────────────────────────

def get_business_reports(corp_code: str, year: Optional[int] = None) -> List[Dict[str, Any]]:
    """해당 기업의 사업보고서 공시 목록 조회."""
    params: dict = {
        "crtfc_key": DART_API_KEY,
        "corp_code": corp_code,
        "pblntf_ty": "A",   # A: 사업보고서
        "page_count": 10,
    }
    if year:
        params["bgn_de"] = f"{year}0101"
        params["end_de"] = f"{year}1231"

    resp = requests.get(f"{DART_BASE_URL}/list.json", params=params, timeout=15)
    resp.raise_for_status()
    data = resp.json()

    if data.get("status") == "000":
        return data.get("list", [])

    # 013: 조회된 데이터 없음
    return []


# ── DART: 문서 다운로드 ─────────────────────────────────────────────────────

def download_report(rcept_no: str, corp_name: str, rcept_dt: str, report_nm: str):
    """접수번호로 공시 원문 ZIP을 받아 PDF를 추출·저장."""
    OUTPUT_DIR.mkdir(exist_ok=True)

    print(f"  다운로드 중: {report_nm} ({rcept_dt})")
    resp = requests.get(
        f"{DART_BASE_URL}/document.xml",
        params={"crtfc_key": DART_API_KEY, "rcept_no": rcept_no},
        timeout=60,
    )
    resp.raise_for_status()

    zip_path = Path(f"{rcept_no}.zip")
    zip_path.write_bytes(resp.content)

    safe_name = f"{corp_name}_{rcept_dt}_{report_nm}".replace("/", "-").replace("\\", "-")
    dest_dir = OUTPUT_DIR / safe_name
    dest_dir.mkdir(exist_ok=True)

    with zipfile.ZipFile(zip_path) as z:
        all_files = z.namelist()
        pdf_files = [f for f in all_files if f.lower().endswith(".pdf")]

        if pdf_files:
            for pdf in pdf_files:
                z.extract(pdf, dest_dir)
            print(f"  저장됨 (PDF {len(pdf_files)}개): {dest_dir}/")
        else:
            # PDF 없으면 전체 파일(HWP 등) 저장
            z.extractall(dest_dir)
            print(f"  저장됨 (PDF 없음, 전체 파일): {dest_dir}/")
            print(f"  포함 파일: {', '.join(all_files)}")

    zip_path.unlink(missing_ok=True)


# ── UI 헬퍼 ────────────────────────────────────────────────────────────────

def pick(items: list, label_fn: Any, prompt: str, allow_all: bool = False):
    """번호로 항목 선택. allow_all=True면 'a'로 전체 선택 가능."""
    for i, item in enumerate(items, 1):
        print(f"  {i}. {label_fn(item)}")
    if allow_all:
        print("  a. 전체 다운로드")

    raw = input(f"{prompt}: ").strip().lower()

    if allow_all and raw == "a":
        return items

    try:
        idx = int(raw) - 1
        if 0 <= idx < len(items):
            return [items[idx]]
    except ValueError:
        pass

    print("잘못된 입력 — 첫 번째 항목을 선택합니다.")
    return [items[0]]


# ── 메인 루프 ──────────────────────────────────────────────────────────────

def main():
    check_env()
    print("=" * 50)
    print("  DART 사업보고서 자동 다운로더")
    print("  (OpenAI 자연어 검색 + DART OpenAPI)")
    print("=" * 50)
    print("종료하려면 'q' 또는 'quit'을 입력하세요.\n")

    while True:
        query = input("검색 입력 > ").strip()
        if not query:
            continue
        if query.lower() in ("q", "quit", "exit"):
            print("종료합니다.")
            break

        # 1) OpenAI로 기업명·연도 추출
        print("  OpenAI로 기업 정보 분석 중...")
        try:
            extracted = extract_company_from_query(query)
        except Exception as e:
            print(f"  [오류] OpenAI 호출 실패: {e}\n")
            continue

        company_name: str = extracted.get("company_name", "").strip()
        year: Optional[int] = extracted.get("year")

        if not company_name:
            print("  기업명을 인식하지 못했습니다. 다시 입력해주세요.\n")
            continue

        print(f"  인식된 기업명: {company_name}" + (f", 연도: {year}" if year else "") + "\n")

        # 2) 기업 검색
        companies = search_company(company_name)
        if not companies:
            print(f"  '{company_name}'에 해당하는 기업이 없습니다.\n")
            continue

        display = companies[:10]
        print(f"검색 결과 ({len(companies)}개, 최대 10개 표시):")
        selected_corps = pick(
            display,
            lambda c: f"{c['corp_name']}  (기업코드: {c['corp_code']}, 종목: {c['stock_code'] or '비상장'})",
            "기업 선택",
        )
        selected_corp = selected_corps[0]
        print()

        # 3) 사업보고서 목록 조회
        print(f"  {selected_corp['corp_name']} 사업보고서 조회 중...")
        reports = get_business_reports(selected_corp["corp_code"], year)

        if not reports:
            msg = f"사업보고서를 찾을 수 없습니다."
            if year:
                msg += f" ({year}년 범위)"
            print(f"  {msg}\n")
            continue

        display_reports = reports[:10]
        print(f"\n사업보고서 목록 ({len(reports)}건, 최대 10건 표시):")
        selected_reports = pick(
            display_reports,
            lambda r: f"[{r['rcept_dt']}] {r['report_nm']}  (접수번호: {r['rcept_no']})",
            "다운로드할 보고서 선택 (번호 또는 a=전체)",
            allow_all=True,
        )
        print()

        # 4) 다운로드
        for report in selected_reports:
            try:
                download_report(
                    rcept_no=report["rcept_no"],
                    corp_name=selected_corp["corp_name"],
                    rcept_dt=report["rcept_dt"],
                    report_nm=report["report_nm"],
                )
            except Exception as e:
                print(f"  [오류] 다운로드 실패: {e}")

        print(f"\n완료! 파일 위치: {OUTPUT_DIR.resolve()}\n")


if __name__ == "__main__":
    main()
