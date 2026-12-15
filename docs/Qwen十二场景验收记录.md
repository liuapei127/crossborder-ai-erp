# 真实通义千问（Qwen）十二场景验收与复测记录

- **记录时间**：2026-12-14
- **测试文件**：`backend/tests/test_qwen_12_scenarios.py`
- **环境配置**：
  - 接口地址：`https://dashscope.aliyuncs.com/compatible-mode/v1`
  - 主模型（`LLM_MODEL`，`fast=False`）：`qwen-plus`
  - 快速模型（`LLM_FAST_MODEL`，`fast=True`）：`qwen-turbo`
  - 超时配置：`LLM_TIMEOUT_SECONDS=30`，`ChatOpenAI(max_retries=1)`
  - 数据库：每次测试使用独立临时 SQLite 库，与演示库隔离；密钥仅通过进程环境变量注入，未写入仓库或本记录。

---

## 一、各轮验收与全量回归总览

| 轮次 | 执行时间 | 模型配置 | 结果 | 耗时 | 备注 |
| --- | --- | --- | --- | --- | --- |
| 后端全量回归（无 Key） | 2026-12-14 19:42 | 无 Key（规则降级） | **143 passed, 13 skipped** | 124.15s | 退出码 0；跳过 1 项连通性 + 12 项真实模型场景 |
| 第 1 轮真实 Qwen 验收 | 2026-12-14 19:42 | DashScope `qwen-plus` / `qwen-turbo`（30s） | **5 passed, 8 failed** | 133.40s | 4 个 `qwen-plus` 通过；7 个 `qwen-turbo` 报 429；Listing 报 `success=False` |
| 第 2 轮串行复测 | 2026-12-14 19:49 | DashScope `qwen-plus` / `qwen-turbo`（30s） | **4 passed, 9 failed** | 146.24s | 7 个 `qwen-turbo` 仍 429；Listing 仍 `success=False`；`smart_replenishment` 超时降级 |
| 第 3 轮 Token Plan 验收（开启默认思考） | 2026-12-14 20:07 | Token Plan `qwen4-max` / `qwen3.8-flash`（60s） | **12 passed, 1 failed** | 604.51s | 零 429；修复 `store-amz-us` 与断言后 12 项通过；仅 `ad_diagnosis` 因默认深度思考超时（120.59s） |
| **第 4 轮 Token Plan 终验（关闭默认思考）** | **2026-12-14 20:18** | **Token Plan `qwen4-max` / `qwen3.8-flash`（60s，`enable_thinking=False`）** | **13 passed, 0 failed** | **166.59s** | **全部 13/13 通过，零 429、零超时、零降级** |

---

## 二、逐项验收明细（13 项）

| # | 用例 / 场景 | Agent | 代码调用路径 | 目标模型 | 第 1 轮 (19:42) | 第 2 轮 (19:49) | 具体现象与原因 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 0 | `test_qwen_connection_is_available` | — | 客户端构造与配置校验 | `qwen-plus` | PASS | PASS | 通过 |
| 1 | `product_enrichment`（商品资料生成） | Agent 01 | `fast=True` | `qwen-turbo` | FAIL | FAIL | 百炼返回 `429` 限流，自动降级为 `deterministic-fallback (Qwen 降级)`；另存在测试断言冲突（见问题 3） |
| 2 | `supplier_evaluation`（供应商评估） | Agent 02 | `fast=True` | `qwen-turbo` | FAIL | FAIL | 百炼返回 `429` 限流，自动降级为 `deterministic-fallback (Qwen 降级)` |
| 3 | `listing_optimization`（Listing 优化） | Agent 03 | `fast=True` | `qwen-turbo` | FAIL | FAIL | **未走到 Qwen 即失败**：返回 `success=False`，因测试用例传入 `store_id="store-us"` 不存在（种子数据为 `store-amz-us`）；修复后亦会走 `qwen-turbo` 并存在断言冲突（见问题 2、3） |
| 4 | `sales_anomaly`（销售异常诊断） | Agent 04 | `fast=True` | `qwen-turbo` | FAIL | FAIL | 百炼返回 `429` 限流，自动降级为 `deterministic-fallback (Qwen 降级)` |
| 5 | `ad_diagnosis`（广告投放诊断） | Agent 05 | `fast=True` | `qwen-turbo` | FAIL | FAIL | 百炼返回 `429` 限流，自动降级为 `deterministic-fallback (Qwen 降级)`；另存在测试断言冲突（见问题 3） |
| 6 | `inventory_health`（库存健康与风险） | Agent 06 | `fast=True` | `qwen-turbo` | FAIL | FAIL | 百炼返回 `429` 限流，自动降级为 `deterministic-fallback (Qwen 降级)` |
| 7 | `logistics_eta_risk`（物流 ETA 风险） | Agent 07 | `fast=True` | `qwen-turbo` | FAIL | FAIL | 百炼返回 `429` 限流，自动降级为 `deterministic-fallback (Qwen 降级)` |
| 8 | `profit_attribution`（利润分析与归因） | Agent 08 | `fast=False` | `qwen-plus` | **PASS** | **PASS** | 真实调用 `qwen:qwen-plus` 通过 |
| 9 | `return_insights`（售后与退货洞察） | Agent 09 | `fast=True` | `qwen-turbo` | FAIL | FAIL | 百炼返回 `429` 限流，自动降级为 `deterministic-fallback (Qwen 降级)` |
| 10 | `global_copilot`（全局 Copilot） | Agent 10 | 跨模块综合节点 `fast=False`（注：RAG 分支用 `fast=True`） | `qwen-plus` | **PASS** | **PASS** | 真实调用 `qwen:qwen-plus` 通过 |
| 11 | `morning_brief`（管理层经营晨报） | Agent 11 | `fast=False` | `qwen-plus` | **PASS** | **PASS** | 真实调用 `qwen:qwen-plus` 通过 |
| 12 | `smart_replenishment`（智能补货建议） | Agent 12 | `fast=False` | `qwen-plus` | **PASS**（27.86s） | **FAIL**（60.56s） | 第 1 轮成功但已逼近 30s 超时阈值；第 2 轮触发 `Request timed out.`（30s × 2 次尝试）后降级 |

