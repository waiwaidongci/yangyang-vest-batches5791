# 海事训练馆救生衣晾晒周转编组

青屿海训馆设备内务组，每天下课后安排归还物品晾晒周转。 潮湿归还批的含水、用时和材料记录，以及不同晾架容量。

- 只按到达次序排架造成周转慢的批次占位
- 常用欧式中心会拆开相连的相似归还批
- 每组可能超过晾架实际容量

值班组按相似归还批、晾架和后续轮次处理，签核排架清单。

## 模型与模块

算法为 归一化谱聚类与晾晒排架。主要业务模块为归还批次、相似图、晾晒排架单。该任务只安排晾晒资源和顺序。设备检查仍由现场人员负责。

## 签核后的补测重排

排架单签核后仍会有晚到的补测读数。分析员在 `POST /api/runs/{run_id}/revise` 提交更正读数，生成一张新的重排清单；原签核单保持不变，也仍可下载。

- **重算相似图**：用更正后的含水与干燥用时重建高斯相似图并做归一化谱切分，组数沿用原单的 `clusters`。新聚类按与原单成员重合最多的方式沿用原组号，避免读数微调就让组名漂移。
- **已上架批次留原槽**：签核单上挂杆时间已过的波次（或 `hung_batch_ids` 明指的批次）视为已上架，保留原架区、波次号、槽位和挂杆时刻；同波仍只归一组，取原签核组号。该波按更正后的最慢一批才卸架，卸架后再等 `turnaround_buffer_min` 才腾架。
- **重排余下波次**：从各架区实际可再用时刻起，按最早最晚开工时刻（latest start）依次排波，每波仍是同一组、整批上架、不超过架位容量。
- **换组取舍**：余下批次可以换组，但只按“各交期档按时交付的件数”比较，先保最早一档再保下一档。各档交付件数相同时，优先让更正后相似图上亲近的批次同组；接近度按成对亲和权重计，不会因为简单并组而虚增。
- **新清单内容**：每批带 `original_timing_group`、`revised_timing_group`、`recomputed_timing_group`、`rack_pinned`、`group_changed`；`group_changes` 列出所有换组批次，`delivery_shortfall` 按架区和各时点比较新旧清单累计交付件数，给出比原单少交的件数（`fewer_vest_count`）。
- **幂等与追加**：同一组更正读数重复提交返回原重排单；不同读数会生成新的重排单，可逐次折叠晚到的补测记录。重排单也需 `POST /api/runs/{run_id}/review` 复核通过后才可正式导出 `items`、`group_changes`、`shortfall`。
- **列表与导出**：`GET /api/runs/{run_id}/revisions` 列出某签核单的全部重排单（查阅账号只看已批准项）。

```json
POST /api/runs/1/revise
{
  "corrections": [{"batch_id": "VEST-WET-01", "estimated_dry_min": 300}],
  "now_min": 485,
  "hung_batch_ids": ["VEST-AM-01"]
}
```

`now_min` 为台账当日相对 00:00 的分钟数；早于该时刻开始的签核波次视为已上架。`corrections` 中每条可只给 `estimated_dry_min`、只给 `wetness_pct`，或两者都给；同一批次只能有一条。

## 启动与接口

业务入口为 FastAPI JSON 与 CSV。`/api/openapi.json` 提供接口契约，`/api/spec` 提供本项目列名、参数范围和请求示例参数。

| 服务 | 作用 | 本机映射 |
|---|---|---|
| gateway | Nginx API 反向代理 | `127.0.0.1:18466` |
| backend | FastAPI 认证、台账、运行和审计 | `127.0.0.1:19466` |
| worker | 顺序处理分析任务并提交结果 | 容器网络 |
| db | PostgreSQL 持久化 | `127.0.0.1:17966` |
| redis | 唤醒计算 worker | 容器网络 |

`Docker Compose` 中 API 和 worker 使用同一本地 Python 3.11 镜像。数据库负责保存任务，Redis 用于唤醒，worker 同时轮询待办。演示模式启动时初始化一次，也可手工运行 `docker compose exec -T backend python -m scripts.seed_demo`。修改 JWT 密钥可在 `.env` 设置 `JWT_SECRET`。数据库演示配置和绑定均面向本机；`SEED_DEMO=false` 时不会自动创建演示账号或台账。此版本每栈运行一个 worker。

| 账号 | 权限 |
|---|---|
| `analyst@demo.local` | 导入、查看原始台账、提交分析、查看结果 |
| `admin@demo.local` | 分析员权限，以及批准或退回结果、查审计 |
| `viewer@demo.local` | 看台账摘要、获批结果及正式导出 |

三个演示账号的口令均为 `Demo-2611!`。

```bash
cp .env.example .env
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:18466/api/health
```

可用下面的脚本验证三个登录，取原始 CSV 并重新导入。重复导入同名台账会返回 409。

```bash
#!/usr/bin/env bash
set -euo pipefail
base=http://127.0.0.1:18466/api
login() {
  curl -fsS "$base/auth/login" -H 'Content-Type: application/json'     --data "{\"email\":\"$1@demo.local\",\"password\":\"Demo-2611!\"}" |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])'
}
analyst=$(login analyst)
admin=$(login admin)
viewer=$(login viewer)
curl -fsS "$base/spec"
curl -fsS "$base/datasets/demo.csv" -H "Authorization: Bearer $analyst" -o /tmp/yangyang-vest-batches-demo.csv
python3 -c 'import json,sys; print(json.dumps({"name":"验收回导台账","csv":open(sys.argv[1],encoding="utf-8-sig").read()}))'   /tmp/yangyang-vest-batches-demo.csv | curl -fsS "$base/datasets" -H "Authorization: Bearer $analyst"   -H 'Content-Type: application/json' --data-binary @-
```

## 一班的验收流程

1. 08:20，分析员导入 `yangyang-vest-batches-demo.csv` 的演示副本，记录 `POST /api/datasets` 返回的 `id` 和校验值。
2. 08:25，核对 `GET /api/datasets/{id}?limit=3` 的读数和 `/api/spec` 的参数。
3. 08:30，调用 `POST /api/runs`，发送 `{"dataset_id": 2, "label": "交班试算", "settings": {}}`，替换为实际导入 ID。空设置使用项目默认参数。
4. 08:31，轮询 `GET /api/runs/{run_id}` 至 `completed` 或 `failed`，核对 `metrics`、`items`、`details`。
5. 08:40，负责人调用 `POST /api/runs/{run_id}/review`，发送 `{"decision":"approved","note":"已核对输入、计算和业务建议"}`。
6. 08:45，使用查阅账号下载 `GET /api/runs/{run_id}/export/items` 与 `/export/metrics`。写入请求和私有读取需要 `Authorization: Bearer <access_token>`。
7. 08:50，负责人在 `GET /api/audit` 核对导入、排队、执行、完成及复核状态。

状态和角色集中在 `backend/src/constants/workflow.py`，由 API schema、服务和数据表引用。项目模型在 `backend/src/domain`，依次包含数据契约、演示采样、行校验、拟合、评估和业务决策。项目首次在容器数据库运行时由 `backend/migrations/bootstrap.py` 建表。用 `docker compose down` 停止，演示验收完成后可用 `docker compose down -v --remove-orphans` 移除演示卷。
