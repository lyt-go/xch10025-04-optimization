"""端到端业务场景验证：通过真实 HTTP 接口走通两种续办情形与全部核对口径。

运行：python tests/e2e_scenario.py（服务已在 127.0.0.1:8000 监听时）
脚本会通过专用重置接口恢复种子数据，两个情形各自从干净状态开始。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000/api"
PASS, FAIL = "✅", "❌"
failures: list[str] = []


def call(method: str, path: str, payload: dict | None = None):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def action(module: str, entry_id: int, name: str):
    return call("POST", f"/{module}/{entry_id}/actions", {"action": name})


def check(label: str, condition: bool, detail: str = "") -> None:
    mark = PASS if condition else FAIL
    print(f"{mark} {label}" + (f" —— {detail}" if detail else ""))
    if not condition:
        failures.append(label)


def assert_snow_leopard_segments_initial():
    _, rows = call("GET", "/population_census?size=200")
    for item in rows["items"]:
        if item.get("目标物种") == "雪豹" and item["id"] in (8, 9, 10):
            check(f"普查#{item['id']} {item.get('区段')} 初始已确认、轮次1",
                  item["status"] == "已确认" and item.get("确认轮次") == 1,
                  f"status={item['status']} round={item.get('确认轮次')}")


def scenario_a_backup_segment():
    """情形一：甲段收回，原审核范围内乙段仍合格，当天按乙段证据发布。"""
    print("\n========== 情形一：原审核范围内备用段续发 ==========")
    assert_snow_leopard_segments_initial()
    _, report5 = call("GET", "/annual_summary/5")
    check("年报#5已审核且持有凭据（甲主用、乙备用）",
          report5["status"] == "已审核"
          and report5["审核凭据"]["物种凭据"]["雪豹"]["主用依据"]["census_id"] == 8
          and report5["审核凭据"]["物种凭据"]["雪豹"]["备用依据"][0]["census_id"] == 9)

    _, withdrawn = action("population_census", 8, "收回确认")
    check("收回甲段：状态需重查、原核准日保留、收回信息可查",
          withdrawn["ok"] and withdrawn["entry"]["status"] == "需重查"
          and withdrawn["entry"]["首次核准日"] == "2026-06-20"
          and bool(withdrawn["entry"]["确认收回"]), withdrawn["message"])
    _, yi = call("GET", "/population_census/9")
    check("乙段独立确认未被连带撤下", yi["status"] == "已确认" and not yi.get("确认收回"))

    _, blocked_return = action("annual_summary", 5, "退回回核")
    check("备用段仍合格时退回被拒，要求在原范围内续发",
          not blocked_return["ok"], blocked_return["message"])

    _, published = action("annual_summary", 5, "发布报告")
    check("情形一当天发布成功", published["ok"], published["message"])
    receipt = published["entry"]["发布回执"]
    check("发布回执写实际采用区段=北区乙段(#9)",
          receipt["采用依据"]["雪豹"]["census_id"] == 9
          and receipt["采用依据"]["雪豹"]["区段"] == "北区乙段")
    check("回执列明甲段已收回不可采用",
          receipt["已收回不可采用区段"][0]["census_id"] == 8)
    check("报告备注说明已收回甲段不能采用",
          "北区甲段" in published["entry"]["备注说明"]
          and "已收回" in published["entry"]["备注说明"])
    check("发布后仍可回到审核凭据核对普查来源",
          published["entry"]["审核凭据"]["物种凭据"]["雪豹"]["主用依据"]["census_id"] == 8)

    # 甲段重查后另签一次才能重新使用
    _, wrong = action("population_census", 8, "确认结果")
    check("重查态普通确认被拒，须重新确认", not wrong["ok"], wrong["message"])
    _, reconfirmed = action("population_census", 8, "重新确认")
    check("重新确认轮次=2、原核准日保留、新核准日另记",
          reconfirmed["entry"]["确认轮次"] == 2
          and reconfirmed["entry"]["首次核准日"] == "2026-06-20"
          and reconfirmed["entry"]["最近核准日"] != "2026-06-20"
          and reconfirmed["entry"]["确认收回"] is None)

    # 已发布旧报告保留原有核对事实
    _, republish = action("annual_summary", 5, "退回回核")
    check("已发布报告不可退回", not republish["ok"], republish["message"])
    _, again = call("GET", "/annual_summary/5")
    check("旧报告回执与凭据保持发布时事实",
          again["status"] == "已发布" and again["发布回执"] == receipt)


def scenario_b_return_and_reaudit():
    """情形二：原审核范围（甲乙段）全部失效，退回回核，核准南区后续发。"""
    print("\n========== 情形二：退回回核后核准南区再续发 ==========")
    assert_snow_leopard_segments_initial()
    _, report5 = call("GET", "/annual_summary/5")
    check("年报#5已审核，凭据范围仅甲段主用+乙段备用（未含南区）",
          report5["status"] == "已审核"
          and [report5["审核凭据"]["物种凭据"]["雪豹"]["主用依据"]["census_id"]]
          + [x["census_id"] for x in report5["审核凭据"]["物种凭据"]["雪豹"]["备用依据"]]
          == [8, 9])

    # 原审核范围内两段确认先后被收回（南区独立确认始终不受影响）
    action("population_census", 8, "收回确认")
    _, withdraw_yi = action("population_census", 9, "收回确认")
    check("乙段同样可单独收回、留痕原核准日",
          withdraw_yi["ok"] and withdraw_yi["entry"]["确认收回"]["原核准日"] == "2026-06-21")
    _, nan = call("GET", "/population_census/10")
    check("南区同年独立确认未受影响", nan["status"] == "已确认" and not nan.get("确认收回"))

    _, cannot_publish = action("annual_summary", 5, "发布报告")
    check("凭据范围耗尽时发布被拒并指引退回回核",
          not cannot_publish["ok"] and "退回回核" in cannot_publish["message"],
          cannot_publish["message"])

    _, returned = action("annual_summary", 5, "退回回核")
    check("退回成功：回编制中、凭据失效本次不得公开、回核记录点名雪豹与甲乙段",
          returned["ok"] and returned["entry"]["status"] == "编制中"
          and returned["entry"]["审核凭据"] is None
          and "雪豹" in returned["entry"]["回核记录"]["待回核物种"]
          and {x["census_id"] for x in returned["entry"]["回核记录"]["已收回区段"]} == {8, 9},
          returned["message"])

    _, no_credential = action("annual_summary", 5, "发布报告")
    check("无审核凭据不得公开", not no_credential["ok"], no_credential["message"])

    # 编制人从种群普查侧回核：南区确认本就有效，重新提交并按新口径审核
    _, submit = action("annual_summary", 5, "提交报告")
    check("重新提交报告", submit["ok"], submit["message"])
    _, reaudited = action("annual_summary", 5, "审核通过")
    primary = reaudited["entry"]["审核凭据"]["物种凭据"]["雪豹"]["主用依据"]
    check("重新审核通过，南区同年独立确认成为主用依据",
          reaudited["ok"] and primary["census_id"] == 10
          and primary["区段"] == "南区独立段", reaudited.get("message", ""))

    _, final_pub = action("annual_summary", 5, "发布报告")
    check("核准后续发成功，回执实际采用南区",
          final_pub["ok"]
          and final_pub["entry"]["发布回执"]["采用依据"]["雪豹"]["census_id"] == 10,
          final_pub["message"])
    check("续发回执仍标注甲乙段已收回不可采用",
          {x["census_id"] for x in final_pub["entry"]["发布回执"]["已收回不可采用区段"]}
          == {8, 9})
    check("报告备注同时写明甲乙段不能采用",
          "北区甲段" in final_pub["entry"]["备注说明"]
          and "北区乙段" in final_pub["entry"]["备注说明"])


def scenario_c_audit_caliber():
    """核对口径：同年同物种、已确认未收回；往年/待普查/重查均不能补足。"""
    print("\n========== 核对口径：同年去重核验 ==========")
    _, created = call("POST", "/annual_summary", {"values": {
        "报告年份": "2026年度", "覆盖物种": "中华穿山甲", "主要发现": "测试",
        "数据总量": "1条", "保护建议": "加强监测", "编制人": "陈小东",
        "报告状态": "编制中", "备注说明": ""}})
    _, rejected = action("annual_summary", created["entry"]["id"], "审核通过")
    check("仅待普查的物种审核被驳回",
          not rejected["ok"] and "中华穿山甲" in rejected["message"], rejected["message"])

    _, old = call("POST", "/annual_summary", {"values": {
        "报告年份": "2025年度", "覆盖物种": "雪豹", "主要发现": "测试",
        "数据总量": "1条", "保护建议": "建议", "编制人": "李雪茹",
        "报告状态": "编制中", "备注说明": ""}})
    _, old_rejected = action("annual_summary", old["entry"]["id"], "审核通过")
    check("2025年报不能用2026年普查通过（往年记录无效）",
          not old_rejected["ok"] and "2025" in old_rejected["message"],
          old_rejected["message"])

    # 多物种缺一即整体驳回；通过后每物种都有结构化凭据
    _, multi = call("POST", "/annual_summary", {"values": {
        "报告年份": "2026年度", "覆盖物种": "雪豹/中华穿山甲", "主要发现": "测试",
        "数据总量": "2条", "保护建议": "建议", "编制人": "王国栋",
        "报告状态": "编制中", "备注说明": ""}})
    _, multi_rejected = action("annual_summary", multi["entry"]["id"], "审核通过")
    check("多物种报告仅点名缺失物种、整体驳回",
          not multi_rejected["ok"] and "中华穿山甲" in multi_rejected["message"]
          and "雪豹" not in multi_rejected["message"], multi_rejected["message"])

    _, ok_report = call("POST", "/annual_summary", {"values": {
        "报告年份": "2026年度", "覆盖物种": "雪豹", "主要发现": "测试",
        "数据总量": "5条", "保护建议": "建议", "编制人": "王国栋",
        "报告状态": "编制中", "备注说明": ""}})
    _, audited = action("annual_summary", ok_report["entry"]["id"], "审核通过")
    evidence = audited["entry"]["审核凭据"]["物种凭据"]["雪豹"]
    check("审核成功时每物种均有实际有效普查依据并按区段去重",
          audited["ok"] and evidence["有效普查条数"] == 3
          and {evidence["主用依据"]["census_id"],
               *(x["census_id"] for x in evidence["备用依据"])} == {8, 9, 10},
          audited.get("message", ""))


if __name__ == "__main__":
    def reset():
        status, body = call("POST", "/testing/reset")
        assert status == 200 and body.get("ok"), body

    reset()
    scenario_a_backup_segment()
    reset()
    scenario_b_return_and_reaudit()
    reset()
    scenario_c_audit_caliber()
    print(f"\n{'='*56}")
    if failures:
        print(f"{FAIL} 共 {len(failures)} 项失败：{failures}")
        raise SystemExit(1)
    print(f"{PASS} 全部端到端场景通过")
