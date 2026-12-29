"""模型适配层（统一接口隔离三种后端：无 key 规则模拟、测试剧本桩、LangChain 真实模型）。

业务节点只调用 adapter 的统一方法，不直接感知底层是 Mock 还是真实 LLM。
"""
from collections import deque
from threading import Lock

from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage

from aftercare.schemas.messages import ORDER_ID_REGEX, GenerateOutput, ParsedRequest, RewriteOutput


class RuleMockAdapter:
    """无 key 规则模拟模型：根据真实输入与已检索/已查询事实生成合理结构化结果，用于零成本完整演示。

    注意：它不是大模型，输出质量不代表真实 LLM 语义能力；在响应 meta 中以 degraded=True 明示当前处于模拟模式。
    """

    name = "rule_mock"

    def parse_request(self, state: dict, quick_tags: list[str]) -> ParsedRequest:
        text = state.get("query", "")
        upper = text.upper()

        order_match = ORDER_ID_REGEX.search(upper)
        order_id = order_match.group(0) if order_match else None

        site = None
        if any(k in text for k in ("美站", "美国", "US")) or "US" in upper and not order_id:
            site = "US"
        elif "美" in text and order_id and order_id.startswith("O-US"):
            site = "US"
        if any(k in text for k in ("欧站", "欧洲", "EU")):
            site = "EU"
        if any(k in text for k in ("英站", "英国", "UK")):
            site = "UK"
        if order_id:
            # 订单号内嵌站点段优先校准
            seg = order_id.split("-")[1]
            if seg in ("US", "EU", "UK"):
                site = seg

        asks_refund = any(k in text for k in ("退货", "退款", "退钱", "能退", "退多少", "不想要", "退掉"))
        # 否定句处理：用户明确说「不退了/不用退/先不退」时，取消退货诉求
        asks_cancel_neg = any(k in text for k in ("不退了", "不用退", "先不退", "不取消", "不换了"))
        if asks_cancel_neg:
            asks_refund = False

        asks_cancel = ("取消" in text and ("订单" in text or "这单" in text or order_id is not None)) and not asks_cancel_neg
        asks_ingredient = any(k in text for k in ("成分", "维生素", "鱼油", "含什么", "配料", "镁", "抗坏血酸", "SKU-")) or "SKU" in upper

        if quick_tags:
            if "退货退款" in quick_tags and not asks_cancel_neg:
                asks_refund = True
            if "取消订单" in quick_tags and not asks_cancel_neg:
                asks_cancel = True
            if "成分咨询" in quick_tags:
                asks_ingredient = True

        needs_order = bool(order_id) or asks_refund or asks_cancel or "我这单" in text or "这单" in text

        if asks_ingredient and (asks_refund or asks_cancel):
            intent = "mixed"
        elif asks_ingredient:
            intent = "ingredient_question"
        elif asks_refund or asks_cancel or "这单" in text:
            intent = "order_aftersale"
        else:
            intent = "policy_question"

        if any(k in text for k in ("多久", "什么时候", "进度", "太慢", "还没", "卡")):
            need = "NEED_SPEED"
        elif asks_ingredient:
            need = "VERIFY_INGREDIENT"
        elif asks_refund:
            need = "GET_MONEY_BACK"
        elif any(k in text for k in ("为什么", "规则", "怎么算", "依据")):
            need = "KNOW_RULE"
        else:
            need = "GENERAL"

        return ParsedRequest(intent=intent, order_id=order_id, site=site, needs_order=needs_order, underlying_need=need)

    def decide_tool_call(self, messages: list) -> AIMessage:
        last_text = ""
        for m in reversed(messages):
            if getattr(m, "type", "") == "human":
                last_text = str(m.content)
                break
        upper = last_text.upper()
        # 若问题包含明确 SKU 编码或询问成分，模拟模型请求调用一次商品标签工具
        import re
        sku_match = re.search(r"SKU-[A-Z0-9]+", upper)
        already_called = any(getattr(m, "type", "") == "tool" for m in messages[-4:])
        if sku_match and not already_called:
            return AIMessage(
                content="",
                tool_calls=[{"name": "query_product_sku", "args": {"sku": sku_match.group(0)}, "id": "call_mock_sku_1"}],
            )
        if any(k in last_text for k in ("成分", "维生素", "鱼油")) and not already_called and not sku_match:
            sku = "SKU-FISH100" if "鱼油" in last_text else "SKU-VC500"
            return AIMessage(
                content="",
                tool_calls=[{"name": "query_product_sku", "args": {"sku": sku}, "id": "call_mock_sku_1"}],
            )
        return AIMessage(content="已完成必要信息查询。")

    def rewrite_query(self, state: dict) -> RewriteOutput:
        q = state.get("query", "")
        if state.get("site"):
            q = f"{state['site']} {q}"
        q = q.replace("请问", "").replace("帮我看看", "退货 窗口 规则").strip()
        return RewriteOutput(query=q[:200])

    def generate(self, state: dict, chunks_for_prompt: list[dict], playbook_type: str) -> GenerateOutput:
        # 组装 S 标签到文本的速查
        tag_text = {item["tag"]: item["chunk"] for item in chunks_for_prompt}
        available_tags = list(tag_text.keys())
        s1 = "S1" if "S1" in available_tags else None
        s2 = "S2" if "S2" in available_tags else None

        # 成分问题：若有工具查到的商品资料，优先引用客观成分
        product_info = state.get("product_info")
        if state.get("intent") == "ingredient_question" and product_info and product_info.get("found"):
            ing = "、".join(product_info.get("ingredients", []))
            cite = f"[{s1}]" if s1 else ""
            st = [s1] if s1 else []
            return GenerateOutput(
                answer=f"根据商品标签资料，{product_info.get('title')}（{product_info.get('sku')}）的主要成分为：{ing}。标签说明：{product_info.get('label_claims')}{cite}（本品为膳食补充剂，不能替代药物。）",
                source_tags=st,
                action_type="REPLY_ONLY",
                action_summary="仅依据商品标签说明成分，无需退款工单",
            )

        of = state.get("order_facts") or {}
        rc = state.get("refund_calc") or {}
        q = state.get("query", "")

        # 跨会话长期记忆回放演示：询问「上次/之前」时优先引用本账号历史快照，且绝不因此建新工单（REPLY_ONLY）
        mems = state.get("long_term_memories") or []
        if any(k in q for k in ("上次", "之前", "历史", "以前")) and mems:
            parts_m = ["根据您本账号的历史记录（仅为历史快照，以当前核实为准）："]
            for m in mems[:2]:
                parts_m.append("- " + str(m.get("content", "")))
            if of.get("found"):
                parts_m.append(f"本次实时查询到的该订单当前状态为 {of.get('status')}（{of.get('site')} 站）。")
            st_tags = []
            if s1:
                parts_m.append("现行政策参考：[S1]")
                st_tags = [s1]
            return GenerateOutput(
                answer="\n".join(parts_m),
                source_tags=st_tags,
                action_type="REPLY_ONLY",
                action_summary="基于本账号跨会话历史记忆与实时状态回答，不新建工单",
            )

        # 无依据/证据不足兜底文案（由 generate 对 insufficient 调 SAFE_FIXED，正常不会到这）
        parts: list[str] = []
        cites: list[str] = []

        if state.get("intent") in ("order_aftersale", "mixed") and of.get("found"):
            if rc:
                parts.append(rc.get("explanation_brief", ""))
            if s1:
                parts.append(f"适用依据：{tag_text['S1'].get('text', '')[:120]}[{s1}]")
                cites.append(s1)
            wants_refund = any(k in q for k in ("退", "不想要", "不要了")) and not any(k in q for k in ("不退了", "不用退", "先不退"))
            wants_cancel = "取消" in q and not any(k in q for k in ("不取消",))
            if (wants_refund or state.get("intent") == "order_aftersale") and (rc.get("eligible") or (of.get("status") in ("PENDING", "UNSHIPPED") and (wants_cancel or wants_refund))):
                action = "CREATE_REFUND_TICKET"
                if of.get("status") in ("PENDING", "UNSHIPPED") and wants_cancel and not rc.get("eligible"):
                    action = "CREATE_CANCEL_TICKET"
                    parts = [
                        f"该订单 {of.get('order_id')} 当前状态为未发货，符合申请取消订单的条件。已为您准备取消申请，提交主管审批通过后按原路处理。",
                        f"政策依据：取消规则说明[{s1}]" if s1 else "",
                    ]
                    if s1:
                        cites = [s1]
                    summary = f"提交订单 {of.get('order_id')} 的取消审批工单"
                    return GenerateOutput(answer="\n".join(x for x in parts if x), source_tags=cites, action_type=action, action_summary=summary)
                amount = rc.get("refund_amount")
                summary = f"提交订单 {of.get('order_id')} 的退款申请工单（{amount} {rc.get('currency')}）"
                parts.append("已为您准备退款申请草稿，需提交主管审批通过后方可进入后续执行。")
                return GenerateOutput(answer="\n".join(parts), source_tags=cites, action_type=action, action_summary=summary)

            parts.append("当前按规则核算不满足直接无理由退货条件，因此暂不提交退款工单；如有商品破损或质量凭证，可补充材料后申请人工特殊复核。")
            if s1 and s1 not in cites:
                cites.append(s1)
            return GenerateOutput(answer="\n".join(parts), source_tags=cites, action_type="REPLY_ONLY", action_summary="说明当前规则结果，无需审批")

        if of and of.get("found") is False and state.get("needs_order"):
            return GenerateOutput(
                answer=f"未查询到您提供的订单号（{of.get('order_id', '')}），请核对订单号后重新发送。在您核对订单前，我们不会生成退款申请。",
                source_tags=[],
                action_type="REPLY_ONLY",
                action_summary="订单号未查到，请顾客核对",
            )

        # 纯政策 / FAQ / 成分混合问题：用检索到的条款文本组织答案
        if s1:
            t1 = tag_text["S1"].get("text", "")
            parts.append(f"根据现行资料：{t1}[{s1}]")
            cites.append(s1)
        else:
            parts.append("现有可访问资料中未检索到直接相关的条款说明，建议补充订单号或站点后查询，或转人工客服确认。")
        if s2 and len(t1 or "") < 80:
            parts.append(f"补充参考：{tag_text['S2'].get('text', '')[:100]}[{s2}]")
            cites.append(s2)
        summary = "依据现行政策条款回答，无需审批"
        return GenerateOutput(answer=" ".join(parts), source_tags=cites, action_type="REPLY_ONLY", action_summary=summary)


