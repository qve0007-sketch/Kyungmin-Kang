from decimal import Decimal

from dart_compare.periods import ANNUAL
from dart_compare.xbrl import CLASS_AXIS, COST_AXIS, PPE, label

PERIOD_LABELS = {"instant": "기말잔액", "duration": "당기 누계"}
MAJOR_CONCEPTS = (
    PPE, "Assets", "Liabilities", "Equity", "Revenue", "RevenueFromContractsWithCustomers",
    "ProfitLossFromOperatingActivities", "OperatingIncomeLoss", "OperatingProfitLoss", "ProfitLoss",
    "CurrentAssets", "CurrentLiabilities", "NoncurrentAssets", "NoncurrentLiabilities",
    "CashAndCashEquivalents", "Inventories", "TradeAndOtherCurrentReceivables",
    "IntangibleAssetsOtherThanGoodwill", "CostOfSales", "GrossProfit", "ProfitLossBeforeTax",
    "CashFlowsFromUsedInOperatingActivities", "CashFlowsFromUsedInInvestingActivities",
    "CashFlowsFromUsedInFinancingActivities",
)
MAJOR_ORDER = {name: order for order, name in enumerate(MAJOR_CONCEPTS)}
MOVEMENTS = (
    ("사업결합", ("businesscombinations", "사업결합")),
    ("취득", ("addition", "acquisition", "취득", "증가")),
    ("처분", ("disposal", "derecognition", "retirement", "처분", "제각")),
    ("감가상각", ("depreciation", "감가상각")),
    ("손상", ("impairment", "손상")),
    ("대체", ("transfer", "reclassification", "대체", "재분류")),
    ("환율", ("exchangedifference", "foreigncurrency", "환율", "환산")),
    ("재평가", ("revaluation", "재평가")),
    ("기타 변동", ("otherchanges", "othermovements", "기타변동")),
)


def period_matches(fact, year, period_type, period_end):
    return (
        fact["period_type"] == period_type and fact["end_date"] == period_end
        and (period_type == "instant" or fact["start_date"] == f"{year}-01-01")
    )


def comparable(fact, year, basis, period_type, period_end):
    return (
        fact["amount"] is not None and fact["unit"] == "KRW"
        and fact["basis"] == basis and not fact["other_dims"]
        and period_matches(fact, year, period_type, period_end)
    )


def account_amount(fact, concept, axis):
    dims = fact["dims"]
    if fact["concept"] != concept:
        return False
    if concept != PPE:
        return CLASS_AXIS not in dims and COST_AXIS not in dims
    if axis == CLASS_AXIS:
        return dims.get(COST_AXIS) in {None, "CarryingAmountMember"}
    return CLASS_AXIS not in dims


def choose(rows: dict, key, fact):
    if key not in rows:
        rows[key] = fact["amount"]
    elif rows[key] != fact["amount"]:
        if rows[key] is None or Decimal(rows[key]) != Decimal(fact["amount"]):
            # Two distinct values at the same comparison coordinate are ambiguous.
            rows[key] = None


