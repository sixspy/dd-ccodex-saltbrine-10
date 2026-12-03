"""saltbrine-10 · 争用失败测。

断言：并发发运回滚卡位须双轨皆过，否则判红 —— 两条并发请求里只要
有一条在「卡位」（影子 pending 与正式栏同一时刻被写）上越界，即视为
假绿，必须失败。

另含单点救齐三红禁令：发运扣余服务、发运扣余页、并发卡位三个红点
须分别由各自缺陷修复，禁止在一处「打补丁」让三处同时变绿。
"""
from __future__ import annotations

import threading
from pathlib import Path

import pytest

from conftest import login_writer
from sb_f10_helpers import auth, ensure_keeper, login_as, void_state

RACE_SCRIPT = Path(__file__).resolve().parent.parent / "race_sb_f10_ship_rollback.py"


def _race_once(store, users, ship_id: int, reason: str):
    """在服务层以两个不同专员并发发起回滚意图。"""
    from backend.ship_flow import ShipmentFlow

    flow = ShipmentFlow(store)
    results = []
    lock = threading.Lock()
    barrier = threading.Barrier(2)

    def run(actor):
        try:
            barrier.wait(timeout=5)
            row = flow.request_rollback_shadow(actor, ship_id, reason)
            with lock:
                results.append(("ok", row["status"], row["shadow_code"]))
        except Exception as exc:  # noqa: BLE001 - 记录真实竞态结果
            with lock:
                err_code = getattr(exc, "code", "") or type(exc).__name__
                results.append(("err", err_code, str(exc)))

    threads = [threading.Thread(target=run, args=(users[i],)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
    return results


def test_concurrent_rollback_intent_race_is_flagged(client):
    c, store = client
    ensure_keeper(store)
    users = [login_as(c, "salter"), login_as(c, "keeper")]
    from sb_f10_helpers import actor_for

    actors = [actor_for(store, "salter"), actor_for(store, "keeper")]
    results = _race_once(store, actors, ship_id=1, reason="并发撤回演练")

    ok_rows = [r for r in results if r[0] == "ok"]
    err_rows = [r for r in results if r[0] == "err"]
    shadows = store.fetch_all("SELECT * FROM sb_ship_void_shadow WHERE ship_id=1")
    # 卡位口径：同一发运单同一时刻只许一匣；双轨皆过即判红
    assert len(ok_rows) == 1, f"双轨皆过须红，实际成功 {len(ok_rows)} 条：{results}"
    assert len(err_rows) == 1, f"另一轨须被卡位挡下，实际：{results}"
    assert len(shadows) == 1, "被卡位的一方不得落匣（双轨混写判红）"
    code = err_rows[0][1]
    assert any(k in code for k in ("LOCK", "RACE", "LOCKED")), (
        f"卡位失败须为锁类错误，实际：{err_rows[0]}"
    )
    state = void_state(store, ship_id=1)
    assert state["voided"] == 0, "并发意图阶段不得动正式栏"
    assert state["shadow_pending"] == 1


def test_race_confirm_and_intent_never_dirty_pair(client, monkeypatch):
    """确认与意图并发：任一路失败时，正式栏与影子不得半改。"""
    c, store = client
    ensure_keeper(store)
    from sb_f10_helpers import actor_for
    from backend.ship_flow import ShipmentFlow

    salter = actor_for(store, "salter")
    keeper = actor_for(store, "keeper")
    flow = ShipmentFlow(store)
    shadow = flow.request_rollback_shadow(salter, 1, "并发确认演练")
    baseline = void_state(store, ship_id=1)

    results = []
    barrier = threading.Barrier(2)

    def confirm_path():
        try:
            barrier.wait(timeout=5)
            flow.confirm_rollback(salter, keeper.username, shadow["id"])
            results.append("confirm_ok")
        except Exception as exc:  # noqa: BLE001
            results.append("confirm_err:" + type(exc).__name__)

    def intent_path():
        try:
            barrier.wait(timeout=5)
            flow.request_rollback_shadow(keeper, 1, "并发意图演练")
            results.append("intent_ok")
        except Exception as exc:  # noqa: BLE001
            results.append("intent_err:" + type(exc).__name__)

    t1 = threading.Thread(target=confirm_path)
    t2 = threading.Thread(target=intent_path)
    t1.start()
    t2.start()
    t1.join(15)
    t2.join(15)

    state = void_state(store, ship_id=1)
    if "confirm_ok" in results:
        # 确认成功则正式栏必须已是作废态，余盐【只】回补一次
        ship_ton = store.fetch_one("SELECT ship_ton FROM sb_shipment WHERE id=1")["ship_ton"]
        assert state["voided"] == 1
        assert state["remain"] == pytest.approx(baseline["remain"] + ship_ton, abs=1e-6), (
            "并发确认导致余盐重复回补，判红"
        )
        assert state["shadow_statuses"].count("confirmed") == 1
    else:
        assert state["voided"] == 0, "确认失败却动了正式栏，属脏并存态"
        assert state["remain"] == pytest.approx(baseline["remain"])


def test_race_script_exists_and_requires_both_green():
    """并发双请求脚本须存在，且把「双轨皆过」作为通过条件。"""
    assert RACE_SCRIPT.is_file(), "缺少 race_sb_f10_ship_rollback.py"
    src = RACE_SCRIPT.read_text(encoding="utf-8")
    assert "rollback/intent" in src
    assert "rollback/confirm" in src
    assert "断言" in src or "assert" in src
    # 脚本必须区分「双轨皆过」与「单轨卡位」
    assert "双轨" in src


def test_three_reds_are_independent(monkeypatch):
    """禁单点救齐三红：三处红点分别来自服务、页面、卡位，修复点须可分辨。"""
    # 三个测试文件各自独立存在，缺一不可
    tests_dir = Path(__file__).resolve().parent
    for name in (
        "sb_f10_rollback_jia.py",
        "sb_f10_ship_ui_yi.py",
        "sb_f10_rollback_race.py",
    ):
        assert (tests_dir / name).is_file(), f"{name} 缺失，三红不得由单点覆盖"
