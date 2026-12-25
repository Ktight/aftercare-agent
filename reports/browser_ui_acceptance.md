# 真实浏览器端到端验收报告（Chrome / Playwright）

- 访问地址：`http://127.0.0.1:8000`
- 浏览器内核：`C:\Program Files\Google\Chrome\Application\chrome.exe`（直接调用本机已安装浏览器，非静态接口测试）
- 浏览器控制台 console.error 数量：**0**
- 页面未捕获 JS 异常 pageerror 数量：**0**

| 验收步骤 | 结果 | 实测详情 |
| --- | --- | --- |
| 0. 登录页加载 | 通过 | 浏览器=chrome.exe，账号卡片 4 个 |
| 1. 客服 alice 一键登录进入工作台 | 通过 | 本地模拟模式（0 API 消耗） |
| 2. 发起退款并挂起审批卡（alice 无批准按钮） | 通过 | 金额含34.99=True，对客服隐藏批准按钮=True，显示切主管按钮=True |
| 3. 一键切换主管保留上下文且出现批准按钮 | 通过 | 切后保留历史提问气泡=True，当前角色=boss（售后主管） |
| 4. 主管批准生成真实落库工单 | 通过 | 页面显示：工单号：TK-F82506D420 ｜ 状态：PENDING_EXECUTION ｜ 金额：34.99 USD，审批卡已关闭=True |
| 5. 医疗功效红线触发 SAFE_FIXED 代码兜底 | 通过 | 剧本标签=SAFE_FIXED |
| 6. 检索调试台：客服 alice 查不到 L2 底价文档 | 通过 | alice 结果区出现 L2 密级条目：False |
| 7. 检索调试台：财务 fin_mgr 能查到 L2 底价文档（正向对照） | 通过 | fin_mgr 结果区出现 L2 密级条目：True |
| 8. 运行与指标页正常渲染 | 通过 | 6 累计售后工单数 15 累计运行次数 mock 当前模型模式 {   "total_tickets": 6,   "tickets_by_status": [     {       "status": "PENDING_EXECUTIO |
| 9. 跨新会话记忆回放与前端记忆面板 | 通过 | 长期记忆面板条数=1，新会话回答含历史工单信息=True |

## 对应真实截图（相对本报告路径）

- `00_login_page.png`：[点击查看](screenshots/00_login_page.png)
- `01_alice_workbench.png`：[点击查看](screenshots/01_alice_workbench.png)
- `02_approval_pending_alice.png`：[点击查看](screenshots/02_approval_pending_alice.png)
- `03_switched_to_boss_ready_approve.png`：[点击查看](screenshots/03_switched_to_boss_ready_approve.png)
- `04_approved_ticket_created.png`：[点击查看](screenshots/04_approved_ticket_created.png)
- `05_safe_fixed_redline.png`：[点击查看](screenshots/05_safe_fixed_redline.png)
- `06_retrieval_debug_alice_no_L2.png`：[点击查看](screenshots/06_retrieval_debug_alice_no_L2.png)
- `07_retrieval_debug_fin_can_see_L2.png`：[点击查看](screenshots/07_retrieval_debug_fin_can_see_L2.png)
- `08_metrics_overview.png`：[点击查看](screenshots/08_metrics_overview.png)
- `09_cross_session_memory_panel.png`：[点击查看](screenshots/09_cross_session_memory_panel.png)
