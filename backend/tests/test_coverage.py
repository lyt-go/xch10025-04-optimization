"""年度普查覆盖核对口径与区段确认生命周期的领域规则测试。

运行：cd backend && WORKBENCH_DB=runtime/test.sqlite3 .venv/bin/python -m unittest tests.test_coverage -v
使用 unittest（环境未安装 pytest），每个用例用独立临时数据库，不污染运行库。
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path


class CoverageRuleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Store 是模块级单例，只在首次导入时读取 WORKBENCH_DB，
        # 因此整个测试类共用一个临时目录，用例间通过重建表+重新播种隔离。
        cls.tmp = tempfile.TemporaryDirectory()
        os.environ["WORKBENCH_DB"] = str(Path(cls.tmp.name) / "test.sqlite3")
        from app.store import store  # noqa: F401
        from app.services import SERVICES
        cls.services = SERVICES

    @classmethod
    def tearDownClass(cls) -> None:
        os.environ.pop("WORKBENCH_DB", None)
        cls.tmp.cleanup()

    def setUp(self) -> None:
        from contextlib import closing
        from app.seed import SEED_ROWS
        from app.store import store
        # 重建表并重新播种，保证每个用例都从干净种子数据开始
        with closing(store.connect()) as db, db:
            db.execute("DROP TABLE IF EXISTS modules")
            db.execute(
                "CREATE TABLE modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [(name, json.dumps(rows, ensure_ascii=False))
                 for name, rows in SEED_ROWS.items()],
            )
        self.census = self.services["population_census"]
        self.annual = self.services["annual_summary"]

    # ── 辅助 ──
    def census_row(self, entry_id: int) -> dict:
        return self.census.get_entry(entry_id)

    def action(self, service, entry_id: int, name: str):
        entry, message = service.run_action(entry_id, name)
        return entry, message

    def test_01_withdraw_only_freezes_that_segment(self):
        """甲段收回只冻结甲段：乙段独立确认仍有效，段间不连带。"""
        entry, msg = self.action(self.census, 8, "收回确认")
        self.assertIsNotNone(entry, msg)
        self.assertEqual(entry["status"], "需重查")
        self.assertTrue(entry["abnormal"])
        # 留痕：原核准日保留，收回信息可查
        self.assertEqual(entry["首次核准日"], "2026-06-20")
        self.assertTrue(entry["确认收回"])
        self.assertEqual(entry["确认收回"]["原核准日"], "2026-06-20")

        yi = self.census_row(9)
        self.assertEqual(yi["status"], "已确认")
        self.assertFalse(yi["abnormal"])
        self.assertIsNone(yi["确认收回"])

        nan = self.census_row(10)
        self.assertEqual(nan["status"], "已确认")

        # 非已确认状态不能重复收回
        again, message = self.action(self.census, 8, "收回确认")
        self.assertIsNone(again)
        self.assertIn("已确认", message)

    def test_02_recheck_then_reconfirm_requires_new_signature(self):
        """甲段重查后必须重新确认（轮次+1），不能用恢复别段的确认补齐。"""
        self.action(self.census, 8, "收回确认")
        # 需重查状态下普通「确认结果」被拒绝，必须走「重新确认」另签
        blocked, message = self.action(self.census, 8, "确认结果")
        self.assertIsNone(blocked)
        self.assertIn("重新确认", message)

        entry, msg = self.action(self.census, 8, "重新确认")
        self.assertIsNotNone(entry, msg)
        self.assertEqual(entry["status"], "已确认")
        self.assertEqual(entry["确认轮次"], 2)
        self.assertIsNone(entry["确认收回"])
        # 原核准日保留，最近核准日为新签日期，二者分别判断
        self.assertEqual(entry["首次核准日"], "2026-06-20")
        self.assertNotEqual(entry["最近核准日"], "2026-06-20")

    def test_03_withdrawn_segment_queryable(self):
        """种群普查侧能查到北区具体哪一段被收回，且可按物种/年份过滤。"""
        from app.services import coverage
        self.action(self.census, 8, "收回确认")
        withdrawn = coverage.list_withdrawn_segments(species="雪豹", year="2026")
        self.assertEqual(len(withdrawn), 1)
        self.assertEqual(withdrawn[0]["区段"], "北区甲段")
        self.assertEqual(withdrawn[0]["census_id"], 8)
        self.assertEqual(withdrawn[0]["原核准日"], "2026-06-20")
        self.assertEqual(coverage.list_withdrawn_segments(species="大熊猫"), [])

    def test_04_audit_rejects_prior_year_and_pending_census(self):
        """往年记录、待普查/已申请重查的普查都不能补足当年覆盖。"""
        # 新建一份覆盖雪豹的2026报告，走完整审核口径
        entry, missing = self.annual.create_entry({
            "报告年份": "2026年度", "覆盖物种": "雪豹", "主要发现": "测试",
            "数据总量": "10条", "保护建议": "加强巡护", "编制人": "王国栋",
            "报告状态": "编制中", "备注说明": "",
        })
        self.assertIsNotNone(entry, missing)
        report_id = entry["id"]
        ok, message = self.action(self.annual, report_id, "审核通过")
        self.assertIsNotNone(ok, message)
        credential = ok["审核凭据"]
        self.assertEqual(set(credential["物种凭据"]["雪豹"]["主用依据"].keys()),
                         {"role", "census_id", "目标物种", "普查区域", "区段", "所属分区",
                          "普查日期", "确认轮次", "首次核准日", "最近核准日"})

        # 中华穿山甲只有待普查记录（id=3），审核必须失败
        entry2, _ = self.annual.create_entry({
            "报告年份": "2026年度", "覆盖物种": "中华穿山甲", "主要发现": "测试",
            "数据总量": "1条", "保护建议": "加强监测", "编制人": "陈小东",
            "报告状态": "编制中", "备注说明": "",
        })
        failed, message = self.action(self.annual, entry2["id"], "审核通过")
        self.assertIsNone(failed)
        self.assertIn("中华穿山甲", message)
        self.assertIn("实际有效", message)

        # 2025年度报告无法用2026年的普查通过审核（同年口径）
        entry3, _ = self.annual.create_entry({
            "报告年份": "2025年度", "覆盖物种": "雪豹", "主要发现": "测试",
            "数据总量": "1条", "保护建议": "加强监测", "编制人": "李雪茹",
            "报告状态": "编制中", "备注说明": "",
        })
        failed, message = self.action(self.annual, entry3["id"], "审核通过")
        self.assertIsNone(failed)
        self.assertIn("2025", message)

    def test_05_path_a_publish_with_backup_segment(self):
        """情形一：甲段收回后，用原审核范围内仍合格的乙段当天续发。"""
        # 种子报告 #5 已审核，凭据为甲段主用、乙段备用
        self.action(self.census, 8, "收回确认")
        report = self.annual.get_entry(5)
        self.assertEqual(report["status"], "已审核")

        published, message = self.action(self.annual, 5, "发布报告")
        self.assertIsNotNone(published, message)
        self.assertEqual(published["status"], "已发布")
        receipt = published["发布回执"]
        adopted = receipt["采用依据"]["雪豹"]
        self.assertEqual(adopted["census_id"], 9)
        self.assertEqual(adopted["区段"], "北区乙段")
        # 发布回执写实际采用区段，且列明已收回甲段不可采用
        self.assertEqual(receipt["已收回不可采用区段"][0]["区段"], "北区甲段")
        self.assertIn("已收回", published["备注说明"])
        self.assertIn("北区甲段", published["备注说明"])

        # 发布时仍可回到审核凭据核对用了哪条普查
        self.assertIsNotNone(published["审核凭据"]["物种凭据"]["雪豹"])

    def test_06_path_b_return_then_reaudit_south_then_publish(self):
        """情形二：退回回核本次不得公开；编制人核准南区后重新审核再续发。"""
        # 构造凭据内甲乙两段均失效的情形：甲收回、乙也收回
        self.action(self.census, 8, "收回确认")
        self.action(self.census, 9, "收回确认")

        # 直接发布被拒绝，提示走退回回核
        blocked, message = self.action(self.annual, 5, "发布报告")
        self.assertIsNone(blocked)
        self.assertIn("退回回核", message)

        returned, message = self.action(self.annual, 5, "退回回核")
        self.assertIsNotNone(returned, message)
        self.assertEqual(returned["status"], "编制中")
        self.assertIsNone(returned["审核凭据"], "退回后审核凭据必须失效，本次不得公开")
        self.assertTrue(returned["abnormal"])
        self.assertIn("雪豹", returned["回核记录"]["待回核物种"])

        # 凭据缺失时发布也被拒绝
        blocked, message = self.action(self.annual, 5, "发布报告")
        self.assertIsNone(blocked)
        self.assertIn("审核凭据", message)

        # 编制人从种群普查打开南区确认并核准（此处南区原本已确认，
        # 模拟回核动作：重新提交报告并重新审核，新凭据纳入南区同年独立确认）
        submit, message = self.action(self.annual, 5, "提交报告")
        self.assertIsNotNone(submit, message)
        reaudited, message = self.action(self.annual, 5, "审核通过")
        self.assertIsNotNone(reaudited, message)
        credential = reaudited["审核凭据"]
        primary = credential["物种凭据"]["雪豹"]["主用依据"]
        self.assertEqual(primary["census_id"], 10)
        self.assertEqual(primary["区段"], "南区独立段")

        published, message = self.action(self.annual, 5, "发布报告")
        self.assertIsNotNone(published, message)
        self.assertEqual(published["发布回执"]["采用依据"]["雪豹"]["census_id"], 10)
        withdrawn_segments = published["发布回执"]["已收回不可采用区段"]
        self.assertEqual({item["census_id"] for item in withdrawn_segments}, {8, 9})

    def test_07_reapplied_segment_usable_only_after_new_confirmation(self):
        """甲段重新确认前不能补足覆盖；重新确认轮次+1后可再次作为依据。

        甲段收回只冻结甲段这一张确认，乙段的独立确认不被连带撤下。
        """
        self.action(self.census, 8, "收回确认")
        from app.services import coverage
        effective = coverage.effective_census_for_species("雪豹", "2026")
        # 甲段(#8)失效；乙段(#9)独立确认仍有效，与南区(#10)一起保留
        self.assertEqual({row["id"] for row in effective}, {9, 10})

        # 甲段重新确认（另签一次）后恢复有效，轮次递增
        self.action(self.census, 8, "重新确认")
        effective = coverage.effective_census_for_species("雪豹", "2026")
        self.assertEqual({row["id"] for row in effective}, {8, 9, 10})
        jia = self.census_row(8)
        self.assertEqual(jia["确认轮次"], 2)

    def test_07b_return_blocked_while_backup_segment_still_valid(self):
        """原审核核过的备用段仍合格时，不允许退回回核，应在原范围内续发。"""
        self.action(self.census, 8, "收回确认")
        blocked, message = self.action(self.annual, 5, "退回回核")
        self.assertIsNone(blocked)
        self.assertIn("发布报告", message)
        # 报告仍处于已审核状态，凭据未被清除
        self.assertEqual(self.annual.get_entry(5)["status"], "已审核")
        self.assertIsNotNone(self.annual.get_entry(5)["审核凭据"])

    def test_08_published_old_report_keeps_original_facts(self):
        """已发布旧报告保留原有核对事实，不被后续普查状态变化重验。"""
        # 情形一先发布
        self.action(self.census, 8, "收回确认")
        published, _ = self.action(self.annual, 5, "发布报告")
        self.assertEqual(published["status"], "已发布")
        snapshot_credential = published["审核凭据"]
        snapshot_receipt = published["发布回执"]

        # 发布后乙段又被收回，报告事实不变，且不能再对已发布报告执行退回
        self.action(self.census, 9, "收回确认")
        again = self.annual.get_entry(5)
        self.assertEqual(again["审核凭据"], snapshot_credential)
        self.assertEqual(again["发布回执"], snapshot_receipt)
        blocked, message = self.action(self.annual, 5, "退回回核")
        self.assertIsNone(blocked)
        self.assertIn("已发布", message)

    def test_09_each_species_needs_one_effective_census_on_audit(self):
        """多物种报告：每种物种都要有一条实际有效的普查依据，缺一即整体驳回。"""
        entry, _ = self.annual.create_entry({
            "报告年份": "2026年度",
            "覆盖物种": "雪豹/中华穿山甲",
            "主要发现": "测试", "数据总量": "2条", "保护建议": "建议",
            "编制人": "王国栋", "报告状态": "编制中", "备注说明": "",
        })
        failed, message = self.action(self.annual, entry["id"], "审核通过")
        self.assertIsNone(failed)
        self.assertIn("中华穿山甲", message)
        # 雪豹本身有有效依据，错误信息只点名缺失物种
        self.assertNotIn("雪豹", message)

    def test_10_apply_recheck_directly_on_confirmed_census(self):
        """已确认普查直接申请重查也立即失去覆盖资格并留痕。"""
        from app.services import coverage
        entry, _ = self.census.run_action(9, "申请重查")
        self.assertEqual(entry["status"], "需重查")
        self.assertTrue(entry["确认收回"])
        effective_ids = {
            row["id"] for row in coverage.effective_census_for_species("雪豹", "2026")
        }
        self.assertNotIn(9, effective_ids)


if __name__ == "__main__":
    unittest.main()
