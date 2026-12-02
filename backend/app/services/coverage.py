"""年度普查覆盖核验口径（年度总结 ↔ 种群普查共享领域规则）。

核对口径：
1. 只用「同年」普查：普查日期所在年份必须等于报告年份，往年记录不能补足当年覆盖；
2. 只认「同物种」：目标物种与年报覆盖物种精确匹配（按分隔符拆分后比较，不做子串包含）；
3. 只认「实际有效」的普查：状态为「已确认」且未被收回（未进入重查）。
   待普查、已普查未确认、需重查、已申请重查或已收回的确认一律不能作为覆盖依据；
4. 同一物种按普查记录去重，每条有效普查对应一个独立区段确认，
   形成年度审核凭据：第一条为主用依据，其余为备用依据；
5. 已发布的旧年度报告保留其发布时的核对事实，不做重新核验。
"""
from __future__ import annotations

from datetime import date
from typing import Any, Iterable

from app.store import store

CONFIRMED_STATUS = "已确认"
RECHECK_STATUS = "需重查"
# 普查确认被收回时记录收回信息的字段
WITHDRAWN_FIELD = "确认收回"
CONFIRM_ROUND_FIELD = "确认轮次"
FIRST_CONFIRMED_AT = "首次核准日"
LAST_CONFIRMED_AT = "最近核准日"
# 年报审核凭据 / 发布回执 / 回核记录字段
CREDENTIAL_FIELD = "审核凭据"
RECEIPT_FIELD = "发布回执"
RETURN_FIELD = "回核记录"


def report_year(report_year_value: Any) -> str:
    """从「报告年份」字段提取四位年份。无法识别时返回空串。"""
    text = str(report_year_value or "")
    for token in text.replace("　", " ").replace("年度", " ").replace("年", " ").split():
        if len(token) >= 4 and token[:4].isdigit():
            return token[:4]
    # 兜底：直接扫描前四位连续数字
    digits = "".join(ch for ch in text if ch.isdigit())
    return digits[:4] if len(digits) >= 4 else ""


def census_year(census_row: dict[str, Any]) -> str:
    """普查日期所在年份，兼容 YYYY-MM-DD / YYYY/MM/DD / 纯年份。"""
    text = str(census_row.get("普查日期", "")).strip()
    if not text:
        return ""
    normalized = text.replace("/", "-").replace(".", "-")
    head = normalized.split("-", 1)[0].strip()
    return head if len(head) == 4 and head.isdigit() else report_year(text)


def _date_rank(value: str) -> int:
    """把 YYYY-MM-DD 日期转为可排序整数，空值/异常值排到最后。"""
    text = str(value or "").strip().replace("/", "-").replace(".", "-")
    parts = text.split("-")
    if not parts or not parts[0].isdigit():
        return -1
    year = int(parts[0])
    month = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
    day = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
    return year * 10000 + month * 100 + day


def split_species(raw: Any) -> list[str]:
    """年报「覆盖物种」按 / 、 ， , 拆分去空白。"""
    return [part.strip() for part in str(raw or "").replace("，", "/").replace("、", "/")
            .replace(",", "/").split("/") if part.strip()]


def is_withdrawn(census_row: dict[str, Any]) -> bool:
    """区段确认是否已被收回：显式收回标记，或确认后进入需重查。"""
    withdrawn = census_row.get(WITHDRAWN_FIELD)
    if isinstance(withdrawn, dict) and withdrawn:
        return True
    return str(census_row.get("status", "")) == RECHECK_STATUS


def is_effective_confirmation(census_row: dict[str, Any], year: str) -> bool:
    """一条普查能否作为某年覆盖的实际有效依据。"""
    if str(census_row.get("status", "")) != CONFIRMED_STATUS:
        return False
    if is_withdrawn(census_row):
        return False
    if not year or census_year(census_row) != year:
        return False
    return True


def segment_label(census_row: dict[str, Any]) -> str:
    """区段标识：优先取结构化字段，否则回落到普查区域。"""
    zone = str(census_row.get("所属分区", "")).strip()
    segment = str(census_row.get("区段", "")).strip()
    region = str(census_row.get("普查区域", "")).strip()
    if zone and segment:
        # 区段名已含分区名（如「南区独立段」）时不再重复拼接
        return segment if zone in segment else f"{zone}{segment}"
    if segment:
        return segment
    return region or f"普查记录#{census_row.get('id')}"


