"""saltbrine-10 发运回滚测试共用工具。

只服务于 tests/ 下的 sb_f10_* 用例：补齐双签所需专员、登录取票、
读取回滚相关账本状态。生产代码不依赖本模块。
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from backend.identity import OperatorProfile, hash_password

WRITER_PASSWORD = "brine-demo"


def ensure_operator(store, username: str, display_name: str, role: str = "writer") -> int:
    row = store.fetch_one("SELECT id FROM sb_operator WHERE username=?", (username,))
    if row:
        return int(row["id"])
    return store.execute(
        """
        INSERT INTO sb_operator(username, password_hash, role, display_name, active)
        VALUES (?,?,?,?,1)
        """,
        (username, hash_password(WRITER_PASSWORD), role, display_name),
    )


def ensure_keeper(store) -> int:
    """双签所需的第二名写权限专员。"""
    return ensure_operator(store, "keeper", "质检专员·周岚")


def login_as(client, username: str, password: str = WRITER_PASSWORD) -> str:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()["token"]


def auth(token: str) -> Dict[str, str]:
    return {"X-Saltbrine-Token": token}


def actor_for(store, username: str) -> OperatorProfile:
    row = store.fetch_one(
        "SELECT id, username, role, display_name FROM sb_operator WHERE username=?",
        (username,),
    )
    assert row is not None, f"operator {username} 不存在"
    return OperatorProfile(
        id=int(row["id"]),
        username=row["username"],
        role=row["role"],
        display_name=row["display_name"],
    )


def count_audits(store, action: str) -> int:
    row = store.fetch_one(
        "SELECT COUNT(*) AS c FROM sb_audit_trail WHERE action=?",
        (action,),
    )
    return int(row["c"])


def shadow_rows(store) -> list:
    return store.fetch_all("SELECT * FROM sb_ship_void_shadow ORDER BY id")


def void_state(store, ship_id: int = 1) -> Dict[str, Any]:
    ship = store.fetch_one("SELECT * FROM sb_shipment WHERE id=?", (ship_id,))
    mound = store.fetch_one(
        "SELECT remain_ton FROM sb_salt_mound WHERE id=?",
        (ship["mound_id"] if ship else 1,),
    )
    shadow = store.fetch_all("SELECT id, status FROM sb_ship_void_shadow WHERE ship_id=?", (ship_id,))
    return {
        "ship_rows": int(store.fetch_one("SELECT COUNT(*) AS c FROM sb_shipment WHERE id=?", (ship_id,))["c"]),
        "ship_code": ship["ship_code"] if ship else None,
        "voided": int(ship["voided"]) if ship and "voided" in ship.keys() else 0,
        "remain": float(mound["remain_ton"]) if mound else None,
        "shadow_total": len(shadow),
        "shadow_pending": sum(1 for s in shadow if s["status"] == "pending"),
        "shadow_statuses": [s["status"] for s in shadow],
    }


def latest_snapshot(store, ship_id: int = 1) -> Optional[Dict[str, Any]]:
    return store.fetch_one(
        "SELECT * FROM sb_ship_chain_snapshot WHERE ship_id=? ORDER BY id DESC LIMIT 1",
        (ship_id,),
    )
