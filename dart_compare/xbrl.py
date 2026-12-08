from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from io import BytesIO
from pathlib import PurePosixPath
from zipfile import ZipFile
import xml.etree.ElementTree as ET

XBRLI = "{http://www.xbrl.org/2003/instance}"
XBRLDI = "{http://xbrl.org/2006/xbrldi}"
LINK = "{http://www.xbrl.org/2003/linkbase}"
XLINK = "{http://www.w3.org/1999/xlink}"
XML = "{http://www.w3.org/XML/1998/namespace}"
XSI = "{http://www.w3.org/2001/XMLSchema-instance}"
SCOPE_AXIS = "ConsolidatedAndSeparateFinancialStatementsAxis"
CLASS_AXIS = "ClassesOfPropertyPlantAndEquipmentAxis"
COST_AXIS = "CarryingAmountAccumulatedDepreciationAmortisationAndImpairmentAndGrossCarryingAmountAxis"
PPE = "PropertyPlantAndEquipment"
MAX_XML = 128 * 1024 * 1024

LABELS = {
    PPE: "유형자산", "Assets": "자산총계", "CurrentAssets": "유동자산",
    "NoncurrentAssets": "비유동자산", "Liabilities": "부채총계",
    "CurrentLiabilities": "유동부채", "NoncurrentLiabilities": "비유동부채",
    "Equity": "자본총계", "EquityAttributableToOwnersOfParent": "지배기업 소유주지분",
    "CashAndCashEquivalents": "현금및현금성자산", "Inventories": "재고자산",
    "TradeAndOtherCurrentReceivables": "매출채권및기타채권",
    "InvestmentProperty": "투자부동산", "IntangibleAssetsOtherThanGoodwill": "무형자산",
    "Goodwill": "영업권", "Revenue": "매출액", "CostOfSales": "매출원가",
    "RevenueFromContractsWithCustomers": "고객과의 계약에서 생기는 수익",
    "GrossProfit": "매출총이익", "ProfitLoss": "당기순이익",
    "ProfitLossFromOperatingActivities": "영업이익",
    "OperatingIncomeLoss": "영업이익",
    "OperatingProfitLoss": "영업이익",
    "ProfitLossBeforeTax": "법인세비용차감전순이익",
    "ProfitLossAttributableToOwnersOfParent": "지배기업 소유주지분 순이익",
    "IncomeTaxExpenseContinuingOperations": "법인세비용",
    "SellingGeneralAndAdministrativeExpense": "판매비와관리비",
    "FinanceIncome": "금융수익", "FinanceCosts": "금융비용",
    "RetainedEarnings": "이익잉여금", "IssuedCapital": "자본금",
    "CashFlowsFromUsedInOperatingActivities": "영업활동 현금흐름",
    "CashFlowsFromUsedInInvestingActivities": "투자활동 현금흐름",
    "CashFlowsFromUsedInFinancingActivities": "재무활동 현금흐름",
    "LandMember": "토지", "BuildingsMember": "건물", "LandAndBuildingsMember": "토지 및 건물",
    "StructuresMember": "구축물", "MachineryMember": "기계장치",
    "PlantAndEquipmentMember": "기계장치 및 설비", "MotorVehiclesMember": "차량운반구",
    "VehiclesMember": "차량운반구", "FurnitureAndFixturesMember": "비품",
    "OfficeEquipmentMember": "사무용기기", "ConstructionInProgressMember": "건설중인자산",
    "OtherPropertyPlantAndEquipmentMember": "기타 유형자산",
    "PropertyPlantAndEquipmentMember": "유형자산",
    "RightOfUseAssetsMember": "사용권자산",
    "GrossCarryingAmountMember": "취득원가", "CarryingAmountMember": "장부금액",
    "AccumulatedDepreciationAmortisationAndImpairmentMember": "감가상각·손상누계액",
    "AccumulatedDepreciationAndAmortisationMember": "감가상각누계액",
    "AccumulatedImpairmentMember": "손상차손누계액",
    "SeparateMember": "별도", "ConsolidatedMember": "연결",
    CLASS_AXIS: "자산분류", COST_AXIS: "장부금액 및 취득원가 구분",
    SCOPE_AXIS: "연결·별도 구분",
}


def local(name: str) -> str:
    return name.rsplit("}", 1)[-1].rsplit(":", 1)[-1]


def text(node) -> str:
    return "".join(node.itertext()).strip() if node is not None else ""


def label(name: str, custom: dict[str, str]) -> str:
    return LABELS.get(name) or custom.get(name) or name


@dataclass(frozen=True)
class Context:
    period_type: str
    start_date: str | None
    end_date: str | None
    dims: dict[str, str]
    typed: dict[str, str]


def read_context(node) -> Context:
    period = node.find(f"{XBRLI}period")
    instant = period.findtext(f"{XBRLI}instant") if period is not None else None
    start = period.findtext(f"{XBRLI}startDate") if period is not None else None
    end = period.findtext(f"{XBRLI}endDate") if period is not None else None
    dims = {
        local(item.get("dimension", "")): local(text(item))
        for item in node.iter(f"{XBRLDI}explicitMember")
        if item.get("dimension") and text(item)
    }
    typed = {
        local(item.get("dimension", "")): ET.tostring(item, encoding="unicode")
        for item in node.iter(f"{XBRLDI}typedMember") if item.get("dimension")
    }
    return Context(
        "instant" if instant else "duration" if start and end else "forever",
        start.strip()[:10] if start else None,
        (instant or end).strip()[:10] if instant or end else None,
        dims, typed,
    )


