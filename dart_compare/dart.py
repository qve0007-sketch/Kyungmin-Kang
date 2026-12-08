from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date
from errno import EACCES, EPERM
from io import BytesIO
import json
import re
from pathlib import Path
from threading import Lock
from time import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET
from zipfile import BadZipFile, ZipFile

from dart_compare.cache import ReportCache
from dart_compare.periods import ANNUAL, PERIODS
from dart_compare.xbrl import parse_xbrl

BASE = "https://opendart.fss.or.kr/api/"
COMPANY_TTL = 7 * 24 * 60 * 60
CACHE_VERSION = 1
MAX_DOWNLOAD = 128 * 1024 * 1024
KEY_ERRORS = {"010", "011", "012", "901"}
KEY_MISSING = "서버에 API 키가 설정되지 않았습니다"


class DartError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def download(url):
    try:
        with urlopen(Request(url, headers={"User-Agent": "DART-Compare/1.0"}), timeout=35) as response:
            data = response.read(MAX_DOWNLOAD + 1)
    except (URLError, TimeoutError, OSError) as error:
        reason = error.reason if isinstance(error, URLError) else error
        if getattr(reason, "errno", None) in {EACCES, EPERM} or getattr(reason, "winerror", None) == 10013:
            raise DartError("현재 서버 환경에서 OpenDART로 나가는 연결이 차단되었습니다. 저장되지 않은 공시는 인터넷 연결이 허용된 환경에서 조회해 주세요.") from error
        raise DartError("OpenDART에 연결할 수 없습니다. 서버의 인터넷 연결을 확인해 주세요.") from error
    if len(data) > MAX_DOWNLOAD:
        raise DartError("OpenDART 응답이 너무 큽니다.")
    return data


def directory(archive):
    with ZipFile(BytesIO(archive)) as bundle:
        entry = next((item for item in bundle.infolist() if Path(item.filename).name.lower() == "corpcode.xml"), None)
        if entry is None or entry.file_size > MAX_DOWNLOAD:
            raise DartError("CORPCODE.xml을 읽을 수 없습니다.")
        root = ET.fromstring(bundle.read(entry))
    companies = {}
    for item in root.findall("list"):
        stock = (item.findtext("stock_code") or "").strip()
        code = (item.findtext("corp_code") or "").strip()
        name = (item.findtext("corp_name") or "").strip()
        if re.fullmatch(r"[0-9]{6}", stock) and re.fullmatch(r"[0-9]{8}", code) and name:
            companies[stock] = {"stock": stock, "name": name, "corp_code": code}
    if not companies:
        raise DartError("OpenDART 기업 목록에 종목코드가 있는 기업이 없습니다.")
    return companies


