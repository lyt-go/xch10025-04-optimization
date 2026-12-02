"""年度总结领域服务：L1链终点+L8链终点(迁徙+研究成果→年度总结)。汇总多模块数据生成年度报告。

覆盖核对口径（见 app.services.coverage）：
- 审核通过时按「同年 + 同物种 + 已确认且未收回」的种群普查逐物种去重核验，
  每个覆盖物种都要有至少一条实际有效的普查依据，凭据随报告留痕；
- 往年普查、待普查/已普查未确认、已申请重查或被收回的区段确认均不能补足当年覆盖；
- 发布前复核凭据：主用区段被收回时，可在原审核凭据范围内改用仍合格的备用区段续发；
  凭据已无合格普查的报告只能「退回回核」，由编制人从普查侧补核后再续发；
- 已发布的旧报告保留发布时的核对事实，不重新核验。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from app.services import coverage
from app.services.base import BaseModuleService
from app.store import store


class AnnualSummaryService(BaseModuleService):
    MODULE = "annual_summary"
    ENTITY = "总结报告"
    LIST_FIELDS = ["报告年份", "覆盖物种", "主要发现", "数据总量", "保护建议", "编制人", "报告状态", "备注说明"]
    REQUIRED_FIELDS = ["报告年份", "覆盖物种", "主要发现"]
    STATUS_ORDER = ["编制中", "已提交", "已审核", "已发布"]
    ACTION_RULES = {
        "提交报告": "已提交",
        "审核通过": "已审核",
        "退回回核": "编制中",
        "发布报告": "已发布",
    }
    NEGATIVE_ACTIONS = ["退回回核"]

    # ── 覆盖核验辅助 ──
    def _year(self, entry: dict[str, Any]) -> str:
        return coverage.report_year(entry.get("报告年份"))

    def _species_list(self, entry: dict[str, Any]) -> list[str]:
        return coverage.split_species(entry.get("覆盖物种"))

    def _withdrawn_segments_in_scope(self, entry: dict[str, Any]) -> list[dict[str, Any]]:
        """本报告覆盖物种在报告年份内被收回的具体区段（供报告说明与发布回执使用）。"""
        year = self._year(entry)
        result: list[dict[str, Any]] = []
        for species in self._species_list(entry):
            result.extend(coverage.list_withdrawn_segments(species=species, year=year or None))
        # 去重，按普查 id 排序
        unique = {item["census_id"]: item for item in result}
        return [unique[key] for key in sorted(unique)]

    def _withdrawn_note(self, entry: dict[str, Any]) -> str:
        segments = self._withdrawn_segments_in_scope(entry)
        if not segments:
            return ""
        parts = [
            f"{item['目标物种']}·{item['区段']}（普查#{item['census_id']}，原核准日{item['原核准日']}，"
            f"{item['收回时间']}收回）已不能作为本年度覆盖依据"
            for item in segments
        ]
        return "已收回区段（不可采用）：" + "；".join(parts) + "。"

    def _run_action(self, entry_id: int, action: str):
        entry = self.get_entry(entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        if action == "提交报告":
            if not str(entry.get("数据总量", "")).strip():
                return None, "请先填写数据总量"
            if not str(entry.get("保护建议", "")).strip():
                return None, "请先填写保护建议"

        if action == "审核通过":
            species_list = self._species_list(entry)
            if not species_list:
                return None, "覆盖物种为空，请填写至少一个物种"
            # 新核对口径：同年同物种、已确认且未收回的普查按物种去重核验
            credential, missing = coverage.build_audit_credential(entry)
            if missing:
                year = self._year(entry) or "当年"
                return None, (
                    f"以下物种缺少{year}实际有效的种群普查依据（往年记录、待普查/需重查/已收回确认"
                    f"均不能补足当年覆盖）：{'、'.join(missing)}"
                )
            entry[coverage.CREDENTIAL_FIELD] = credential
            entry[coverage.RETURN_FIELD] = None
            entry[coverage.RECEIPT_FIELD] = None

        if action == "退回回核":
            # 仅未发布的报告可退回；本次不得公开，由编制人回核普查后重新提交/审核再发布
            if entry.get("status") == "已发布":
                return None, "已发布报告不能退回回核"
            # 退回的前提：原审核凭据（含备用段）范围内已无合格依据。
            # 若仍有原审核核过且仍有效的区段，应在原范围内续发，不走退回。
            exhausted = self._credential_scope_exhausted(entry)
            if not exhausted:
                return None, ("原审核凭据范围内仍有实际有效的区段确认，应使用「发布报告」按仍合格的"
                              "备用区段续发，无需退回回核")
            entry[coverage.RETURN_FIELD] = {
                "退回时间": date.today().isoformat(),
                "退回原因": "原审核凭据（含备用区段）已无实际有效的同年普查依据，需编制人从种群普查补核后再续发",
                "待回核物种": exhausted,
                "已收回区段": self._withdrawn_segments_in_scope(entry),
            }
            # 凭据随退回失效：必须重新走「审核通过」按新口径重建凭据，本次不得公开
            entry[coverage.CREDENTIAL_FIELD] = None
            entry[coverage.RECEIPT_FIELD] = None
            entry["abnormal"] = True

        if action == "发布报告":
            message = self._publish(entry)
            if message is not None:
                return None, message

        entry["status"] = target
        entry["pending"] = target not in ("已发布", "已审核")
        if action != "退回回核":
            entry["abnormal"] = False
        return entry, f"{self.ENTITY}已{action}"

    def _species_without_effective_census(self, entry: dict[str, Any]) -> list[str]:
        year = self._year(entry)
        return [
            sp for sp in self._species_list(entry)
            if not coverage.effective_census_for_species(sp, year)
        ]

    def _credential_scope_exhausted(self, entry: dict[str, Any]) -> list[str]:
        """原审核凭据范围内已无合格普查的物种（备用段也失效时才列入）。"""
        year = self._year(entry)
        credential = entry.get(coverage.CREDENTIAL_FIELD)
        if not isinstance(credential, dict):
            return self._species_without_effective_census(entry)
        exhausted: list[str] = []
        for sp in self._species_list(entry):
            if coverage.current_effective_evidence(credential, sp, year) is None:
                exhausted.append(sp)
        return exhausted

    def _publish(self, entry: dict[str, Any]) -> str | None:
        """发布前复核审核凭据，返回 None 表示可以发布，否则返回拒绝原因。"""
        year = self._year(entry)
        species_list = self._species_list(entry)
        credential = entry.get(coverage.CREDENTIAL_FIELD)
        if not isinstance(credential, dict):
            return ("报告缺少年度审核凭据，请先按同年普查覆盖口径完成「审核通过」后再发布；"
                    "往年记录和已申请重查的普查不能补足当年覆盖")

        adopted: dict[str, dict[str, Any]] = {}
        unsupported: list[str] = []
        for sp in species_list:
            evidence = coverage.current_effective_evidence(credential, sp, year)
            if evidence is None:
                unsupported.append(sp)
                continue
            adopted[sp] = evidence

        if unsupported:
            return (
                "审核凭据中以下物种已无实际有效的同年普查依据，不能发布："
                f"{'、'.join(unsupported)}。请使用「退回回核」，由编制人从种群普查打开对应确认"
                "并核准后再续发；已收回区段不得作为发布依据"
            )

        receipt = {
            "发布时间": date.today().isoformat(),
            "报告年份": year,
            "采用依据": {
                sp: {
                    "census_id": evidence["census_id"],
                    "区段": evidence["区段"],
                    "所属分区": evidence["所属分区"],
                    "普查区域": evidence["普查区域"],
                    "确认轮次": evidence["确认轮次"],
                    "最近核准日": evidence["最近核准日"],
                    "凭据角色": evidence["role"],
                }
                for sp, evidence in adopted.items()
            },
            "已收回不可采用区段": self._withdrawn_segments_in_scope(entry),
        }
        entry[coverage.RECEIPT_FIELD] = receipt
        # 报告说明：两种发布情形都必须写明已收回的甲段等区段不能采用
        withdrawn_note = self._withdrawn_note(entry)
        if withdrawn_note:
            existing = str(entry.get("备注说明", "")).strip()
            entry["备注说明"] = (
                f"{existing}\n{withdrawn_note}" if existing and withdrawn_note not in existing
                else (existing or withdrawn_note)
            )
        return None

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [f for f in self.REQUIRED_FIELDS if not str(values.get(f, "")).strip()]
        if missing:
            return None, missing
        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        entry[coverage.CREDENTIAL_FIELD] = None
        entry[coverage.RECEIPT_FIELD] = None
        entry[coverage.RETURN_FIELD] = None
        rows.append(entry)
        return entry, []
