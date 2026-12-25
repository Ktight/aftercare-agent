"""商品 SKU 成分标签查询工具（只读）。"""
import sqlite3
from typing import Any

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from aftercare.infra.db import db_file_path, parse_json_list, row_to_dict
from aftercare.schemas.tools import QueryProductArgs


def fetch_product_data(sku: str, db_path=None) -> dict[str, Any]:
    clean_sku = (sku or "").strip().upper()
    path = db_file_path(override=db_path) if db_path else db_file_path()
    with sqlite3.connect(str(path)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM products WHERE UPPER(sku) = ?", (clean_sku,)).fetchone()
    data = row_to_dict(row)
    if data is None:
        return {"found": False, "sku": clean_sku, "message": f"未找到 SKU 为 {clean_sku} 的商品资料。"}
    data["found"] = True
    data["ingredients"] = parse_json_list(data.pop("ingredients_json", "[]"))
    return data


@tool("query_product_sku", args_schema=QueryProductArgs)
def query_product_sku(sku: str, config: RunnableConfig = None) -> dict[str, Any]:
    """按商品 SKU 查询商品名称、成分列表、标签宣称文字与规格。当顾客询问某具体商品成分或标签信息时调用；不要使用通用常识编造成分。"""
    cfg = (config or {}).get("configurable", {}) if config else {}
    return fetch_product_data(sku, db_path=cfg.get("db_path"))
