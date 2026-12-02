"""跨模块数据关联与业务链分析接口。"""
from __future__ import annotations

from fastapi import APIRouter, Query, Path, HTTPException

from app.store import store
from app.services import service_for, SERVICES
from app.services import coverage

router = APIRouter(prefix="/api/cross", tags=["跨模块分析"])


@router.get("/data-links")
def list_data_links() -> dict:
    """返回系统中所有跨模块数据链路。
    
    每条链路为一个有向数据流：source_module → target_module，附带关联说明。
    """
    links = [
        {"id": "L1", "name": "物种→设备→位置→迁徙→年度总结",
         "source": "species_register", "target": "annual_summary", "length": 5,
         "nodes": ["species_register","tracking_device","location_record","migration_track","annual_summary"],
         "desc": "物种登记后选择佩戴设备，设备回传位置数据，绘制迁徙路线，汇总年度总结"},
        {"id": "L2", "name": "救护→遗传→种群普查",
         "source": "rescue_record", "target": "population_census", "length": 3,
         "nodes": ["rescue_record","genetic_sample","population_census"],
         "desc": "救护个体采集遗传样本，用于种群普查中的分子鉴定"},
        {"id": "L3", "name": "巡护→威胁评估→公众宣教",
         "source": "patrol_record", "target": "public_education", "length": 3,
         "nodes": ["patrol_record","threat_assessment","public_education"],
         "desc": "巡护发现威胁后评估影响范围，生成针对性的公众宣教材料"},
        {"id": "L4", "name": "装备管理→追踪设备+巡护",
         "source": "equipment_mgmt", "target": "patrol_record", "length": 2,
         "nodes": ["equipment_mgmt","tracking_device","patrol_record"],
         "desc": "装备管理确保追踪设备和巡护装备处于可用状态"},
        {"id": "L5", "name": "栖息地→种群普查→数据分析",
         "source": "habitat_survey", "target": "data_analysis", "length": 3,
         "nodes": ["habitat_survey","population_census","data_analysis"],
         "desc": "栖息地调查为种群普查提供采样方案，汇总后分析栖息地-种群关系"},
        {"id": "L6", "name": "行为观测→数据分析",
         "source": "behavior_observe", "target": "data_analysis", "length": 2,
         "nodes": ["behavior_observe","data_analysis"],
         "desc": "行为观测数据为数据分析提供行为模式输入"},
        {"id": "L7", "name": "影像档案→研究成果",
         "source": "photo_archive", "target": "research_output", "length": 2,
         "nodes": ["photo_archive","research_output"],
         "desc": "影像档案作为研究成果的佐证材料"},
        {"id": "L8", "name": "合作项目→研究成果→年度总结",
         "source": "cooperation_project", "target": "annual_summary", "length": 3,
         "nodes": ["cooperation_project","research_output","annual_summary"],
         "desc": "合作项目产出研究成果，纳入年度总结报告"},
    ]
    return {"links": links, "total": len(links)}


@router.get("/references/{module}")
def module_references(module: str = Path(description="模块key")) -> dict:
    """获取指定模块在所有跨模块链路中的上下游关系。"""
    link_data = list_data_links()["links"]
    upstream, downstream = [], []
    for link in link_data:
        nodes = link["nodes"]
        if module in nodes:
            idx = nodes.index(module)
            if idx > 0:
                upstream.append({"module": nodes[idx-1], "link_id": link["id"], "desc": link["desc"]})
            if idx < len(nodes) - 1:
                downstream.append({"module": nodes[idx+1], "link_id": link["id"], "desc": link["desc"]})
    return {"module": module, "upstream": upstream, "downstream": downstream}


