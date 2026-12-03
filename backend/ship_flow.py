"""发运扣坨余盐。"""
from __future__ import annotations

import hashlib
import json
import secrets
from typing import Any, Dict, List, Optional

from backend.identity import OperatorProfile
from backend.mutex import ResourceMutex
from backend.policy import BrinePolicy, PolicyViolation
from backend.bindings import StoreBindingMixin
from backend.store import SaltbrineStore

SHIP_ROLLBACK_INTENT_PATH = "/api/ship/rollback/intent"
SHIP_ROLLBACK_CONFIRM_PATH = "/api/ship/rollback/confirm"
SHIP_ROLLBACK_LIST_PATH = "/api/ship/rollback/list"


def _ship_code() -> str:
    return "SHIP-" + secrets.token_hex(4).upper()


def _shadow_code() -> str:
    return "VOID-" + secrets.token_hex(4).upper()


class ShipmentFlow(StoreBindingMixin):
    def __init__(
        self,
        store: Optional[SaltbrineStore] = None,
        policy: Optional[BrinePolicy] = None,
        mutex: Optional[ResourceMutex] = None,
    ) -> None:
        super().__init__(store)
        self._policy_override = policy
        self._mutex_override = mutex

    @property
    def policy(self) -> BrinePolicy:
        if self._policy_override is not None:
            return self._policy_override
        return BrinePolicy(self.store)

    @property
    def mutex(self) -> ResourceMutex:
        if self._mutex_override is not None:
            return self._mutex_override
        return ResourceMutex(self.store)

    def list_shipments(self, limit: int = 60) -> List[Dict[str, Any]]:
        return self.store.fetch_all(
            """
            SELECT sh.*, m.mound_code, m.remain_ton AS mound_remain, g.cert_code
            FROM sb_shipment sh
            JOIN sb_salt_mound m ON m.id=sh.mound_id
            JOIN sb_crystal_grade g ON g.id=sh.grade_cert_id
            ORDER BY sh.shipped_at DESC LIMIT ?
            """,
            (limit,),
        )

    def get_shipment(self, ship_id: int) -> Optional[Dict[str, Any]]:
        return self.store.fetch_one("SELECT * FROM sb_shipment WHERE id=?", (ship_id,))

    def dispatch_deduct(
        self,
        actor: OperatorProfile,
        mound_id: int,
        ship_ton: float,
        consignee: str,
    ) -> Dict[str, Any]:
        mound = self.policy.mound_remain_ok(mound_id, ship_ton)
        cert = self.policy.assert_grade_qualified_for_ship(mound["grade_cert_id"])
        lock_key = f"mound:{mound_id}"
        if not self.mutex.acquire(lock_key, actor.username, ttl_seconds=15):
            raise PolicyViolation("MOUND_LOCKED", "堆坨正在被其它发运占用")
        try:
            fresh = self.store.fetch_one(
                "SELECT remain_ton, grade_cert_id FROM sb_salt_mound WHERE id=?",
                (mound_id,),
            )
            if not fresh or ship_ton > fresh["remain_ton"] + 1e-6:
                raise PolicyViolation("SHIP_RACE", "余盐已变化，请刷新后重试")
            self.policy.assert_grade_qualified_for_ship(fresh["grade_cert_id"])
            code = _ship_code()
            shipped_at = self.store.now_iso()
            new_remain = round(fresh["remain_ton"] - ship_ton, 4)
            with self.store.transaction() as conn:
                conn.execute(
                    "UPDATE sb_salt_mound SET remain_ton=? WHERE id=?",
                    (new_remain, mound_id),
                )
                cur = conn.execute(
                    """
                    INSERT INTO sb_shipment(
                        ship_code, mound_id, grade_cert_id, ship_ton, consignee,
                        shipped_at, dispatcher, voided
                    ) VALUES (?,?,?,?,?,?,?,0)
                    """,
                    (
                        code,
                        mound_id,
                        fresh["grade_cert_id"],
                        ship_ton,
                        consignee,
                        shipped_at,
                        actor.display_name,
                    ),
                )
                ship_id = int(cur.lastrowid)
            self.store.audit(
                "ship_deduct",
                "shipment",
                ship_id,
                actor.username,
                {"ship_code": code, "ship_ton": ship_ton, "remain": new_remain},
            )
            out = self.get_shipment(ship_id) or {}
            out["mound_remain_after"] = new_remain
            return out
        finally:
            self.mutex.release(lock_key, actor.username)

    # ------------------------------------------------------------------
    # 发运回滚：影子作废匣（乙口径）
    # ------------------------------------------------------------------
    def list_shadows(self, limit: int = 60) -> List[Dict[str, Any]]:
        return self.store.fetch_all(
            """
            SELECT v.*, sh.ship_code, m.mound_code
            FROM sb_ship_void_shadow v
            JOIN sb_shipment sh ON sh.id=v.ship_id
            JOIN sb_salt_mound m ON m.id=v.mound_id
            ORDER BY v.requested_at DESC, v.id DESC LIMIT ?
            """,
            (limit,),
        )

    def get_shadow(self, shadow_id: int) -> Optional[Dict[str, Any]]:
        return self.store.fetch_one(
            """
            SELECT v.*, sh.ship_code, sh.voided AS ship_voided, m.mound_code
            FROM sb_ship_void_shadow v
            JOIN sb_shipment sh ON sh.id=v.ship_id
            JOIN sb_salt_mound m ON m.id=v.mound_id
            WHERE v.id=?
            """,
            (shadow_id,),
        )

    def _capture_chain_image(self, ship_id: int) -> Dict[str, Any]:
        """半删竹简须整链拍照：发运→堆坨→分级→封存→采集→纳潮。"""
        ship = self.store.fetch_one(
            """
            SELECT sh.*, m.mound_code, m.stacked_ton, m.remain_ton,
                   g.cert_code, g.grade_class, g.qualified, g.voided AS cert_voided,
                   s.seal_code, s.sealed_brix, s.status AS seal_status,
                   e.pool_code, e.brix_value, e.sampled_at,
                   t.pond_code, t.tide_date
            FROM sb_shipment sh
            JOIN sb_salt_mound m ON m.id=sh.mound_id
            JOIN sb_crystal_grade g ON g.id=sh.grade_cert_id
            JOIN sb_brine_seal s ON s.id=g.brine_seal_id
            JOIN sb_evap_reading e ON e.id=s.evap_reading_id
            LEFT JOIN sb_tide_ledger t ON t.id=e.tide_ledger_id
            WHERE sh.id=?
            """,
            (ship_id,),
        )
        if not ship:
            raise PolicyViolation("SHIP_MISSING", "发运单不存在")
        canonical = json.dumps(ship, sort_keys=True, ensure_ascii=False, default=str)
        digest = "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        return {"image": ship, "digest": digest}

    def request_rollback_shadow(
        self,
        actor: OperatorProfile,
        ship_id: int,
        reason: str,
    ) -> Dict[str, Any]:
        """半删意图只入影子作废匣，正式发运栏零改。"""
        lock_key = f"ship:{ship_id}"
        if not self.mutex.acquire(lock_key, actor.username, ttl_seconds=20):
            raise PolicyViolation("SHIP_ROLLBACK_LOCK", "发运回滚正在卡位，请稍后重试")
        try:
            ship = self.get_shipment(ship_id)
            if not ship:
                raise PolicyViolation("SHIP_MISSING", "发运单不存在")
            if int(ship.get("voided") or 0) == 1:
                raise PolicyViolation("SHIP_ALREADY_VOID", "发运单已作废，禁止重复回滚")
            pending = self.store.fetch_one(
                "SELECT id FROM sb_ship_void_shadow WHERE ship_id=? AND status='pending'",
                (ship_id,),
            )
            if pending:
                raise PolicyViolation(
                    "SHIP_ROLLBACK_LOCK", "发运回滚卡位冲突（已有待确认影子匣），请稍后重试"
                )
            image = self._capture_chain_image(ship_id)
            if not image["digest"]:
                raise PolicyViolation("SHIP_IMAGE_MISSING", "整链影像缺失，禁止回滚")
            code = _shadow_code()
            now = self.store.now_iso()
            with self.store.transaction() as conn:
                snap_cur = conn.execute(
                    """
                    INSERT INTO sb_ship_chain_snapshot(
                        ship_id, image_json, image_digest, captured_by, captured_at
                    ) VALUES (?,?,?,?,?)
                    """,
                    (ship_id, json.dumps(image["image"], ensure_ascii=False, default=str), image["digest"], actor.username, now),
                )
                snapshot_id = int(snap_cur.lastrowid)
                shadow_cur = conn.execute(
                    """
                    INSERT INTO sb_ship_void_shadow(
                        shadow_code, ship_id, mound_id, ship_ton, reason, status,
                        requested_by, requested_at, snapshot_id
                    ) VALUES (?,?,?,?,?, 'pending', ?,?,?)
                    """,
                    (
                        code,
                        ship_id,
                        ship["mound_id"],
                        ship["ship_ton"],
                        reason.strip() or "未填回滚原因",
                        actor.username,
                        now,
                        snapshot_id,
                    ),
                )
                shadow_id = int(shadow_cur.lastrowid)
            self.store.audit(
                "ship_rollback_intent",
                "ship_void_shadow",
                shadow_id,
                actor.username,
                {"shadow_code": code, "ship_id": ship_id, "snapshot_id": snapshot_id, "digest": image["digest"]},
            )
            out = self.get_shadow(shadow_id) or {}
            out["snapshot_digest"] = image["digest"]
            out["snapshot_id"] = snapshot_id
            return out
        finally:
            self.mutex.release(lock_key, actor.username)

    def confirm_rollback(
        self,
        actor: OperatorProfile,
        cosign: Any,
        shadow_id: int,
    ) -> Dict[str, Any]:
        """双签后原子升正：正式发运栏与影子匣同一事务成对落地。

        cosign 可为另一名写权限专员的会话身份（OperatorProfile），或其用户名。
        """
        cosigner: Optional[Dict[str, Any]]
        if isinstance(cosign, OperatorProfile):
            if cosign.role != "writer":
                raise PolicyViolation("SHIP_COSIGN_INVALID", "双签专员无写权限")
            cosigner = {"username": cosign.username, "role": cosign.role}
        else:
            cosigner = self.store.fetch_one(
                "SELECT username, role FROM sb_operator WHERE username=? AND active=1",
                (str(cosign or ""),),
            )
        if not cosigner or cosigner["role"] != "writer":
            raise PolicyViolation("SHIP_COSIGN_INVALID", "双签专员不存在或无写权限")
        if not cosigner["username"] or cosigner["username"] == actor.username:
            raise PolicyViolation("SHIP_COSIGN_REQUIRED", "回滚升正须另一名写权限专员双签")
        cosign_username = cosigner["username"]

        shadow = self.get_shadow(shadow_id)
        if not shadow:
            raise PolicyViolation("SHIP_SHADOW_MISSING", "影子作废匣不存在")
        if shadow["status"] != "pending":
            raise PolicyViolation("SHIP_SHADOW_SETTLED", "影子作废匣已结算，禁止重复升正")
        snapshot = self.store.fetch_one(
            "SELECT image_digest FROM sb_ship_chain_snapshot WHERE id=? AND ship_id=?",
            (shadow["snapshot_id"], shadow["ship_id"]),
        )
        if not snapshot or not snapshot["image_digest"]:
            raise PolicyViolation("SHIP_IMAGE_MISSING", "整链影像缺失，禁止动正式发运栏")
        if int(shadow["ship_voided"] or 0) == 1:
            raise PolicyViolation("SHIP_ALREADY_VOID", "发运单已作废，禁止重复升正")

        now = self.store.now_iso()
        with self.store.transaction() as conn:
            # 先抢占匣：并发双签只许一方结算；未抢到则整笔回滚（含余盐回补）
            settled = conn.execute(
                """
                UPDATE sb_ship_void_shadow
                SET status='confirmed', confirmed_by=?, confirmed_at=?
                WHERE id=? AND status='pending'
                """,
                (cosign_username, now, shadow_id),
            )
            if settled.rowcount != 1:
                raise PolicyViolation("SHIP_SHADOW_SETTLED", "影子作废匣已被结算，禁止重复升正")
            # 正式发运栏升正作废态
            conn.execute(
                "UPDATE sb_shipment SET voided=1 WHERE id=? AND voided=0",
                (shadow["ship_id"],),
            )
            # 余盐回补（只此一次）
            conn.execute(
                "UPDATE sb_salt_mound SET remain_ton = ROUND(remain_ton + ?, 4) WHERE id=?",
                (shadow["ship_ton"], shadow["mound_id"]),
            )
        self.store.audit(
            "ship_rollback_confirm",
            "ship_void_shadow",
            shadow_id,
            actor.username,
            {"cosign": cosign_username, "ship_id": shadow["ship_id"], "ship_ton": shadow["ship_ton"]},
        )
        out = self.get_shadow(shadow_id) or {}
        out["ship_voided"] = 1
        return out

    def reject_rollback(self, actor: OperatorProfile, shadow_id: int, reason: str) -> Dict[str, Any]:
        shadow = self.get_shadow(shadow_id)
        if not shadow:
            raise PolicyViolation("SHIP_SHADOW_MISSING", "影子作废匣不存在")
        if shadow["status"] != "pending":
            raise PolicyViolation("SHIP_SHADOW_SETTLED", "影子作废匣已结算")
        self.store.execute(
            "UPDATE sb_ship_void_shadow SET status='rejected' WHERE id=?",
            (shadow_id,),
        )
        self.store.audit(
            "ship_rollback_reject",
            "ship_void_shadow",
            shadow_id,
            actor.username,
            {"reason": reason},
        )
        return self.get_shadow(shadow_id) or {}
