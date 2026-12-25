"""本地合成种子用户、订单与 SKU 数据（全部虚构，不含真实用户/实习公司数据）。"""
import json

from aftercare.infra.auth import hash_password
from aftercare.infra.db import get_conn, init_tables
from aftercare.infra.settings import PROJECT_ROOT

SEED_USERS = [
    {"user_id": "u-alice", "username": "alice", "password": "alice123", "role": "agent_staff", "dept": "service", "clearance": 1},
    {"user_id": "u-bob", "username": "bob", "password": "bob123", "role": "agent_staff", "dept": "service", "clearance": 1},
    {"user_id": "u-boss", "username": "boss", "password": "boss123", "role": "reviewer", "dept": "service", "clearance": 2},
    {"user_id": "u-fin", "username": "fin_mgr", "password": "fin123", "role": "finance_mgr", "dept": "finance", "clearance": 2},
]

FIXED_PRODUCTS = [
    {
        "sku": "SKU-VC500",
        "title": "维生素C咀嚼片 500mg（60片装）",
        "ingredients": ["维生素C（抗坏血酸）", "微晶纤维素", "橙味香精", "硬脂酸镁"],
        "label_claims": "每片含维生素C 500mg。膳食补充剂，不能替代药物，不具有疾病治疗功效。",
        "net_weight": "72g（60片）",
        "category": "vitamins",
    },
    {
        "sku": "SKU-FISH100",
        "title": "深海鱼油软胶囊（100粒装）",
        "ingredients": ["深海鱼油提取物（含Omega-3 EPA/DHA）", "明胶", "甘油", "纯化水"],
        "label_claims": "对鱼类海鲜过敏者慎用；膳食补充剂不能替代药物。",
        "net_weight": "150g（100粒）",
        "category": "fish_oil",
    },
    {
        "sku": "SKU-MG60",
        "title": "柠檬酸镁片（60片装）",
        "ingredients": ["柠檬酸镁", "微晶纤维素", "二氧化硅"],
        "label_claims": "每片含镁元素 200mg，标签建议每日 1 片随餐服用；不能替代药物。",
        "net_weight": "90g（60片）",
        "category": "minerals",
    },
]


