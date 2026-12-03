# 盐田晒卤结晶台（27-saltbrine）

**所属领域**：其它垂类 · 盐业晒卤结晶与堆坨发运

## 主链路

纳潮池账登记 → 蒸发池卤度采集 → 卤度快照封存 → 结晶出盐分级 → 堆坨入库 → 发运扣坨余盐

## 技术栈

- FastAPI + SQLite（`SALTBRINE_DB`）
- Vue 3 CDN 多页前台（全中文）
- 单服务 Docker，端口 **13140**

## 一键起栈

```bash
cd projects/27-saltbrine
docker compose up -d --build
```

浏览器访问 `http://127.0.0.1:13120/login`

## 本地开发

```bash
pip install -r requirements.txt
set SALTBRINE_DB=data/saltbrine.db
uvicorn app:app --host 127.0.0.1 --port 13140
pytest
```

## 账号

| 账号 | 口令 | 权限 |
|------|------|------|
| salter | brine-demo | 写 |
| viewer | brine-demo | 只读 |
| keeper | brine-demo | 写（发运回滚双签） |

## 发运回滚口径（saltbrine-10）

主链路：**发运回滚须整笔事务或影子作废择一**。本项目选定乙口径：

- 半删意图只入影子作废匣 `sb_ship_void_shadow`（`pending`），正式发运栏零改；
- 半删竹简须整链拍照入编年 `sb_ship_chain_snapshot`（哈希摘要），缺影像禁动正式栏；
- 专员双签后，正式发运栏 `voided=1` 与影子匣 `confirmed` 在同一数据库事务内原子升正；
- 不得削竹冒充全撤；两边口径不得混用。

对应测试：`tests/sb_f10_rollback_jia.py`、`tests/sb_f10_ship_ui_yi.py`、
`tests/sb_f10_rollback_race.py`；并发演练脚本 `race_sb_f10_ship_rollback.py`。

## 空桩

- `backend/refract_stub.py` 外置折光盐度计
- `backend/humidity_stub.py` 滩面湿度仪

未接通时禁止用缓存顶替 live 读数。

## 后端模块

`store` `identity` `mutex` `policy` `tide_flow` `evaporate_flow` `brine_seal_flow` `crystal_flow` `mound_flow` `ship_flow` `refract_stub` `humidity_stub` `chronicle`