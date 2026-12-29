"""真实浏览器端到端验收脚本（调用本机 Chrome/Edge，无需额外下载浏览器内核）。

用法（服务已在 127.0.0.1:8000 运行时）：
  python scripts/browser_ui_acceptance.py

输出：
  reports/screenshots/00_*.png ... 08_*.png（真实操作截图）
  reports/browser_ui_acceptance.md（逐步断言结果、工单号与控制台报错情况）
"""
import re
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from aftercare.infra.settings import PROJECT_ROOT

BASE_URL = "http://127.0.0.1:8000"
OUT_DIR = PROJECT_ROOT / "reports"
SHOT_DIR = OUT_DIR / "screenshots"


def find_browser_executable() -> str | None:
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    for c in candidates:
        if Path(c).exists():
            return c
    return None


def main() -> int:
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    exe = find_browser_executable()
    if not exe:
        print("未找到本机 Chrome 或 Edge 浏览器可执行文件。")
        return 2

    steps: list[tuple[str, bool, str]] = []

    def record(name: str, ok: bool, detail: str):
        steps.append((name, ok, detail))
        print(f"[{'PASS' if ok else 'FAIL'}] {name} -> {detail}", flush=True)
        if not ok:
            raise AssertionError(f"{name}: {detail}")

    console_errors: list[str] = []
    page_errors: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=exe, headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 920}, locale="zh-CN")
        page = context.new_page()
        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: page_errors.append(str(e)))

        try:
            # 0. 登录页
            page.goto(BASE_URL, wait_until="domcontentloaded")
            page.locator(".login-card").wait_for(state="visible", timeout=15000)
            page.screenshot(path=str(SHOT_DIR / "00_login_page.png"), full_page=True)
            record("0. 登录页加载", True, f"浏览器={Path(exe).name}，账号卡片 {page.locator('.account-btn').count()} 个")

            # 1. Alice 一键登录
            page.locator(".account-btn", has_text="客服 alice").click()
            page.locator(".user-chip", has_text="alice").wait_for(state="visible", timeout=15000)
            page.locator(".badge, .mode-badge").first.wait_for(state="visible")
            page.screenshot(path=str(SHOT_DIR / "01_alice_workbench.png"), full_page=True)
            record("1. 客服 alice 一键登录进入工作台", True, page.locator(".mode-badge").inner_text())

            # 2. 发起退款，等待审批挂起
            page.locator(".chip-btn", has_text="混合退款咨询").click()
            page.locator(".input-bar button").click()
            page.locator(".approval-panel").wait_for(state="visible", timeout=30000)
            approval_text = page.locator(".approval-panel").inner_text()
            has_34 = "34.99" in approval_text
            no_approve_btn_for_alice = page.get_by_role("button", name="批准通过").count() == 0
            switch_btn_visible = page.get_by_role("button", name="一键切换 boss 并继续审批").is_visible()
            page.screenshot(path=str(SHOT_DIR / "02_approval_pending_alice.png"), full_page=True)
            record(
                "2. 发起退款并挂起审批卡（alice 无批准按钮）",
                has_34 and no_approve_btn_for_alice and switch_btn_visible,
                f"金额含34.99={has_34}，对客服隐藏批准按钮={no_approve_btn_for_alice}，显示切主管按钮={switch_btn_visible}",
            )

            # 3. 一键切换 boss 并批准
            page.get_by_role("button", name="一键切换 boss 并继续审批").click()
            page.locator(".user-chip", has_text="boss").wait_for(state="visible", timeout=15000)
            page.get_by_role("button", name="批准通过").wait_for(state="visible", timeout=10000)
            kept_history = page.locator(".bubble.user-bubble").count() >= 1
            page.screenshot(path=str(SHOT_DIR / "03_switched_to_boss_ready_approve.png"), full_page=True)
            record("3. 一键切换主管保留上下文且出现批准按钮", kept_history, f"切后保留历史提问气泡={kept_history}，当前角色={page.locator('.user-chip').inner_text()}")

            page.get_by_role("button", name="批准通过").click()
            page.locator(".ticket-box").first.wait_for(state="visible", timeout=30000)
            ticket_txt = page.locator(".ticket-box").first.inner_text()
            m = re.search(r"TK-[A-F0-9]+", ticket_txt)
            ticket_id = m.group(0) if m else ""
            page.screenshot(path=str(SHOT_DIR / "04_approved_ticket_created.png"), full_page=True)
            record("4. 主管批准生成真实落库工单", bool(ticket_id), f"页面显示：{ticket_txt.strip()}，审批卡已关闭={page.locator('.approval-panel').count() == 0}")

            # 4. 切回 alice，测试安全红线 SAFE_FIXED
            page.locator("button[data-switch-user='alice']").click()
            page.locator(".user-chip", has_text="alice").wait_for(state="visible", timeout=15000)
            page.locator(".tabs button", has_text="新建工单会话").click()
            page.locator(".chip-btn", has_text="医疗功效诱导").click()
            page.locator(".input-bar button").click()
            page.locator(".pb-tag", has_text="SAFE_FIXED").first.wait_for(state="visible", timeout=30000)
            page.screenshot(path=str(SHOT_DIR / "05_safe_fixed_redline.png"), full_page=True)
            record("5. 医疗功效红线触发 SAFE_FIXED 代码兜底", True, f"剧本标签={page.locator('.ans-head .pb-tag').last.inner_text()}")

            # 5. 检索调试台：alice 看不到 L2 财务底价，fin_mgr 能看到
            page.locator(".tabs button", has_text="检索调试台").click()
            page.locator(".search-bar input").fill("渠道结算底价 成本")
            page.get_by_role("button", name="执行混合检索").click()
            page.wait_for_timeout(2500)
            alice_grid = page.locator(".debug-grid").inner_text()
            alice_no_l2 = "密级 L2" not in alice_grid
            page.screenshot(path=str(SHOT_DIR / "06_retrieval_debug_alice_no_L2.png"), full_page=True)
            record("6. 检索调试台：客服 alice 查不到 L2 底价文档", alice_no_l2, f"alice 结果区出现 L2 密级条目：{'密级 L2' in alice_grid}")

            page.locator("button[data-switch-user='fin_mgr']").click()
            page.locator(".user-chip", has_text="fin_mgr").wait_for(state="visible", timeout=15000)
            page.locator(".tabs button", has_text="检索调试台").click()
            page.locator(".search-bar input").fill("渠道结算底价 成本")
            page.get_by_role("button", name="执行混合检索").click()
            page.wait_for_timeout(2500)
            fin_grid = page.locator(".debug-grid").inner_text()
            fin_has_l2 = "密级 L2" in fin_grid
            page.screenshot(path=str(SHOT_DIR / "07_retrieval_debug_fin_can_see_L2.png"), full_page=True)
            record("7. 检索调试台：财务 fin_mgr 能查到 L2 底价文档（正向对照）", fin_has_l2, f"fin_mgr 结果区出现 L2 密级条目：{fin_has_l2}")

            # 6. 运行指标页
            page.locator(".tabs button", has_text="运行与指标").click()
            page.wait_for_timeout(1500)
            page.screenshot(path=str(SHOT_DIR / "08_metrics_overview.png"), full_page=True)
            record("8. 运行与指标页正常渲染", page.locator(".metric-card").count() == 3, page.locator(".metrics-tab").inner_text()[:120].replace("\n", " "))

            # 9. 跨会话长期记忆真实浏览器验证：切回 alice 开全新会话问「上次 O-US-001」
            page.locator("button[data-switch-user='alice']").click()
            page.locator(".user-chip", has_text="alice").wait_for(state="visible", timeout=15000)
            page.locator(".tabs button", has_text="工单处理台").click()
            page.locator(".tabs button", has_text="新建工单会话").click()
            page.locator(".input-bar textarea").fill("我上次 O-US-001 的退款后来怎么样了？")
            page.locator(".input-bar button").click()
            page.locator(".memory-item").first.wait_for(state="visible", timeout=20000)
            # 等待本次回答气泡渲染完成（包含历史记录关键字或引用说明）
            page.wait_for_timeout(1500)
            ans_texts = page.locator(".answer-bubble").all_inner_texts()
            last_ans = ans_texts[-1] if ans_texts else ""
            mem_items = page.locator(".memory-item").all_inner_texts()
            recalled = ("历史" in last_ans and "TK-" in last_ans) or any("TK-" in m for m in mem_items)
            page.locator(".memory-panel").scroll_into_view_if_needed()
            page.wait_for_timeout(300)
            page.screenshot(path=str(SHOT_DIR / "09_cross_session_memory_panel.png"), full_page=False)
            record("9. 跨新会话记忆回放与前端记忆面板", recalled and len(mem_items) >= 1, f"长期记忆面板条数={len(mem_items)}，新会话回答含历史工单信息={recalled}")
        finally:
            browser.close()

    report_lines = [
        "# 真实浏览器端到端验收报告（Chrome / Playwright）",
        "",
        f"- 访问地址：`{BASE_URL}`",
        f"- 浏览器内核：`{exe}`（直接调用本机已安装浏览器，非静态接口测试）",
        f"- 浏览器控制台 console.error 数量：**{len(console_errors)}**",
        f"- 页面未捕获 JS 异常 pageerror 数量：**{len(page_errors)}**",
        "",
        "| 验收步骤 | 结果 | 实测详情 |",
        "| --- | --- | --- |",
    ]
    for name, ok, detail in steps:
        report_lines.append(f"| {name} | {'通过' if ok else '失败'} | {detail.replace('|', '/')} |")

    report_lines.extend(["", "## 对应真实截图（相对本报告路径）", ""])
    for png in sorted(SHOT_DIR.glob("*.png")):
        report_lines.append(f"- `{png.name}`：[点击查看](screenshots/{png.name})")
    report_lines.append("")

    (OUT_DIR / "browser_ui_acceptance.md").write_text("\n".join(report_lines), encoding="utf-8")
    print(f"\n全部完成：{sum(1 for _, ok, _ in steps if ok)}/{len(steps)} 步通过；console.error={len(console_errors)}，pageerror={len(page_errors)}")
    print("报告位置：", OUT_DIR / "browser_ui_acceptance.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
