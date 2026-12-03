"""saltbrine-10 · 乙口径页面失败测。

盯防：发运扣余页「回滚假通」——前端提交回滚后立即提示成功／刷新成功，
但正式发运栏实际未作废，或影子匣未留痕。页面必须只展示服务端真实回执。
"""
from __future__ import annotations

import re
from pathlib import Path

from backend.ship_flow import SHIP_ROLLBACK_CONFIRM_PATH, SHIP_ROLLBACK_INTENT_PATH

ROOT = Path(__file__).resolve().parent.parent
PAGES = ROOT / "frontend"
APP_JS = PAGES / "assets" / "app.js"

# 任务点名的五页
REQUIRED_PAGES = [
    "ship.html",  # 发运扣余页
    "seal.html",  # 卤度封存页
    "mounds.html",  # 堆坨台账页
    "crystal.html",  # 结晶分级页
    "index.html",  # 盐田首页
]


def _js() -> str:
    return APP_JS.read_text(encoding="utf-8")


def test_five_pages_exist_and_bind_saltbrine_page():
    for name in REQUIRED_PAGES:
        page = PAGES / name
        assert page.is_file(), f"页面缺失：{name}"
        html = page.read_text(encoding="utf-8")
        assert re.search(r'body\s+data-sb-page="\w+"', html), f"{name} 未绑定页面入口"


def test_ship_page_renders_rollback_controls_and_real_state():
    html = (PAGES / "ship.html").read_text(encoding="utf-8")
    # 页面须有回滚意图表单与影子匣列表，不能只有发运登记
    assert 'id="sb-rollback-form"' in html, "发运扣余页缺少回滚意图表单"
    assert 'id="sb-shadow-tbody"' in html, "发运扣余页缺少影子作废匣列表"
    assert "整笔回滚" in html or "回滚" in html


def test_ship_page_js_uses_server_receipts_not_optimistic_success():
    js = _js()
    assert "/api/ship/rollback/intent" in js, "前端未接回滚意图接口"
    assert "/api/ship/rollback/confirm" in js, "前端未接双签确认接口"
    # 成功提示必须在 await 之后，且失败分支显示真实错误
    fn = _function_block(js, "pageShip")
    assert fn, "缺少 pageShip 入口"
    assert "sb-ship-alert" in fn
    # 严禁先本地置作废态或本地回补余盐
    assert "voided = 1" not in fn and "remain_ton =" not in fn, "前端不得本地伪造回滚结果"
    # 确认动作须带双签头，否则服务端必然 409
    confirm_call = _call_block(fn, "/api/ship/rollback/confirm")
    assert confirm_call, "confirm 调用缺失"
    assert "X-Saltbrine-Cosign" in confirm_call, "确认请求未携带双签专员头"
    assert "data-shadow-id" in fn, "影子匣列表须提供确认按钮锚点"


def test_ship_page_shows_pending_and_confirmed_from_list_api():
    js = _js()
    fn = _function_block(js, "pageShip")
    assert "/api/ship/rollback/list" in js or "/api/ship/list" in fn
    # 影子匣状态须原样渲染，不得前端自行推断为 confirmed
    assert "shadow" in fn.lower()
    assert "status" in fn


def test_ship_page_rollback_flow_render_order():
    """影子匣渲染顺序：服务端先列，按钮再绑，禁止页面先弹成功再请求。"""
    js = _js()
    fn = _function_block(js, "pageShip")
    idx_render = fn.find('shadowTb.innerHTML')
    idx_list = fn.find("/api/ship/rollback/list")
    assert idx_list != -1 and idx_render != -1
    assert idx_list < idx_render, "须先取服务端影子匣再渲染"


def test_page_api_paths_match_backend_constants():
    """页面写的路径必须与服务端常数一致，防止「假通」改错端。"""
    js = _js()
    assert SHIP_ROLLBACK_INTENT_PATH in js
    assert SHIP_ROLLBACK_CONFIRM_PATH in js


# --------------------------------------------------------------------------
def _function_block(js: str, name: str) -> str:
    marker = f"async function {name}("
    start = js.find(marker)
    if start == -1:
        return ""
    depth = 0
    i = js.find("{", start)
    begin = i
    while i < len(js):
        ch = js[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return js[begin : i + 1]
        i += 1
    return ""


def _call_block(fn: str, path: str) -> str:
    idx = fn.find(path)
    if idx == -1:
        return ""
    start = fn.rfind("api(", 0, idx)
    if start == -1:
        start = max(0, idx - 200)
    end = fn.find(");", idx)
    return fn[start : end + 2] if end != -1 else fn[start:]