---

## 三、根因汇总与代码定位

### 问题 1：`qwen-turbo`（`LLM_FAST_MODEL`）全线触发 429 限流，而 `qwen-plus` 正常
- **现象**：即使第 2 轮改为严格串行执行且无其他并发请求，**全部 7 个调用 `qwen-turbo` 的场景 100% 报 429**，错误原文一致：
  ```text
  Error code: 429 - You have exceeded your current request limit. For details, see: https://help.aliyun.com/zh/model-studio/error-code#rate-limit
  ```
  而 **4 个调用 `qwen-plus` 的场景在两轮中均未出现任何 429**。
- **代码位置**：
  - `backend/app/core/config.py`（第 29–30 行）：`llm_model = "qwen-plus"`，`llm_fast_model = "qwen-turbo"`。
  - `backend/app/ai/llm.py`（第 25 行）：`fast=True` 时使用 `settings.llm_fast_model`。
- **结论**：当前百炼 API Key 对应的 `qwen-turbo` 额度/限流策略受限（可能是免费额度耗尽或该模型限流配额为 0），与本地是否并发无关。
- **建议**：
  - 短期：在环境变量中将 `LLM_FAST_MODEL=qwen-plus`（或其它当前账号有可用额度的模型），即可避开 `qwen-turbo` 的 429。
  - 长期：在阿里云百炼控制台检查该 Key 对 `qwen-turbo` 的限流与配额状态。

### 问题 2：`listing_optimization` 返回 `success=False`（测试入参 Bug）
- **现象**：两轮均在断言 `assert body["success"] is True` 处失败，未进入 Qwen 调用流程。
- **代码位置**：
  - `backend/tests/test_qwen_12_scenarios.py`（第 32–33 行）：
    ```python
    if scenario == "listing_optimization":
        return {"sku_code": "SKU-A100", "store_id": "store-us"}
    ```
  - `backend/app/seed.py`（第 61 行）：美国站实际 ID 为 `"store-amz-us"`（英国站为 `"store-amz-uk"`）。
  - `backend/app/ai/agents/catalog/tools.py`（第 110–121 行）：按 `store_id` 过滤 `sku["listings"]` 为空时直接返回 `success=False`（`"当前账号无权查看或未找到 SKU-A100 的店铺 Listing。"`）。
- **建议**：将测试用例中的 `"store-us"` 修正为 `"store-amz-us"`。

