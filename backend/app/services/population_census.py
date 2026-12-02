"""种群普查领域服务：L2链终点+L5链中间节点(栖息地→种群普查→数据分析)。
跨模块约束：普查区域→habitat_survey(调查区域)，目标物种→species_register(物种名称)。

区段确认生命周期：
待普查 → 已普查 → 已确认（核准日留痕、确认轮次=1）
已确认 ──收回确认──▶ 需重查（仅冻结这一张区段确认，保留原核准日并登记收回信息）
需重查 ──申请重查/重查完成后重新确认──▶ 已确认（确认轮次+1，须另签一次确认才能重新使用）
收回/重查只作用于单条普查记录，其他区段的独立确认不受连带影响。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from app.services import coverage
from app.services.base import BaseModuleService
from app.store import store


class PopulationCensusService(BaseModuleService):
    MODULE = "population_census"
    ENTITY = "普查记录"
    LIST_FIELDS = ["普查区域", "所属分区", "区段", "目标物种", "调查方法", "目击数量",
                   "置信区间", "普查人", "普查日期", "备注说明"]
    REQUIRED_FIELDS = ["普查区域", "目标物种", "调查方法"]
    STATUS_ORDER = ["待普查", "已普查", "已确认", "需重查"]
    ACTION_RULES = {
        "执行普查": "已普查",
        "确认结果": "已确认",
        "重新确认": "已确认",
        "申请重查": "需重查",
        "收回确认": "需重查",
    }
    NEGATIVE_ACTIONS = ["申请重查", "收回确认"]

    CROSS_VALIDATE = {
        "普查区域": ("habitat_survey", "调查区域", None),
        "目标物种": ("species_register", "物种名称", None),
    }

    ACTION_HOLD = {
        "action": "确认结果",
        "source": "genetic_sample",
        "match_field": "备注说明",
        "source_status": "待采集",
        "message": "该种群普查依赖遗传样本支持，请完成相关遗传样本采集后再确认普查结果",
    }

    def _run_action(self, entry_id: int, action: str):
        entry = self.get_entry(entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        region = str(entry.get("普查区域", ""))
        species_name = str(entry.get("目标物种", ""))
        today = date.today().isoformat()

        if action == "执行普查":
            if not entry.get("普查日期"):
                return None, "请先填写普查日期"
            # 检查对应栖息地调查是否完成
            habitat_rows = self.find_module_entities("habitat_survey", "调查区域", region)
            if habitat_rows and habitat_rows[0].get("status") == "待调查":
                return None, f"普查区域「{region}」的栖息地调查尚未开始，请先完成栖息地调查"

        if action in ("确认结果", "重新确认"):
            # 重新确认只针对进入重查的区段确认；确认结果只针对尚未确认的普查
            if action == "重新确认" and entry.get("status") != "需重查":
                return None, "只有进入重查（需重查）的区段确认才能重新确认"
            if action == "确认结果" and entry.get("status") == "需重查":
                return None, "该区段确认已进入重查，请使用「重新确认」另签一次确认"
            if int(str(entry.get("目击数量", "0"))) == 0:
                return None, "目击数量为0，请先执行普查并填写目击数量"
            if str(entry.get("置信区间", "")) == "—":
                return None, "请填写置信区间后再确认普查结果"

            # 种群数量趋势对比
            species_rows = self.find_module_entities("species_register", "物种名称", species_name)
            total_count = int(str(entry.get("目击数量", "0")))
            if species_rows:
                registered_pop = str(species_rows[0].get("种群数量", ""))
                if "约" not in registered_pop and registered_pop.isdigit():
                    reg_count = int(registered_pop)
                    if total_count < reg_count * 0.5:
                        entry["abnormal"] = True

            if action == "确认结果":
                # 首次核准：记录核准日与确认轮次
                entry[coverage.CONFIRM_ROUND_FIELD] = 1
                entry[coverage.FIRST_CONFIRMED_AT] = today
                entry[coverage.LAST_CONFIRMED_AT] = today
                entry[coverage.WITHDRAWN_FIELD] = None
            else:
                # 重查后须另签一次确认：轮次递增，原核准日保留，另记本次核准日，解除冻结
                entry[coverage.CONFIRM_ROUND_FIELD] = int(
                    entry.get(coverage.CONFIRM_ROUND_FIELD, 1)) + 1
                entry[coverage.LAST_CONFIRMED_AT] = today
                entry[coverage.WITHDRAWN_FIELD] = None

        if action == "申请重查":
            if not str(entry.get("备注说明", "")).strip():
                return None, "申请重查时请填写重查原因到备注字段"
            entry["abnormal"] = True
            # 已申请重查的普查立即失去覆盖资格，但不覆盖既有收回留痕
            if entry.get("status") == "已确认" and not entry.get(coverage.WITHDRAWN_FIELD):
                entry[coverage.WITHDRAWN_FIELD] = {
                    "收回时间": today,
                    "收回原因": str(entry.get("备注说明", "")).strip() or "申请重查",
                    "原核准日": entry.get(coverage.FIRST_CONFIRMED_AT, ""),
                }

        if action == "收回确认":
            # 只允许收回当前仍有效的区段确认；只冻结这一条记录，其他区段确认不受影响
            if entry.get("status") != "已确认" or coverage.is_withdrawn(entry):
                return None, "只有状态为「已确认」且未收回的区段确认才能收回"
            entry[coverage.WITHDRAWN_FIELD] = {
                "收回时间": today,
                "收回原因": str(entry.get("备注说明", "")).strip() or "普查员收回区段确认",
                "原核准日": entry.get(coverage.FIRST_CONFIRMED_AT, entry.get(coverage.LAST_CONFIRMED_AT, "")),
            }
            entry["abnormal"] = True

        entry["status"] = target
        entry["pending"] = target not in ("已确认", "需重查")
        return entry, f"{self.ENTITY}已{action}"

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [f for f in self.REQUIRED_FIELDS if not str(values.get(f, "")).strip()]
        if missing:
            return None, missing
        validation_errors = self._run_cross_validation(values)
        if validation_errors:
            return None, validation_errors
        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        # 新普查尚未确认，确认留痕字段初始为空
        entry[coverage.CONFIRM_ROUND_FIELD] = 0
        entry[coverage.FIRST_CONFIRMED_AT] = ""
        entry[coverage.LAST_CONFIRMED_AT] = ""
        entry[coverage.WITHDRAWN_FIELD] = None
        rows.append(entry)
        return entry, []