def matrix(reports, year, concept, basis, axis, period=ANNUAL):
    columns = [report["company"] for report in reports]
    period_end = period.end_date(year).isoformat()
    period_type = "instant"
    if concept != PPE and all(
        any(account_amount(fact, concept, axis) and comparable(fact, year, basis, "duration", period_end)
            for fact in report["facts"])
        for report in reports
    ) and not all(
        any(account_amount(fact, concept, axis) and comparable(fact, year, basis, "instant", period_end)
            for fact in report["facts"])
        for report in reports
    ):
        period_type = "duration"
    balances = {}
    changes = {}
    names = {}
    movement_names = {}
    for report in reports:
        stock = report["company"]["stock"]
        repeated_classes = set()
        for fact in report["facts"]:
            dims = fact["dims"]
            member = dims.get(axis, "")
            if account_amount(fact, concept, axis) and comparable(fact, year, basis, period_type, period_end):
                total = label(concept, report["labels"]) if concept != PPE else "합계" if axis == CLASS_AXIS else "장부금액"
                name = label(member, report["labels"]) if member else total
                # DART can repeat a company extension in separate note tables under different member IDs.
                stem, separator, _ = member.partition("MemberOfPropertyPlantAndEquipmentMemberOf")
                if axis == CLASS_AXIS and separator:
                    identity = (stem, name, Decimal(fact["amount"]))
                    if identity in repeated_classes:
                        continue
                    repeated_classes.add(identity)
                names.setdefault(member, name)
                choose(balances, (member, stock), fact)
            if concept != PPE or axis != CLASS_AXIS or not comparable(fact, year, basis, "duration", period_end):
                continue
            if dims.get(COST_AXIS) not in {None, "CarryingAmountMember"}:
                continue
            movement = movement_kind(fact)
            if movement is None:
                continue
            movement_key = (movement, fact["concept"], member)
            movement_names.setdefault(movement_key, {
                "category": movement, "concept": fact["concept"],
                "label": fact["label"] if fact["label"] != fact["concept"] else movement,
                "member": member or None,
                "member_label": label(member, report["labels"]) if member else "합계",
            })
            choose(changes, (movement_key, stock), fact)
    rows = [
        {"member": member or None, "label": names[member],
         "values": {company["stock"]: balances.get((member, company["stock"])) for company in columns}}
        for member in sorted(names, key=lambda item: (bool(item), names[item]))
    ]
    orders = {name: index for index, (name, _) in enumerate(MOVEMENTS)}
    movements = [
        {**movement_names[key], "values": {company["stock"]: changes.get((key, company["stock"])) for company in columns}}
        for key in sorted(movement_names, key=lambda item: (orders[item[0]], bool(item[2]), item[2], item[1]))
    ]
    concept_labels = next((report["labels"] for report in reports if concept in report["labels"]), {})
    return {"year": year, "basis": basis, "concept": concept,
            "label": label(concept, concept_labels),
            "period_type": period_type, "period_label": PERIOD_LABELS[period_type],
            "axis": axis, "companies": columns, "rows": rows, "movements": movements, **period.metadata(year)}


def movement_kind(fact):
    concept = fact["concept"]
    if concept == PPE or concept.startswith(("Accumulated", "GrossCarryingAmount")):
        return None
    if CLASS_AXIS not in fact["dims"] and PPE not in concept and "유형자산" not in fact["label"].replace(" ", ""):
        return None
    wording = (concept + fact["label"]).lower().replace(" ", "")
    if "OtherThanThroughBusinessCombinations" in concept:
        return "취득"
    for name, tokens in MOVEMENTS:
        if any(token in wording for token in tokens):
            return name
    # Retain unfamiliar company extensions reported on the reconciliation's asset-class axis.
    return "기타 변동" if CLASS_AXIS in fact["dims"] else None


def common_concepts(reports, year, basis=None, period=ANNUAL):
    available = []
    period_end = period.end_date(year).isoformat()
    for report in reports:
        available.append({
            (fact["concept"], fact["period_type"]): fact["label"] for fact in report["facts"]
            if fact["period_type"] in {"instant", "duration"}
            and account_amount(fact, fact["concept"], CLASS_AXIS)
            and (fact["concept"] != PPE or fact["period_type"] == "instant")
            and comparable(fact, year, basis or fact["basis"], fact["period_type"], period_end)
        })
    if not available:
        return []
    keys = set.intersection(*(set(items) for items in available))
    labels = {}
    for key in sorted(keys):
        concept = key[0]
        name = next((items[key] for items in available if items[key] != concept), concept)
        if name != concept or concept not in labels:
            labels[concept] = name
    return [
        {"concept": concept, "label": labels[concept]}
        for concept in sorted(labels, key=lambda name: (MAJOR_ORDER.get(name, len(MAJOR_ORDER)), labels[name], name))
    ]