def build_seed_orders() -> list[dict]:
    fixed = [
        # O-US-001: US 站签收 10 天，窗口 30 天内，优惠分摊 39.99-5.00=34.99
        {"order_id": "O-US-001", "site": "US", "status": "DELIVERED", "order_date": "2026-12-10", "delivered_date": "2026-12-14",
         "paid_amount": "34.99", "currency": "USD",
         "items": [{"sku": "SKU-VC500", "quantity": 1, "unit_price": "39.99", "discount_share": "5.00"}]},
        # O-UK-001: UK 站签收 40 天，超过 UK 28 天窗口 12 天
        {"order_id": "O-UK-001", "site": "UK", "status": "DELIVERED", "order_date": "2026-11-10", "delivered_date": "2026-11-14",
         "paid_amount": "22.50", "currency": "GBP",
         "items": [{"sku": "SKU-VC500", "quantity": 1, "unit_price": "25.00", "discount_share": "2.50"}]},
        # O-US-002: US 站签收 14 天
        {"order_id": "O-US-002", "site": "US", "status": "DELIVERED", "order_date": "2026-12-06", "delivered_date": "2026-12-10",
         "paid_amount": "45.00", "currency": "USD",
         "items": [{"sku": "SKU-FISH100", "quantity": 1, "unit_price": "45.00", "discount_share": "0.00"}]},
        # O-US-003: US 站未发货，可申请取消
        {"order_id": "O-US-003", "site": "US", "status": "UNSHIPPED", "order_date": "2026-12-20", "delivered_date": None,
         "paid_amount": "28.00", "currency": "USD",
         "items": [{"sku": "SKU-MG60", "quantity": 1, "unit_price": "28.00", "discount_share": "0.00"}]},
        # O-EU-001: EU 站签收恰好第 14 天（窗口边界内，可退）
        {"order_id": "O-EU-001", "site": "EU", "status": "DELIVERED", "order_date": "2026-12-05", "delivered_date": "2026-12-10",
         "paid_amount": "31.20", "currency": "EUR",
         "items": [{"sku": "SKU-VC500", "quantity": 1, "unit_price": "35.00", "discount_share": "3.80"}]},
        # O-EU-002: EU 站签收第 15 天（超 14 天窗口 1 天，不可退）
        {"order_id": "O-EU-002", "site": "EU", "status": "DELIVERED", "order_date": "2026-12-04", "delivered_date": "2026-12-09",
         "paid_amount": "19.99", "currency": "EUR",
         "items": [{"sku": "SKU-MG60", "quantity": 1, "unit_price": "19.99", "discount_share": "0.00"}]},
        # O-UK-002: UK 站运输中未签收
        {"order_id": "O-UK-002", "site": "UK", "status": "SHIPPED", "order_date": "2026-12-21", "delivered_date": None,
         "paid_amount": "50.00", "currency": "GBP",
         "items": [{"sku": "SKU-FISH100", "quantity": 1, "unit_price": "50.00", "discount_share": "0.00"}]},
    ]
    statuses = ["DELIVERED", "SHIPPED", "UNSHIPPED", "REFUNDED", "CANCELLED"]
    sites = [("US", "USD", "34.99"), ("EU", "EUR", "29.90"), ("UK", "GBP", "25.50")]
    skus = ["SKU-VC500", "SKU-FISH100", "SKU-MG60"]
    for i in range(8, 68):
        site, curr, price = sites[i % 3]
        st = statuses[i % len(statuses)]
        deliv = f"2026-12-{(i % 20) + 1:02d}" if st == "DELIVERED" else None
        fixed.append({
            "order_id": f"O-{site}-{i:03d}",
            "site": site,
            "status": st,
            "order_date": "2026-12-01",
            "delivered_date": deliv,
            "paid_amount": price,
            "currency": curr,
            "items": [{"sku": skus[i % 3], "quantity": 1, "unit_price": price, "discount_share": "0.00"}],
        })
    return fixed


def seed_runtime_data(db_path=None) -> dict:
    init_tables(db_path)
    seed_dir = PROJECT_ROOT / "data" / "seed"
    seed_dir.mkdir(parents=True, exist_ok=True)
    orders = build_seed_orders()

    with open(seed_dir / "orders.json", "w", encoding="utf-8", newline="\n") as f:
        json.dump(orders, f, ensure_ascii=False, indent=2)
    with open(seed_dir / "products.json", "w", encoding="utf-8", newline="\n") as f:
        json.dump(FIXED_PRODUCTS, f, ensure_ascii=False, indent=2)

    with get_conn(db_path) as conn:
        for u in SEED_USERS:
            conn.execute(
                "INSERT INTO users (user_id, username, password_hash, role, dept, clearance) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(username) DO UPDATE SET role=excluded.role, dept=excluded.dept, clearance=excluded.clearance",
                (u["user_id"], u["username"], hash_password(u["password"]), u["role"], u["dept"], u["clearance"]),
            )
        for o in orders:
            conn.execute(
                "INSERT INTO orders (order_id, site, status, order_date, delivered_date, items_json, paid_amount, currency) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(order_id) DO UPDATE SET status=excluded.status, delivered_date=excluded.delivered_date, paid_amount=excluded.paid_amount",
                (o["order_id"], o["site"], o["status"], o["order_date"], o["delivered_date"], json.dumps(o["items"], ensure_ascii=False), str(o["paid_amount"]), o["currency"]),
            )
        for p in FIXED_PRODUCTS:
            conn.execute(
                "INSERT INTO products (sku, title, ingredients_json, label_claims, net_weight, category) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(sku) DO UPDATE SET title=excluded.title, ingredients_json=excluded.ingredients_json, label_claims=excluded.label_claims",
                (p["sku"], p["title"], json.dumps(p["ingredients"], ensure_ascii=False), p["label_claims"], p["net_weight"], p["category"]),
            )
    return {"users": len(SEED_USERS), "orders": len(orders), "products": len(FIXED_PRODUCTS)}