class DartService:
    def __init__(self, key, cache, request=download):
        self.key = (key or "").strip()
        self.cache = ReportCache(cache)
        self.cache_directory = cache
        self.request = request
        self.directory_cache = None
        self.directory_expires = 0
        self.directory_lock = Lock()
        self.report_lock = Lock()
        self.pending_reports = {}
        self.executor = ThreadPoolExecutor(max_workers=5)

    def close(self):
        self.executor.shutdown()

    def get(self, endpoint, params):
        if not self.key:
            raise DartError(KEY_MISSING, 503)
        query = urlencode({**params, "crtfc_key": self.key})
        return self.request(f"{BASE}{endpoint}?{query}")

    def check(self, code, message, absent):
        if code == "000":
            return
        message = str(message or "OpenDART 응답을 확인할 수 없습니다.")
        if self.key:
            message = message.replace(self.key, "[인증키]")
        if code in {"013", "014"}:
            raise DartError(f"{absent} ({code}) · {message}", 404)
        prefix = "OpenDART 인증키 오류" if code in KEY_ERRORS else "OpenDART 오류"
        raise DartError(f"{prefix} ({code or '알 수 없음'}) · {message}", 503 if code in KEY_ERRORS else 502)

    def get_zip(self, endpoint, absent, **params):
        data = self.get(endpoint, params)
        if data.startswith(b"PK"):
            return data
        try:
            result = ET.fromstring(data)
        except ET.ParseError as error:
            raise DartError("OpenDART에서 ZIP 또는 오류 XML을 받지 못했습니다.") from error
        self.check(result.findtext("status"), result.findtext("message"), absent)
        raise DartError("OpenDART에서 ZIP 파일을 받지 못했습니다.")

    def companies(self):
        with self.directory_lock:
            if self.directory_cache is not None and time() < self.directory_expires:
                return self.directory_cache
            saved, downloaded = self.cache.companies()
            if not saved:
                previous = self.cache_directory / "companies.zip"
                try:
                    stat = previous.stat()
                    if stat.st_size <= MAX_DOWNLOAD:
                        saved = directory(previous.read_bytes())
                        downloaded = stat.st_mtime
                        self.cache.save_companies(saved, downloaded)
                except (DartError, BadZipFile, ET.ParseError, OSError):
                    pass
            if saved and time() < downloaded + COMPANY_TTL:
                self.directory_cache = saved
                self.directory_expires = downloaded + COMPANY_TTL
                return saved
            try:
                data = self.get_zip("corpCode.xml", "OpenDART 기업 목록을 찾을 수 없습니다.")
                items = directory(data)
                downloaded = time()
                self.cache.save_companies(items, downloaded)
                expires = downloaded + COMPANY_TTL
            except (DartError, BadZipFile, ET.ParseError) as error:
                if not saved:
                    if isinstance(error, DartError):
                        raise
                    raise DartError("기업 목록 ZIP을 읽을 수 없습니다.") from error
                items, expires = saved, time() + 300
            self.directory_cache = items
            self.directory_expires = expires
            return items

    def receipt(self, corp_code, year, period=ANNUAL):
        if period.end_date(year) >= date.today():
            raise DartError(f"{year}년 {period.name}의 대상 기간이 아직 종료되지 않았습니다.", 404)
        params = dict(corp_code=corp_code, bgn_de=period.search_start(year), end_de=f"{year + 1}1231",
                      pblntf_detail_ty=period.filing_type, last_reprt_at="Y", page_count=100)
        missing = f"{year}년 {period.name} 공시를 찾을 수 없습니다."
        page = 1
        while True:
            try:
                response = json.loads(self.get("list.json", dict(params, page_no=page)))
            except (ValueError, UnicodeError) as error:
                raise DartError("OpenDART 공시 검색 결과를 읽을 수 없습니다.") from error
            self.check(response.get("status"), response.get("message"), missing)
            candidates = [
                row["rcept_no"] for row in response.get("list", [])
                if period.report_month(year) in row.get("report_nm", "") and re.fullmatch(r"[0-9]{14}", row.get("rcept_no", ""))
            ]
            if candidates:
                return max(candidates)
            if page >= response.get("total_page", 1):
                raise DartError(missing, 404)
            page += 1

    def parse_report(self, data, company):
        try:
            return parse_xbrl(data, company)
        except (ValueError, OSError, BadZipFile, ET.ParseError) as error:
            raise DartError(f'{company["name"]}의 XBRL ZIP을 파싱할 수 없습니다.') from error

    def report(self, stock, year, period=ANNUAL):
        company = self.companies().get(stock)
        if company is None:
            raise DartError(f"{stock}의 종목코드를 OpenDART 목록에서 찾을 수 없습니다.", 404)
        key = (company["corp_code"], year, period.code)
        with self.report_lock:
            pending = self.pending_reports.get(key)
            if pending is None:
                owner = True
                pending = self.pending_reports[key] = Future()
            else:
                owner = False
        if not owner:
            return pending.result()
        try:
            result = self.load_report(key, company)
            pending.set_result(result)
            return result
        except BaseException as error:
            pending.set_exception(error)
            raise
        finally:
            with self.report_lock:
                self.pending_reports.pop(key)

    def load_report(self, key, company):
        corp_code, year, report_code = key
        period = PERIODS[report_code]
        filing = self.cache.filing(key)
        if filing is None:
            previous = self.legacy_report(company, year) if period == ANNUAL else None
            if previous is None:
                receipt = self.receipt(corp_code, year, period)
                self.cache.save_receipt(key, receipt)
            else:
                receipt, data = previous
                self.cache.save_receipt(key, receipt, archive=data)
        else:
            receipt = filing["receipt"]
            if filing["parser_version"] == CACHE_VERSION:
                return {
                    "company": company, "labels": json.loads(filing["labels"]), "facts": self.cache.facts(key, company),
                    "receipt": receipt, "year": year, **period.metadata(year),
                }
        data = self.cache.archive(key)
        if data is None:
            data = self.get_zip(
                "fnlttXbrl.xml", f'{company["name"]}의 {year}년 {period.name} XBRL 원본이 없습니다.',
                rcept_no=receipt, reprt_code=period.code,
            )
            try:
                with ZipFile(BytesIO(data)):
                    pass
            except BadZipFile as error:
                raise DartError("OpenDART가 반환한 XBRL ZIP이 손상되었습니다.") from error
            self.cache.save_archive(key, data)
        result = self.parse_report(data, company)
        self.cache.save_facts(key, result, CACHE_VERSION)
        return {**result, "receipt": receipt, "year": year, **period.metadata(year)}

    def legacy_report(self, company, year):
        index = self.cache_directory / f'{company["stock"]}-{year}.json'
        try:
            previous = json.loads(index.read_bytes())
            receipt = previous["receipt"]
            if previous["company"]["corp_code"] != company["corp_code"] or not re.fullmatch(r"[0-9]{14}", receipt):
                return None
            path = self.cache_directory / f"{receipt}.zip"
            if path.stat().st_size > MAX_DOWNLOAD:
                return None
            data = path.read_bytes()
            with ZipFile(BytesIO(data)) as archive:
                if not any(name.lower().endswith(".xbrl") for name in archive.namelist()):
                    return None
            return receipt, data
        except (OSError, ValueError, KeyError, TypeError, BadZipFile):
            return None

    def reports(self, stocks, year, period=ANNUAL):
        jobs = [self.executor.submit(self.report, stock, year, period) for stock in stocks]
        return [job.result() for job in jobs]
