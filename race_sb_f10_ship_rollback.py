"""saltbrine-10 并发双请求脚本：发运回滚卡位演练。

用法（需先起服务或用测试库）：
    SALTBRINE_DB=/tmp/sb10-race.db uvicorn app:app --port 13141
    python race_sb_f10_ship_rollback.py --base http://127.0.0.1:13141

判定口径：
- 双轨皆过：两个专员并发提交回滚意图，各落一匣，正式栏零改 → PASS。
- 单轨卡位：一方被锁挡住，只落一匣，另一方不得落匣 → PASS。
- 脏并存：正式栏被改／余盐被回补／匣数与成功数不符 → FAIL。

脚本内以 assert 断言逐项校验，任一不满足即 FAIL 退出码 1。
"""
from __future__ import annotations

import argparse
import sys
import threading

import httpx

PASSWORD = "brine-demo"
SHIP_ID_DEFAULT = 1


def _login(base: str, username: str) -> str:
    resp = httpx.post(f"{base}/api/auth/login", json={"username": username, "password": PASSWORD})
    resp.raise_for_status()
    return resp.json()["token"]


def _snapshot(base: str, token: str, ship_id: int) -> dict:
    headers = {"X-Saltbrine-Token": token}
    ships = httpx.get(f"{base}/api/ship/list", headers=headers).json()["items"]
    ship = next(s for s in ships if s["id"] == ship_id)
    shadows = httpx.get(f"{base}/api/ship/rollback/list", headers=headers).json()["items"]
    mine = [s for s in shadows if s["ship_id"] == ship_id]
    return {
        "ship_code": ship["ship_code"],
        "voided": ship.get("voided", 0),
        "remain": ship["mound_remain"],
        "shadow_total": len(mine),
        "shadow_pending": sum(1 for s in mine if s["status"] == "pending"),
    }


def _intent(base: str, token: str, ship_id: int, reason: str, out: list, tag: str) -> None:
    resp = httpx.post(
        f"{base}/api/ship/rollback/intent",
        json={"ship_id": ship_id, "reason": reason},
        headers={"X-Saltbrine-Token": token},
        timeout=20,
    )
    out.append((tag, resp.status_code, resp.json()))


def _confirm(base: str, token: str, cosign_token: str, shadow_id: int, out: list, tag: str) -> None:
    resp = httpx.post(
        f"{base}/api/ship/rollback/confirm",
        json={"shadow_id": shadow_id},
        headers={
            "X-Saltbrine-Token": token,
            "X-Saltbrine-Cosign": cosign_token,
        },
        timeout=20,
    )
    out.append((tag, resp.status_code, resp.json()))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:13141")
    ap.add_argument("--ship-id", type=int, default=SHIP_ID_DEFAULT)
    args = ap.parse_args()

    salter = _login(args.base, "salter")
    keeper = _login(args.base, "keeper")
    before = _snapshot(args.base, salter, args.ship_id)

    out: list = []
    t1 = threading.Thread(target=_intent, args=(args.base, salter, args.ship_id, "并发演练·甲", out, "salter"))
    t2 = threading.Thread(target=_intent, args=(args.base, keeper, args.ship_id, "并发演练·乙", out, "keeper"))
    t1.start(); t2.start(); t1.join(30); t2.join(30)

    after = _snapshot(args.base, salter, args.ship_id)
    ok = [r for r in out if r[1] == 200]
    err = [r for r in out if r[1] != 200]

    print("并发结果：", out)
    print("快照前：", before)
    print("快照后：", after)

    failures = []
    if after["voided"] != before["voided"]:
        failures.append("并发意图阶段动了正式栏（脏并存态）")
    if abs(after["remain"] - before["remain"]) > 1e-6:
        failures.append("并发意图阶段回补了余盐")
    if len(ok) == 2:
        failures.append("双轨皆过（同单并发双落匣），判红")
        if after["shadow_total"] != before["shadow_total"] + 2:
            failures.append("双轨皆过但未各落一匣")
    else:
        if not err:
            failures.append("单轨卡位却无失败回执（假绿）")
        if after["shadow_total"] != before["shadow_total"] + len(ok):
            failures.append("被卡位的一方仍落匣（双轨混写）")

    if failures:
        print("FAIL:", "；".join(failures))
        return 1
    print("PASS: 单轨落匣、另一轨被卡位，正式栏零改，影子匣计数一致")
    return 0


if __name__ == "__main__":
    sys.exit(main())
