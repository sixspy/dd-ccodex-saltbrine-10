"""saltbrine-10 · 甲口径（整笔事务）失败测。

盯防：发运正式栏（sb_shipment）与影子作废匣（sb_ship_void_shadow）
并存脏态 —— 半删回滚不得留下仍在生效的正式尾号。

选定口径为乙（影子作废匣承载半撤意图），本文件仍验证其必须满足
甲口径的底线：任何失败路径下，正式发运栏零增、零改，影子与正式
不出现「半边已改、半边未改」的脏组合。
"""
from __future__ import annotations

import pytest

from conftest import login_writer
from sb_f10_helpers import (
    auth,
    ensure_keeper,
    latest_snapshot,
    login_as,
    shadow_rows,
    void_state,
)


def _two_tokens(client, store):
    """准备双签所需的两名写权限专员票据。"""
    ensure_keeper(store)
    salter = login_as(client, "salter")
    keeper = login_as(client, "keeper")
    return salter, keeper


def _confirm(client, shadow_id: int, primary: str, cosign: str | None):
    headers = auth(primary)
    if cosign:
        headers["X-Saltbrine-Cosign"] = cosign
    return client.post(
        "/api/ship/rollback/confirm",
        json={"shadow_id": shadow_id},
        headers=headers,
    )


def test_half_delete_intent_never_touches_formal_tail(client):
    """复现：半删意图落匣时，正式发运尾号必须仍在且零改。"""
    c, store = client
    ensure_keeper(store)
    login_writer(c)
    baseline = void_state(store, ship_id=1)
    assert baseline["ship_rows"] == 1

    resp = c.post(
        "/api/ship/rollback/intent",
        json={"ship_id": 1, "reason": "发运单号重复录入，申请整笔撤回"},
    )
    assert resp.status_code == 200, resp.text
    shadow = resp.json()["item"]
    assert shadow["status"] == "pending"
    assert shadow["snapshot_digest"], "半删竹简须整链拍照入编年，缺影像不得成匣"

    after = void_state(store, ship_id=1)
    snap = latest_snapshot(store, ship_id=1)
    assert snap and snap["image_digest"], "整链影像未入编年"
    # 正式发运栏零改：尾号仍在、仍是生效态、余盐未被回补
    assert after["ship_rows"] == 1 and after["ship_code"] == baseline["ship_code"]
    assert after["voided"] == 0
    assert after["remain"] == pytest.approx(baseline["remain"])
    assert after["shadow_pending"] == 1


def test_single_signature_confirm_rejected_without_dirty_pair(client):
    """只出一签（或缺失影像）时不得触碰正式栏，不得成脏并存态。"""
    c, store = client
    salter, keeper = _two_tokens(c, store)
    baseline = void_state(store, ship_id=1)

    intent = c.post(
        "/api/ship/rollback/intent",
        json={"ship_id": 1, "reason": "提单收货方填错，申请撤回重录"},
        headers=auth(salter),
    )
    assert intent.status_code == 200, intent.text
    shadow_id = intent.json()["item"]["id"]

    only_one = _confirm(c, shadow_id, salter, cosign=None)
    assert only_one.status_code == 409, only_one.text

    state = void_state(store, ship_id=1)
    assert state["voided"] == 0, "单签不得升正作废态"
    assert state["remain"] == pytest.approx(baseline["remain"]), "单签不得回补余盐"
    assert state["shadow_pending"] == 1, "影子匣须保持待确认，不得半删"

    # 影像缺失：缺影像禁动正式栏
    store.execute("UPDATE sb_ship_void_shadow SET snapshot_id=NULL WHERE ship_id=1")
    no_image = _confirm(c, shadow_id, salter, cosign=keeper)
    assert no_image.status_code == 409, no_image.text
    state2 = void_state(store, ship_id=1)
    assert state2["voided"] == 0 and state2["shadow_pending"] == 1
    assert state2["remain"] == pytest.approx(baseline["remain"])


def test_failed_promotion_rolls_back_whole_transaction(client):
    """事务中途失败：正式栏零增，影子匣保持待确认，不出现并存脏态。"""
    c, store = client
    salter, keeper = _two_tokens(c, store)
    baseline = void_state(store, ship_id=1)

    intent = c.post(
        "/api/ship/rollback/intent",
        json={"ship_id": 1, "reason": "港务方取消装船，申请整笔回滚"},
        headers=auth(salter),
    )
    assert intent.status_code == 200, intent.text
    shadow_id = intent.json()["item"]["id"]

    # 在正式栏升正这一步注入失败：匣已先行占位，事务必须整体回滚
    store.execute(
        """
        CREATE TRIGGER sb_f10_promote_boom
        BEFORE UPDATE ON sb_shipment
        WHEN NEW.voided = 1
        BEGIN
            SELECT RAISE(ABORT, 'sb_f10_promote_boom');
        END;
        """
    )
    with pytest.raises(Exception):
        _confirm(c, shadow_id, salter, cosign=keeper)
    store.execute("DROP TRIGGER sb_f10_promote_boom")

    state = void_state(store, ship_id=1)
    assert state["ship_rows"] == 1, "半删不得削竹冒充全撤"
    assert state["voided"] == 0, "失败后正式栏必须零增"
    assert state["remain"] == pytest.approx(baseline["remain"]), "失败后不得回补余盐"
    assert state["shadow_pending"] == 1
    assert state["shadow_statuses"] == ["pending"]


def test_double_signed_promotion_voids_atomically(client):
    """双签确认后：正式栏与影子匣在同一事务内成对升正，且只回补一次。"""
    c, store = client
    salter, keeper = _two_tokens(c, store)
    baseline = void_state(store, ship_id=1)
    ship_ton = store.fetch_one("SELECT ship_ton FROM sb_shipment WHERE id=1")["ship_ton"]

    intent = c.post(
        "/api/ship/rollback/intent",
        json={"ship_id": 1, "reason": "发运吨数误录，经复核整笔回滚"},
        headers=auth(salter),
    )
    shadow_id = intent.json()["item"]["id"]
    ok = _confirm(c, shadow_id, salter, cosign=keeper)
    assert ok.status_code == 200, ok.text

    state = void_state(store, ship_id=1)
    assert state["ship_rows"] == 1 and state["ship_code"] == baseline["ship_code"]
    assert state["voided"] == 1, "确认后须原子升正作废态"
    assert state["remain"] == pytest.approx(baseline["remain"] + ship_ton, abs=1e-6)
    assert state["shadow_statuses"] == ["confirmed"]
    assert state["shadow_pending"] == 0
    # 作废态仍留编年影像，禁「全撤」删账
    snap = latest_snapshot(store, ship_id=1)
    assert snap and snap["image_digest"]
    assert shadow_rows(store) == store.fetch_all(
        "SELECT * FROM sb_ship_void_shadow ORDER BY id"
    )


def test_rollback_of_voided_shipment_rejected(client):
    """已作废发运不得二次回滚，防止重复回补余盐。"""
    c, store = client
    salter, keeper = _two_tokens(c, store)
    intent = c.post(
        "/api/ship/rollback/intent",
        json={"ship_id": 1, "reason": "首次回滚"},
        headers=auth(salter),
    )
    shadow_id = intent.json()["item"]["id"]
    assert _confirm(c, shadow_id, salter, cosign=keeper).status_code == 200

    again = c.post(
        "/api/ship/rollback/intent",
        json={"ship_id": 1, "reason": "重复回滚"},
        headers=auth(salter),
    )
    assert again.status_code == 409, again.text
