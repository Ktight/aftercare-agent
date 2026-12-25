"""订单查询工具（纯函数 + LangChain @tool 包装）。只读，不含个人手机号等敏感字段。"""
import sqlite3
from datetime import date
from typing import Any

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from aftercare.infra.db import db_file_path, parse_json_list, row_to_dict
from aftercare.schemas.tools import QueryOrderArgs


def fetch_order_data(order_id: str, as_of_date: str | None = None, db_path=None) -> dict[str, Any]:
    clean_id = (order_id or "").strip().upper()
    path = db_file_path(override=db_path) if db_path else db_file_path()
    with sqlite3.connect(str(path)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM orders WHERE UPPER(order_id) = ?", (clean_id,)).fetchone()
    data = row_to_dict(row)
    if data is None:
        return {
            "found": False,
            "order_id": clean_id,
            "message": f"未找到订单 {clean_id}，请核对订单号是否正确。",
        }
    data["found"] = True
    data["items"] = parse_json_list(data.pop("items_json", "[]"))
    if data.get("delivered_date"):
        ref = date.fromisoformat(as_of_date) if as_of_date else date.today()
        data["days_since_delivery"] = (ref - date.fromisoformat(data["delivered_date"])).days
    else:
        data["days_since_delivery"] = None
    return data


@tool("query_order", args_schema=QueryOrderArgs)
def query_order(order_id: str, site: str | None = None, config: RunnableConfig = None) -> dict[str, Any]:
    """按订单号查询跨境订单的站点、当前状态、签收日期、实付金额与商品明细。当需要确认某笔具体订单的事实时调用；查不到会返回 found=False，不要编造。"""
    cfg = (config or {}).get("configurable", {}) if config else {}
    res = fetch_order_data(order_id, as_of_date=cfg.get("as_of_date"), db_path=cfg.get("db_path"))
    # 返回结果中 site 提示若与真实站点不同，以订单真实 site 为准，不改动事实
    return res
