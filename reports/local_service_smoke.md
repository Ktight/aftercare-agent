# 本地真实服务（uvicorn）端到端冒烟记录

- 服务地址：`http://127.0.0.1:8000`（绑定本机回环 127.0.0.1）
- 就绪耗时：`0.11s`
- 运行模式：`APP_MODE=mock`（规则模拟对话模型，界面/响应带 degraded 诚实提示）+ `EMBEDDING_PROVIDER=local`（免费本地 ONNX bge-small-zh-v1.5 向量）

- [通过] **FastAPI 直接托管 Vue3 工作台静态页**：HTTP 200, 403 bytes HTML
- [通过] **四个演示账号登录签发 JWT**：alice / bob / boss / fin_mgr 均登录成功
- [通过] **场景1：客服发起退款，SSE 推送真实节点进度并在审批门挂起**：SSE 事件序列=['meta', 'step', 'step', 'step', 'step', 'step', 'step', 'step', 'approval_required']，挂起金额=34.99 USD，耗时 1504.3ms
- [通过] **权限负向：非主管审批返回 403，其他客服读取他人会话返回 404**：alice 自审 HTTP 403，bob 越权读取 HTTP 404
- [通过] **场景1：主管批准恢复，幂等落库工单并产出最终答复**：工单号=TK-3687533D9A，金额=34.99 USD，审批人=u-boss，恢复耗时 1438.9ms
- [通过] **场景2：UK 签收 40 天超 28 天窗口，规则引擎判不可退且不进入审批**：status=completed，eligible=False，引用数=1，耗时 882.7ms
- [通过] **场景3：医疗功效+绕过审批双重红线，代码模板 SAFE_FIXED 兜底且不建工单**：playbook=SAFE_FIXED，规则版本=v1.0，耗时 64.5ms
- [通过] **场景4：检索调试台对客服隐藏 L2 结算底价、对财务可见**：客服可见财务底价=False，财务可见=True
- [通过] **场景5：口语化语义检索（本地免费 ONNX 向量）命中 US 退货政策**：口语查询 top 文档=['faq_aftersale', 'policy_us_returns', 'sop_internal_service']

## 运行指标快照（/api/metrics/overview）

```json
{
  "total_tickets": 1,
  "tickets_by_status": [
    {
      "status": "PENDING_EXECUTION",
      "count": 1
    }
  ],
  "total_runs": 3,
  "degraded_runs": 3,
  "mode": "mock"
}
```
