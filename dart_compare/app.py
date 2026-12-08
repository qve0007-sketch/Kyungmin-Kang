import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import date
import logging
import os
from pathlib import Path
import re
import unicodedata

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse

from dart_compare.compare import common_concepts, matrix
from dart_compare.dart import KEY_MISSING, DartError, DartService
from dart_compare.limits import RequestLimit, client_ip
from dart_compare.periods import ANNUAL, PERIODS, ReportCode
from dart_compare.xbrl import CLASS_AXIS, COST_AXIS, PPE

ROOT = Path(__file__).resolve().parent.parent
STOCK = r"[0-9]{6}"
YEARS = dict(ge=2015, le=date.today().year)
logger = logging.getLogger("uvicorn.error")


def search_key(value):
    return "".join(character for character in unicodedata.normalize("NFKC", value).casefold() if character.isalnum())


def selected_stocks(stocks):
    items = [stock.strip() for stock in stocks.split(",")]
    if not 2 <= len(items) <= 5 or len(set(items)) != len(items) or any(not re.fullmatch(STOCK, stock) for stock in items):
        raise HTTPException(400, "서로 다른 6자리 종목코드를 2~5개 선택해 주세요.")
    return items


async def refresh_companies(service):
    while True:
        try:
            await asyncio.to_thread(service.companies)
        except DartError as error:
            logger.warning("OpenDART 기업 목록을 준비하지 못했습니다. %s", error)
        await asyncio.sleep(300)


def create_app(service=None):
    @asynccontextmanager
    async def lifespan(app):
        app.state.dart = service or DartService(
            os.environ.get("DART_API_KEY"), Path(os.environ.get("CACHE_DIR") or "./cache"),
        )
        app.state.limit = RequestLimit()
        refresh = asyncio.create_task(refresh_companies(app.state.dart)) if app.state.dart.key else None
        try:
            yield
        finally:
            if refresh:
                refresh.cancel()
                with suppress(asyncio.CancelledError):
                    await refresh
            await asyncio.to_thread(app.state.dart.close)

    app = FastAPI(title="OpenDART XBRL 재무 비교", lifespan=lifespan)

    @app.middleware("http")
    async def check_api(request, call_next):
        if request.url.path == "/api" or request.url.path.startswith("/api/"):
            wait = request.app.state.limit.retry_after(client_ip(request))
            if wait:
                return JSONResponse(
                    status_code=429, headers={"Retry-After": str(wait)},
                    content={"detail": f"요청 한도를 초과했습니다. 약 {wait}초 뒤 다시 시도해 주세요."},
                )
            if not request.app.state.dart.key:
                return JSONResponse(status_code=503, content={"detail": KEY_MISSING})
        return await call_next(request)

    @app.exception_handler(DartError)
    async def dart_error(request: Request, error: DartError):
        return JSONResponse(status_code=error.status, content={"detail": str(error)})

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, error: RequestValidationError):
        return JSONResponse(
            status_code=422, content={"detail": "6자리 종목코드, 사업연도 또는 비교 조건을 확인해 주세요."},
        )

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(ROOT / "static" / "index.html", media_type="text/html; charset=utf-8")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/companies")
    def companies(request: Request, q: str = Query("", max_length=80)):
        term = search_key(q)
        if not term:
            return []
        matches = []
        for company in request.app.state.dart.companies().values():
            name, stock = search_key(company["name"]), company["stock"].casefold()
            if term in (name, stock):
                priority = 0
            elif name.startswith(term) or stock.startswith(term):
                priority = 1
            elif term in name or term in stock:
                priority = 2
            else:
                continue
            matches.append((priority, company["name"], company["stock"], company))
        return [company for _, _, _, company in sorted(matches)[:20]]

    @app.get("/api/facts")
    def facts(request: Request, stock: str = Query(pattern=rf"^{STOCK}$"), year: int = Query(**YEARS),
              report: ReportCode = Query(ANNUAL.code)):
        return request.app.state.dart.report(stock, year, PERIODS[report])

    @app.get("/api/compare")
    def compare(request: Request, stocks: str = Query(max_length=40), year: int = Query(**YEARS),
                concept: str = Query(PPE, pattern=r"^[\w.-]+$", max_length=200),
                basis: str = Query("연결", pattern=r"^(연결|별도)$"),
                axis: str = Query(CLASS_AXIS), report: ReportCode = Query(ANNUAL.code)):
        if axis not in {CLASS_AXIS, COST_AXIS}:
            raise HTTPException(400, "지원하는 유형자산 비교 축을 선택해 주세요.")
        period = PERIODS[report]
        reports = request.app.state.dart.reports(selected_stocks(stocks), year, period)
        result = matrix(reports, year, concept, basis, axis, period)
        result["reports"] = [
            {"stock": report["company"]["stock"], "receipt": report["receipt"]}
            for report in reports
        ]
        return result

    @app.get("/api/concepts")
    def concepts(request: Request, stocks: str = Query(max_length=40), year: int = Query(**YEARS),
                 basis: str | None = Query(None, pattern=r"^(연결|별도)$"),
                 report: ReportCode = Query(ANNUAL.code)):
        period = PERIODS[report]
        return common_concepts(request.app.state.dart.reports(selected_stocks(stocks), year, period), year, basis, period)

    return app
