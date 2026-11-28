# 初始结构

`src/models/tables.py` 定义初始关系结构。API 启动时显式创建演示库的表；此版本只包含初始 schema。需要在已有部署升级表结构时，应单独引入版本化迁移。

## 班次封签（本轮新增）

新增 `business_shifts`、`business_shift_state` 两张表，并给 `business_evidence` 增加可空的 `shift_id`；`business_evidence` 原有记录由启动引导归入当时的首个班次。启动时 `shifts.ensure_schema` 只对 `shift_id` 做一次 `ADD COLUMN IF NOT EXISTS`，兼容已存在 `business_evidence` 的旧库；新建库则由 `create_all` 直接建全。生产升级仍应走独立版本化迁移。
