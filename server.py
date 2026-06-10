"""FastAPI 백엔드 — DART 사업보고서 다운로더"""

import io
import json
import os
import re
import zipfile
import requests
from pathlib import Path
from urllib.parse import quote
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from dotenv import load_dotenv

load_dotenv()

DART_API_KEY = os.environ.get("DART_API_KEY")
DART_BASE_URL = "https://opendart.fss.or.kr/api"
_WEB_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

app = FastAPI(title="DART 다운로더")

static_dir = Path(__file__).parent / "static"
static_dir.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


@app.get("/")
def index():
    return FileResponse(str(static_dir / "index.html"))


@app.get("/api/status")
def status():
    return {
        "dart_ok": bool(os.environ.get("DART_API_KEY")),
        "openai_ok": bool(os.environ.get("OPENAI_API_KEY")),
    }


class CompanySearchRequest(BaseModel):
    company_name: str


@app.post("/api/companies")
def search_companies(req: CompanySearchRequest):
    from dart_downloader import search_company, ensure_corp_codes
    ensure_corp_codes()
    results = search_company(req.company_name)
    return {"results": results[:10]}


class ReportsRequest(BaseModel):
    corp_code: str
    year: Optional[int] = None
    report_type: Optional[str] = "A001"


@app.post("/api/reports")
def get_reports(req: ReportsRequest):
    if not DART_API_KEY:
        raise HTTPException(status_code=500, detail="DART_API_KEY가 설정되지 않았습니다.")

    params: dict = {
        "crtfc_key": DART_API_KEY,
        "corp_code": req.corp_code,
        "page_count": 10,
    }
    if req.report_type:
        params["pblntf_detail_ty"] = req.report_type
    else:
        params["pblntf_ty"] = "A"

    if req.year:
        params["bgn_de"] = f"{req.year}0101"
        params["end_de"] = f"{req.year}1231"

    resp = requests.get(f"{DART_BASE_URL}/list.json", params=params, timeout=15)
    resp.raise_for_status()
    data = resp.json()

    if data.get("status") == "000":
        return {"results": data.get("list", [])}
    return {"results": []}


def _try_web_pdf(rcept_no: str) -> bytes | None:
    """DART 웹 뷰어에서 dcmNo를 추출해 PDF 다운로드 시도."""
    try:
        page = requests.get(
            f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}",
            headers=_WEB_HEADERS,
            timeout=15,
        )
        # dcmNo는 보통 "dcmNo":"12345678" 또는 dcmNo=12345678 형태로 포함됨
        dcm_nos = re.findall(r'dcmNo["\']?[\s=:]+["\']?(\d+)', page.text)
        if not dcm_nos:
            return None

        pdf_resp = requests.get(
            "https://dart.fss.or.kr/pdf/download/main.do",
            params={
                "rcpNo": rcept_no,
                "dcmNo": dcm_nos[0],
                "eleId": "0",
                "offset": "0",
                "length": "0",
                "dtd": "dart3.xsd",
            },
            headers=_WEB_HEADERS,
            timeout=120,
        )
        if pdf_resp.content[:4] == b"%PDF":
            return pdf_resp.content
    except Exception:
        pass
    return None


@app.get("/api/download/{rcept_no}")
def download_report(rcept_no: str, corp_name: str = "", rcept_dt: str = ""):
    if not DART_API_KEY:
        raise HTTPException(status_code=500, detail="DART_API_KEY가 설정되지 않았습니다.")

    # 1단계: DART API ZIP 다운로드
    resp = requests.get(
        f"{DART_BASE_URL}/document.xml",
        params={"crtfc_key": DART_API_KEY, "rcept_no": rcept_no},
        timeout=60,
    )
    resp.raise_for_status()

    zip_content = resp.content
    all_files: list[str] = []

    # 2단계: ZIP 안에 PDF가 있으면 바로 반환
    with zipfile.ZipFile(io.BytesIO(zip_content)) as z:
        all_files = z.namelist()
        pdf_files = [f for f in all_files if f.lower().endswith(".pdf")]

        if pdf_files:
            largest = max(pdf_files, key=lambda f: z.getinfo(f).file_size)
            pdf_bytes = z.read(largest)
            fname = quote(f"{corp_name}_{rcept_dt}_사업보고서.pdf")
            return Response(
                content=pdf_bytes,
                media_type="application/pdf",
                headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
            )

    # 3단계: ZIP에 PDF 없으면 DART 웹에서 PDF 시도
    pdf_bytes = _try_web_pdf(rcept_no)
    if pdf_bytes:
        fname = quote(f"{corp_name}_{rcept_dt}_사업보고서.pdf")
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
        )

    # 4단계: PDF 없음 → 뷰어 링크 + 원본 다운로드 옵션 반환
    return Response(
        content=json.dumps({
            "type": "no_pdf",
            "viewer_url": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}",
            "files": all_files,
            "rcept_no": rcept_no,
        }, ensure_ascii=False),
        media_type="application/json",
    )


@app.get("/api/download-zip/{rcept_no}")
def download_zip(rcept_no: str, corp_name: str = "", rcept_dt: str = ""):
    """원본 ZIP 파일 그대로 다운로드."""
    if not DART_API_KEY:
        raise HTTPException(status_code=500, detail="DART_API_KEY가 설정되지 않았습니다.")

    resp = requests.get(
        f"{DART_BASE_URL}/document.xml",
        params={"crtfc_key": DART_API_KEY, "rcept_no": rcept_no},
        timeout=60,
    )
    resp.raise_for_status()

    fname = quote(f"{corp_name}_{rcept_dt}_사업보고서_원본.zip")
    return Response(
        content=resp.content,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
    )