def read_labels(root) -> dict[str, str]:
    labels = {}
    for link in root.iter(f"{LINK}labelLink"):
        locators = {}
        for loc in link.findall(f"{LINK}loc"):
            href = loc.get(f"{XLINK}href", "")
            fragment = href.partition("#")[2]
            if fragment:
                locators.setdefault(loc.get(f"{XLINK}label"), []).append(fragment)
        resources = {
            resource.get(f"{XLINK}label"): text(resource)
            for resource in link.findall(f"{LINK}label")
            if resource.get(f"{XLINK}role", "http://www.xbrl.org/2003/role/label") == "http://www.xbrl.org/2003/role/label"
            and resource.get(f"{XML}lang", "ko").lower().startswith("ko")
            and text(resource)
        }
        for arc in link.findall(f"{LINK}labelArc"):
            value = resources.get(arc.get(f"{XLINK}to"))
            for fragment in locators.get(arc.get(f"{XLINK}from"), []):
                if value:
                    # ID convention is taxonomyPrefix_localName (localName may contain underscores).
                    labels.setdefault(fragment.split("_", 1)[-1], value)
                    labels.setdefault(fragment, value)
    return labels


def number(raw: str) -> str | None:
    try:
        value = Decimal(raw)
        if value.is_finite() and abs(value.adjusted()) <= 1000:
            return format(value, "f")
    except InvalidOperation:
        pass
    return None


def units_in(root) -> dict[str, str]:
    return {
        node.get("id"): (
            local(text(node.find(f"{XBRLI}measure")))
            if node.find(f"{XBRLI}measure") is not None else text(node)
        )
        for node in root.findall(f"{XBRLI}unit") if node.get("id")
    }


def read_facts(root, company: dict, labels: dict):
    contexts = {
        node.get("id"): read_context(node)
        for node in root.findall(f"{XBRLI}context") if node.get("id")
    }
    units = units_in(root)
    for node in root.iter():
        context = contexts.get(node.get("contextRef"))
        if context is None:
            continue
        raw = text(node)
        nil = node.get(f"{XSI}nil") in {"true", "1"}
        unit_id = node.get("unitRef")
        amount = number(raw) if unit_id and not nil else None
        concept = local(node.tag)
        dims = context.dims
        class_member = dims.get(CLASS_AXIS)
        cost_member = dims.get(COST_AXIS)
        yield {
            "company": company["name"], "stock": company["stock"], "concept": concept,
            "label": label(concept, labels), "period_type": context.period_type,
            "start_date": context.start_date, "end_date": context.end_date,
            "dims": dims, "other_dims": {
                **{axis: member for axis, member in dims.items() if axis not in {SCOPE_AXIS, CLASS_AXIS, COST_AXIS}},
                **context.typed,
            }, "typed_dims": context.typed,
            "basis": "별도" if dims.get(SCOPE_AXIS) == "SeparateMember" else "연결",
            "asset_class": label(class_member, labels) if class_member else "합계",
            "carrying_type": label(cost_member, labels) if cost_member else "장부금액",
            "unit": units.get(unit_id), "amount": amount,
            "value": None if nil or amount is not None else raw,
            "decimals": node.get("decimals"),
        }


def quality(fact: dict) -> tuple[int, int]:
    decimals = fact["decimals"]
    precision = 10**9 if decimals == "INF" else int(decimals) if decimals and decimals.lstrip("-+").isdigit() else -10**9
    return (fact["amount"] is not None or fact["value"] is not None, precision)


def parse_xbrl(data: bytes, company: dict) -> dict:
    """Read numeric and textual facts, preserving source values and all context dimensions."""
    labels = {}
    facts = {}
    with ZipFile(BytesIO(data)) as archive:
        entries = [item for item in archive.infolist() if not item.is_dir()]
        instances = [item for item in entries if item.filename.lower().endswith(".xbrl")]
        if not instances:
            raise ValueError("ZIP에서 XBRL 인스턴스를 찾을 수 없습니다.")
        for item in entries:
            filename = PurePosixPath(item.filename).name.lower()
            if "lab-ko" in filename and filename.endswith(".xml"):
                if item.file_size > MAX_XML:
                    raise ValueError("XBRL 라벨 파일이 너무 큽니다.")
                labels.update(read_labels(ET.fromstring(archive.read(item))))
        for item in instances:
            if item.file_size > MAX_XML:
                raise ValueError("XBRL 인스턴스 파일이 너무 큽니다.")
            root = ET.fromstring(archive.read(item))
            for fact in read_facts(root, company, labels):
                key = (
                    fact["stock"], fact["concept"], fact["period_type"], fact["start_date"], fact["end_date"],
                    tuple(sorted(fact["dims"].items())), tuple(sorted(fact["typed_dims"].items())),
                )
                if key not in facts or quality(fact) > quality(facts[key]):
                    facts[key] = fact
    if not facts:
        raise ValueError("XBRL에서 읽을 수 있는 fact가 없습니다.")
    return {"company": company, "labels": labels, "facts": list(facts.values())}