def withdrawn_info(census_row: dict[str, Any]) -> dict[str, Any] | None:
    """返回被收回区段的可查询信息；未收回返回 None。"""
    withdrawn = census_row.get(WITHDRAWN_FIELD)
    if isinstance(withdrawn, dict) and withdrawn:
        return {
            "census_id": census_row.get("id"),
            "普查区域": census_row.get("普查区域", ""),
            "区段": segment_label(census_row),
            "目标物种": census_row.get("目标物种", ""),
            "收回时间": withdrawn.get("收回时间", ""),
            "收回原因": withdrawn.get("收回原因", ""),
            "原核准日": withdrawn.get("原核准日", census_row.get(FIRST_CONFIRMED_AT, "")),
        }
    return None


def _evidence(census_row: dict[str, Any], role: str) -> dict[str, Any]:
    return {
        "role": role,
        "census_id": census_row.get("id"),
        "目标物种": census_row.get("目标物种", ""),
        "普查区域": census_row.get("普查区域", ""),
        "区段": segment_label(census_row),
        "所属分区": census_row.get("所属分区", ""),
        "普查日期": census_row.get("普查日期", ""),
        "确认轮次": census_row.get(CONFIRM_ROUND_FIELD, 1),
        "首次核准日": census_row.get(FIRST_CONFIRMED_AT, ""),
        "最近核准日": census_row.get(LAST_CONFIRMED_AT, ""),
    }


def effective_census_for_species(species: str, year: str) -> list[dict[str, Any]]:
    """同年、同物种、实际有效的全部区段确认。

    排序：最近核准日新的在前（同日按普查 id 升序），
    使回核后新核准的区段确认在重建凭据时自然成为主用依据。
    """
    rows = store.rows("population_census")
    matched = [
        row for row in rows
        if str(row.get("目标物种", "")).strip() == species
        and is_effective_confirmation(row, year)
    ]
    return sorted(
        matched,
        # 最近核准日新的在前；同日则普查 id 小的在前（稳定、可预期）
        key=lambda row: (-_date_rank(str(row.get(LAST_CONFIRMED_AT, ""))), int(row.get("id", 0))),
    )


def coverage_map(species_list: Iterable[str], year: str) -> dict[str, list[dict[str, Any]]]:
    """按物种聚合有效普查，物种去重，保留区段确认的独立条目。"""
    result: dict[str, list[dict[str, Any]]] = {}
    for species in dict.fromkeys(species_list):
        result[species] = effective_census_for_species(species, year)
    return result


def build_audit_credential(report: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    """按新口径生成年度审核凭据。

    返回 (凭据, 缺失物种列表)：每个覆盖物种都至少有一条实际有效的同年普查时，
    凭据才完整；否则返回 None 并给出无法补足当年覆盖的物种。
    """
    year = report_year(report.get("报告年份"))
    species_list = split_species(report.get("覆盖物种"))
    if not species_list:
        return None, []
    if not year:
        return None, list(species_list)

    coverage = coverage_map(species_list, year)
    missing = [sp for sp in species_list if not coverage[sp]]
    if missing:
        return None, missing

    species_credentials = {}
    for species in species_list:
        rows = coverage[species]
        primary = rows[0]
        species_credentials[species] = {
            "主用依据": _evidence(primary, "主用依据"),
            "备用依据": [_evidence(row, "备用依据") for row in rows[1:]],
            "有效普查条数": len(rows),
        }
    credential = {
        "报告年份": year,
        "核验口径": "同年同物种、状态已确认且未收回的种群普查，按物种去重形成",
        "核验时间": date.today().isoformat(),
        "物种凭据": species_credentials,
    }
    return credential, []


def current_effective_evidence(credential: dict[str, Any], species: str, year: str) -> dict[str, Any] | None:
    """在原审核凭据范围内找出当前仍合格的普查依据（优先主用，其次备用）。"""
    detail = credential.get("物种凭据", {}).get(species)
    if not detail:
        return None
    effective_ids = {row.get("id") for row in effective_census_for_species(species, year)}
    ordered = [detail.get("主用依据", {})] + list(detail.get("备用依据", []))
    for item in ordered:
        if item and item.get("census_id") in effective_ids:
            fresh = store.find("population_census", int(item["census_id"]))
            return _evidence(fresh, item.get("role", "备用依据")) if fresh else item
    return None


def list_withdrawn_segments(species: str | None = None, year: str | None = None) -> list[dict[str, Any]]:
    """种群普查侧查询：哪些具体区段确认被收回（可按物种/年份过滤）。"""
    result = []
    for row in store.rows("population_census"):
        info = withdrawn_info(row)
        if info is None:
            continue
        if species and info["目标物种"] != species:
            continue
        if year and census_year(row) != year:
            continue
        result.append(info)
    return result
