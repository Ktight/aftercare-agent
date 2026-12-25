"""模型可选工具白名单注册表。

安全铁律：写工单工具 create_aftersale_ticket 绝不放入 MODEL_TOOLS，只能由 execute_action 节点在审批通过后内部调用。
"""
from aftercare.tools.order import query_order
from aftercare.tools.product import query_product_sku

MODEL_TOOLS = [query_order, query_product_sku]