@router.get("/entity-trace/{module}/{entry_id}")
def trace_entity(module: str, entry_id: int) -> dict:
    """追溯一条记录在跨模块链路中的关联实体。

    从指定模块的某条记录出发，自动发现上下游关联实体。
    例如：查询 species_register/1 会显示关联的 tracking_device、location_record 等。
    """
    entry = store.find(module, entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"模块 {module} 中未找到记录 {entry_id}")

    traces = []
    entity_name = entry.get("物种名称") or entry.get("设备编号") or entry.get("追踪个体") or entry.get("救护对象") or entry.get("普查区域") or entry.get("调查区域") or entry.get("样本编号") or entry.get("装备名称") or entry.get("项目名称") or str(entry_id)

    # 在所有模块中搜索引用该实体的记录
    for mod_name, svc in SERVICES.items():
        if mod_name == module:
            continue
        rows = store.rows(mod_name)
        related = []
        for row in rows:
            text_fields = [str(v) for v in row.values()]
            joined = " ".join(text_fields)
            if str(entity_name) in joined or (str(entry_id) in joined and mod_name != module):
                related.append({"id": row["id"], "entity": svc.ENTITY,
                               "status": row.get("status", ""),
                               "match": entity_name})
        if related:
            traces.append({"module": mod_name, "entity": svc.ENTITY, "count": len(related), "items": related[:5]})

    return {
        "source": {"module": module, "entry_id": entry_id, "entity_name": entity_name, "entry": entry},
        "traces": traces,
        "total_related": sum(t["count"] for t in traces),
    }


@router.get("/chain-status")
def chain_status() -> dict:
    """数据链路完整性检查：逐条链路统计可用数据量。
    
    用于评估每条链路的完整度，发现数据断点。
    """
    chains = []
    link_specs = list_data_links()["links"]
    for link in link_specs:
        node_stats = []
        for node in link["nodes"]:
            rows = store.rows(node)
            node_stats.append({
                "module": node,
                "count": len(rows),
                "by_status": {
                    s: sum(1 for r in rows if r.get("status") == s)
                    for s in set(r.get("status","") for r in rows)
                }
            })
        min_count = min(s["count"] for s in node_stats) if node_stats else 0
        chains.append({
            "link_id": link["id"],
            "name": link["name"],
            "nodes": node_stats,
            "min_records": min_count,
            "health": "完整" if min_count >= 5 else ("数据不足" if min_count >= 2 else "数据断点"),
        })
    return {"chains": chains}


@router.get("/module-snapshot")
def module_snapshot() -> dict:
    """所有模块的快照统计，含跨模块引用状态。"""
    snapshots = []
    for mod_name, svc in SERVICES.items():
        snapshot = svc.domain_snapshot()
        # 获取本模块的上下游模块
        refs = module_references(mod_name)
        snapshot["upstream_count"] = len(refs["upstream"])
        snapshot["downstream_count"] = len(refs["downstream"])
        snapshots.append(snapshot)
    return {"snapshots": snapshots, "total_modules": len(snapshots)}


@router.get("/withdrawn-segments")
def withdrawn_segments(
    species: str | None = Query(default=None, description="按目标物种过滤"),
    year: str | None = Query(default=None, description="按普查年份过滤，如 2026"),
) -> dict:
    """查询已被收回的具体区段确认。

    用于年度续办时核对：返回每条收回记录的普查 id、所属分区/区段、
    原核准日（首次核准日）与收回时间/原因，二者分别判断、互不混淆。
    其他区段仍有效的独立确认不会出现在此清单中。
    """
    items = coverage.list_withdrawn_segments(species=species, year=year)
    return {"items": items, "total": len(items)}


@router.get("/annual-credential/{report_id}")
def annual_credential(report_id: int) -> dict:
    """年度报告审核凭据与发布回执核对：发布前后均可回看每个物种实际采用哪条普查。"""
    report = store.find("annual_summary", report_id)
    if report is None:
        raise HTTPException(status_code=404, detail=f"总结报告 {report_id} 不存在或已归档")
    year = coverage.report_year(report.get("报告年份"))
    credential = report.get(coverage.CREDENTIAL_FIELD)
    # 实时复核凭据引用的普查当前是否仍实际有效，便于续办时判断可采用范围
    live_status: dict[str, dict] = {}
    if isinstance(credential, dict):
        for sp, detail in credential.get("物种凭据", {}).items():
            referenced = [detail.get("主用依据", {})] + list(detail.get("备用依据", []))
            live_status[sp] = {
                str(item.get("census_id")): (
                    coverage.is_effective_confirmation(
                        store.find("population_census", int(item["census_id"])), year)
                    if item.get("census_id") and store.find("population_census", int(item["census_id"]))
                    else False
                )
                for item in referenced if item
            }
    return {
        "report_id": report_id,
        "报告年份": year,
        "报告状态": report.get("status"),
        "审核凭据": credential,
        "发布回执": report.get(coverage.RECEIPT_FIELD),
        "回核记录": report.get(coverage.RETURN_FIELD),
        "凭据引用实时有效性": live_status,
        "已收回区段": coverage.list_withdrawn_segments(
            species=None, year=year or None),
    }