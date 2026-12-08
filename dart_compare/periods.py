from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

ReportCode = Literal["11011", "11013", "11012", "11014"]


@dataclass(frozen=True)
class ReportPeriod:
    code: ReportCode
    filing_type: str
    name: str
    month: int
    day: int

    def end_date(self, year: int) -> date:
        return date(year, self.month, self.day)

    def search_start(self, year: int) -> str:
        day_after = self.end_date(year) + timedelta(days=1)
        return day_after.strftime("%Y%m%d")

    def report_month(self, year: int) -> str:
        return f"({year}.{self.month:02})"

    def metadata(self, year: int) -> dict[str, str]:
        return {"report_code": self.code, "report_name": self.name, "period_end": self.end_date(year).isoformat()}


ANNUAL = ReportPeriod("11011", "A001", "사업보고서", 12, 31)
PERIODS = {
    period.code: period for period in (
        ANNUAL,
        ReportPeriod("11013", "A003", "1분기보고서", 3, 31),
        ReportPeriod("11012", "A002", "반기보고서", 6, 30),
        ReportPeriod("11014", "A003", "3분기보고서", 9, 30),
    )
}