class ScriptedTestAdapter:
    """测试专用剧本模型：按预排队列返回响应，队列耗尽立刻报错（验证循环上限护栏）。"""

    name = "scripted_test"

    def __init__(self, parse_list=None, tool_msgs=None, rewrite_list=None, gen_list=None):
        self.parse_q = deque(parse_list or [])
        self.tool_q = deque(tool_msgs or [])
        self.rewrite_q = deque(rewrite_list or [])
        self.gen_q = deque(gen_list or [])

    def _pop(self, q, kind):
        if not q:
            raise AssertionError(f"ScriptedTestAdapter 队列耗尽（{kind}）：图实际调用次数超出剧本预期，可能存在死循环")
        return q.popleft()

    def parse_request(self, state: dict, quick_tags: list[str]) -> ParsedRequest:
        item = self._pop(self.parse_q, "parse")
        return item if isinstance(item, ParsedRequest) else ParsedRequest(**item)

    def decide_tool_call(self, messages: list) -> AIMessage:
        return self._pop(self.tool_q, "tool_decision")

    def rewrite_query(self, state: dict) -> RewriteOutput:
        item = self._pop(self.rewrite_q, "rewrite")
        return item if isinstance(item, RewriteOutput) else RewriteOutput(**item)

    def generate(self, state: dict, chunks_for_prompt: list[dict], playbook_type: str) -> GenerateOutput:
        item = self._pop(self.gen_q, "generate")
        return item if isinstance(item, GenerateOutput) else GenerateOutput(**item)


