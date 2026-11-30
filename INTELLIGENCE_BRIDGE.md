# 采集链路 → 智慧情报系统桥接（brief_bridge）

日期：2026-11-30 ｜ 基线：`acc77f4`（方案 A 超时修复） ｜ 状态：已验证 PASS，待推送

## 1. 目标

把已修复的合规采集链路（planner query_plan → collector 并发采集 → provenance 硬校验）
直接衔接到智慧情报系统（intelligence_center_service），实现：

```
查询 → EvidencePlannerAgent(task_3) → CompliantCollectorAgent(task_3b)
     → validate_provenance（四要素硬校验）
     → normalize_evidence_items（扁平化 + 相关性计算）
     → generate_intelligence_brief（分类评分 + 关键词库 + 日简报落盘）
```

## 2. 变更清单

| 文件 | 变更 |
| --- | --- |
| `backend/intelligence/brief_bridge.py` | 新增：桥接层（normalize / relevance / pipeline / sync 包装） |
| `backend/api/main.py` | 新增 `POST /v1/intelligence/brief/run`，超时预算与 /v1/query 一致（90s） |
| `backend/services/intelligence_center_service.py` | 修复：有证据但未过 watchlist 门槛时如实列出证据清单（按相关性+评分排序），替换误导性的 "No evidence items attached yet" |
| `src/acquisition/providers.py` | RSS 相关性调序：多词命中排前，单命中（纯国家名泛新闻）沉底；召回集合不变 |
| `tests/test_brief_bridge.py` | 新增 13 项：扁平化 / provenance 拒收 / relevance / 简报展示 / 管道传递 |
| `tests/test_acquisition.py` | 新增 1 项：RSS 多词命中优先排序 |
| `scripts/run_brief_bridge_validation.py` | 真实端到端验证脚本，结果留档 `data/intelligence_bridge_run.json` |

## 3. 验证结果（真实网络采集，3 轮）

| 指标 | 值 |
| --- | --- |
| 查询 | `Kazakhstan mining machinery` |
| 实际执行查询 | anchor + 采购/海关长模板共 3 条 |
| raw_count | 10 |
| provenance 通过 | 10 / 10（0 拒收，0 robots deny） |
| 简报条目 | 10，落盘 `backend/reports/intelligence_briefs/2026-11-30.md` |
| 耗时 | 30.2s / 35.7s / 38.4s（< 90s 预算） |
| 全量测试 | 48/48 通过（原 33 + 采集 1 + 桥接 14） |

## 4. 真实数据暴露的问题（不回避）

1. **简报空 watchlist 误导展示**：评分器 6 维平均 ≥50 才进 watchlist，RSS 新闻类条目
   （score 25-29）全部达不到，旧逻辑在有 10 条真实证据时仍显示 "No evidence items
   attached yet"。已修复为「Collected evidence (below watchlist threshold)」如实清单。
2. **源覆盖缺口（本次未修，属源运营任务）**：10 条真实召回全部来自 astanatimes
   综合新闻源（rel=1，仅命中 "kazakhstan"），采矿机械内容在源层面不存在。
   6 个配置源中 time_kz/informburo 处于 disabled。治本需要新增行业/商务 feed
   （矿业、工程、采购类，配 robots 核查与真实召回验证），排序机制已就位，
   新源接入后多词命中条目会自动排到简报证据区顶部。
3. **相关性排序已生效但本次无区分度**：全部条目 rel=1，排序机制留待新源验证。

## 5. 使用方式

```bash
# API
curl -X POST http://127.0.0.1:8000/v1/intelligence/brief/run \
  -d '{"query":"Kazakhstan mining machinery","topics":"mining trade",
       "countries":["Kazakhstan"],"industries":["mining"]}'

# 脚本
python scripts/run_brief_bridge_validation.py
```

简报为内部草稿（DRAFT），外发仍被情报系统规则阻止；political/sanctions 类信号
走人工审批边界，与本桥接一致。