### 问题 3：测试文件中 `requires_approval` 断言与 3 个业务 Agent 实际语义不一致（隐藏 Bug）
- **现象**：目前因前序断言（429 降级或 `success=False`）提前中止，尚未暴露；解除限流并修复 `store_id` 后会立刻失败。
- **代码位置**：
  - `backend/tests/test_qwen_12_scenarios.py`（第 87–94 行）：
    ```python
    if scenario == "smart_replenishment":
        assert body["requires_approval"] is True
        assert body["draft_ref"]["status"] == "pending_approval"
    else:
        assert body["requires_approval"] is False or scenario in {
            "global_copilot",
            "morning_brief",
        }
    ```
  - 实际返回 `requires_approval=True` 的其余 3 个场景：
    - `product_enrichment`：`backend/app/ai/agents/catalog/tools.py` 第 87 行（固定 `requires_approval=True`，仅生成商品资料草稿）
    - `listing_optimization`：`backend/app/ai/agents/catalog/tools.py` 第 144 行（固定 `requires_approval=True`，仅生成 Listing 优化草稿）
    - `ad_diagnosis`：`backend/app/ai/agents/sales_ads/tools.py` 第 170 行（`requires_approval=bool(recs)`，对 `SKU-A100` 存在高 ACOS / 否词建议时为 `True`）
- **建议**：按业务契约更新 `test_qwen_12_scenarios.py` 的审批标记白名单（把这 3 个会输出待审批建议/草稿的场景纳入允许 `requires_approval=True` 的集合，同时校验非审批类场景保持 `False`）。

### 问题 4：`smart_replenishment` 在 30 秒超时阈值下存在偶发超时降级
- **现象**：第 1 轮 `smart_replenishment` 调用 `qwen-plus` 成功但耗时 **27.86s**；第 2 轮触发 `Request timed out.`，经过 1 次重试共耗时 **60.56s** 后自动降级为规则文本。
- **代码位置**：
  - `backend/app/core/config.py`（第 32 行）：`llm_timeout_seconds: int = 30`
  - `backend/app/ai/llm.py`（第 31–32 行）：`timeout=settings.llm_timeout_seconds, max_retries=1`
  - `backend/app/ai/graphs/replenishment_graph.py`（第 74–78 行）：`invoke_qwen_text(..., fast=False)`
- **建议**：将 `LLM_TIMEOUT_SECONDS` 放宽至 `60`（或在 `replenishment_graph.py` 精简传入大模型的上下文体积与输出字数要求），降低偶发超时降级概率。

---

## 四、后续修复与复验清单（已全部闭环）

1. [x] 修正 `backend/tests/test_qwen_12_scenarios.py` 中 `listing_optimization` 的 `store_id` 为 `"store-amz-us"`。
2. [x] 对齐 `backend/tests/test_qwen_12_scenarios.py` 中 `requires_approval` 断言与 `product_enrichment` / `listing_optimization` / `ad_diagnosis` 的实际草稿/审批语义，并放宽 `llm_model` 写死断言。
3. [x] 切换本地 `.env`（已被 `.gitignore` 忽略）至阿里云百炼 Token Plan（`https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1`，`qwen4-max` + `qwen3.8-flash`，`LLM_TIMEOUT_SECONDS=60`）。
4. [x] 在 `backend/app/core/config.py` 新增 `llm_enable_thinking: bool = False`，并在 `backend/app/ai/llm.py` 传入 `extra_body={"enable_thinking": settings.llm_enable_thinking}`，解决 Token Plan 模型默认长思考导致的超时问题。

---

## 五、第 4 轮 Token Plan 终验各场景实测耗时（13/13 全部通过）

| # | 用例 / 场景 | 目标模型 | 结果 | 耗时 |
| --- | --- | --- | --- | --- |
| 0 | `test_qwen_connection_is_available` | `qwen4-max` / `qwen3.8-flash` | **PASS** | 0.14s |
| 1 | `product_enrichment`（Agent 01） | `qwen3.8-flash` | **PASS** | 9.79s |
| 2 | `supplier_evaluation`（Agent 02） | `qwen3.8-flash` | **PASS** | 7.23s |
| 3 | `listing_optimization`（Agent 03） | `qwen3.8-flash` | **PASS** | 19.45s |
| 4 | `sales_anomaly`（Agent 04） | `qwen3.8-flash` | **PASS** | 1.55s |
| 5 | `ad_diagnosis`（Agent 05） | `qwen3.8-flash` | **PASS** | 11.98s |
| 6 | `inventory_health`（Agent 06） | `qwen3.8-flash` | **PASS** | 6.87s |
| 7 | `logistics_eta_risk`（Agent 07） | `qwen3.8-flash` | **PASS** | 8.63s |
| 8 | `profit_attribution`（Agent 08） | `qwen4-max` | **PASS** | 15.65s |
| 9 | `return_insights`（Agent 09） | `qwen3.8-flash` | **PASS** | 9.93s |
| 10 | `global_copilot`（Agent 10） | `qwen4-max` | **PASS** | 30.64s |
| 11 | `morning_brief`（Agent 11） | `qwen4-max` | **PASS** | 15.97s |
| 12 | `smart_replenishment`（Agent 12） | `qwen4-max` | **PASS** | 13.25s |