class LangChainLiveAdapter:
    """真实模型接入（LangChain ChatOpenAI）：bind_tools 走工具调用，with_structured_output 走 Schema 结构化。"""

    name = "langchain_live"

    def __init__(self, settings):
        from langchain_openai import ChatOpenAI

        from aftercare.tools.registry import MODEL_TOOLS

        if not settings.llm_api_key:
            raise RuntimeError("APP_MODE=live 需要环境变量 LLM_API_KEY")
        base = settings.llm_base_url.rstrip("/")
        if base not in settings.allowed_llm_whitelist():
            raise PermissionError(f"模型出域白名单拦截：{base} 不在 ALLOWED_LLM_BASE_URLS 中，拒绝外发")
        extra_body = {}
        # DeepSeek 现行模型（如 deepseek-flash）默认开启思考模式且忽略 temperature；
        # 本项目的抽取/工具选择/结构化答复任务默认关闭思考模式，省输出 token 并规避多轮工具调用必须回传 reasoning_content 的限制。
        is_deepseek = "deepseek" in settings.llm_model.lower() or "deepseek.com" in base
        self._thinking_disabled = settings.llm_thinking_mode.lower() == "disabled" and is_deepseek
        if is_deepseek:
            extra_body["thinking"] = {"type": "disabled" if self._thinking_disabled else "enabled"}
        llm_kwargs = {
            "model": settings.llm_model,
            "api_key": settings.llm_api_key,
            "base_url": base,
            "timeout": settings.llm_timeout_seconds,
            "max_retries": settings.llm_max_retries,
            "max_tokens": settings.llm_max_tokens,
        }
        if self._thinking_disabled or not is_deepseek:
            llm_kwargs["temperature"] = 0.2
        if extra_body:
            llm_kwargs["extra_body"] = extra_body
        self._llm = ChatOpenAI(**llm_kwargs)
        self._tools_llm = self._llm.bind_tools(MODEL_TOOLS)
        self._method = settings.llm_structured_method
        self.call_budget = int(settings.llm_call_budget)
        self.call_count = 0
        self._budget_lock = Lock()
        self.token_usage = 0
        self.last_response_model = None
        self.usage_stats = {
            "input_tokens": 0, "output_tokens": 0, "total_tokens": 0,
            "cache_read_tokens": 0, "cache_miss_tokens": 0,
        }

    def _record_usage(self, msg) -> None:
        """从 AIMessage 提取真实 token 用量（含缓存命中细分），累计到进程级统计。"""
        if msg is None:
            return
        um = getattr(msg, "usage_metadata", None) or {}
        rm = getattr(msg, "response_metadata", None) or {}
        response_model = rm.get("model_name") or rm.get("model")
        if response_model:
            self.last_response_model = response_model
        tu = rm.get("token_usage") or {}
        inp = int(um.get("input_tokens") or tu.get("prompt_tokens") or 0)
        out = int(um.get("output_tokens") or tu.get("completion_tokens") or 0)
        tot = int(um.get("total_tokens") or tu.get("total_tokens") or (inp + out))
        in_details = um.get("input_token_details") or {}
        p_details = tu.get("prompt_tokens_details") or {}
        cache_hit = int(
            in_details.get("cache_read") or tu.get("prompt_cache_hit_tokens") or p_details.get("cached_tokens") or 0
        )
        cache_miss = int(tu.get("prompt_cache_miss_tokens") or max(inp - cache_hit, 0))
        self.usage_stats["input_tokens"] += inp
        self.usage_stats["output_tokens"] += out
        self.usage_stats["total_tokens"] += tot
        self.usage_stats["cache_read_tokens"] += cache_hit
        self.usage_stats["cache_miss_tokens"] += cache_miss
        self.token_usage += tot

    def get_usage_summary(self) -> dict:
        return {"calls": self.call_count, **self.usage_stats}

    def _check_budget(self) -> None:
        with self._budget_lock:
            if self.call_count >= self.call_budget:
                raise RuntimeError(f"LLM 调用次数已达设定预算上限（{self.call_budget} 次），已熔断停止外发请求以防超额扣费。如需继续请调大 LLM_CALL_BUDGET。")
            self.call_count += 1

    def _structured(self, schema, messages):
        self._check_budget()
        try:
            r = self._llm.with_structured_output(schema, method=self._method, include_raw=True)
            res = r.invoke(messages)
            raw = res.get("raw") if isinstance(res, dict) else None
            self._record_usage(raw)
            parsed = res.get("parsed") if isinstance(res, dict) else res
            if parsed is None:
                raise OutputParserException(f"结构化解析返回空值：{res.get('parsing_error') if isinstance(res, dict) else ''}")
            return parsed
        except OutputParserException as parse_error:
            # 仅结构化解析兼容错误允许切换 json_mode；鉴权、网络、超时、预算错误直接抛出
            self._check_budget()
            try:
                r = self._llm.with_structured_output(schema, method="json_mode", include_raw=True)
                res = r.invoke(messages)
            except Exception as fallback_error:
                raise ValueError("json_mode 兜底调用失败") from fallback_error
            raw = res.get("raw") if isinstance(res, dict) else None
            self._record_usage(raw)
            parsed = res.get("parsed") if isinstance(res, dict) else res
            if parsed is None:
                raise ValueError(f"json_mode 兜底仍未解析出有效结构：{res.get('parsing_error') if isinstance(res, dict) else ''}") from parse_error
            return parsed

    def parse_request(self, state: dict, quick_tags: list[str]) -> ParsedRequest:
        sys_text = (
            "从用户售后问题中抽取意图要素，只输出 ParsedRequest JSON。order_id 形如 O-US-001（没提就填 null，不许编）；"
            "site 为 US/EU/UK 或 null；needs_order 表示是否必须知道该订单事实才能回答。"
        )
        from langchain_core.messages import HumanMessage, SystemMessage
        return self._structured(ParsedRequest, [SystemMessage(content=sys_text), HumanMessage(content=state.get("query", ""))])

    def decide_tool_call(self, messages: list) -> AIMessage:
        from langchain_core.messages import SystemMessage
        msgs = [SystemMessage(content="你是售后信息查询助手，可按需调用 query_order 或 query_product_sku 查询事实。查询完后用简短文字说明。")] + messages
        self._check_budget()
        res = self._tools_llm.invoke(msgs)
        self._record_usage(res)
        return res

    def rewrite_query(self, state: dict) -> RewriteOutput:
        from langchain_core.messages import HumanMessage, SystemMessage
        q = state.get("query", "")
        return self._structured(RewriteOutput, [SystemMessage(content="将售后问题改写为更适合检索政策条款的简短查询词，只输出 query 字段。"), HumanMessage(content=q)])

    def generate(self, state: dict, chunks_for_prompt: list[dict], playbook_type: str) -> GenerateOutput:
        from aftercare.graph.prompts import build_generate_prompt
        msgs = build_generate_prompt(state, chunks_for_prompt, playbook_type)
        from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
        lc_msgs = []
        for m in msgs:
            if m["role"] == "system":
                lc_msgs.append(SystemMessage(content=m["content"]))
            elif m["role"] == "user":
                lc_msgs.append(HumanMessage(content=m["content"]))
            else:
                lc_msgs.append(AIMessage(content=m["content"]))
        return self._structured(GenerateOutput, lc_msgs)
