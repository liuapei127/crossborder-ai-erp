# Agent 10 V4 阶段 3 交接（窗口 A：脱敏 Langfuse 可观测链路）

2026-12-22 · 基线 `work/liupeiyang` / `e1c581f`

> **未实测声明**：本阶段仅完成代码编写、零网络确定性单元测试补齐与 Python `ast.parse` 静态语法检查（`AST_OK: 5`）。**未运行 pytest、构建、接口、数据库、服务、网络请求或真实百炼模型调用，未执行任何 Git 写操作。**

---

## 1. 交付文件清单与精确位置

| 文件 | 类型 | 精确行号与改动摘要 |
| --- | --- | --- |
| [backend/app/core/config.py](../backend/app/core/config.py) | 修改 | L130 新增 `langfuse_enabled: bool = False`（默认关闭，确保本地/离线/CI 零外呼）；L132 将 `langfuse_secret_key` 改为 `Field(default="", repr=False)`（防 `repr(settings)` 泄露）；保留 `langfuse_public_key` 与 `langfuse_host`。 |
| [backend/app/ai/runtime/observability.py](../backend/app/ai/runtime/observability.py) | 新增 | 叶模块（仅依赖标准库与 `app.core.config.settings`，严格无环）。实现 `sanitize_text`（L32）、`build_trace_payload`（L69）、`emit_trace`（L180）与 `append_local_trace`（L238）。 |
| [backend/app/ai/runtime/\_\_init\_\_.py](../backend/app/ai/runtime/__init__.py) | 修改 | L25-L30, L59 导出 `append_local_trace`、`build_trace_payload`、`emit_trace`、`sanitize_text`。 |
| [backend/app/ai/gateway.py](../backend/app/ai/gateway.py) | 修改 | L47 导入 `emit_trace`；L508（`_execute_scenario` 中紧接 `_record_trace(...)` 之后）增加 `try/except Exception: pass` 静默调用（覆盖流式与非流式全部场景，开启开关或网络异常绝不影响主响应）。 |
| [backend/tests/test_agent10_observability.py](../backend/tests/test_agent10_observability.py) | 新增 | 5 组零网络/零模型/零 DB 确定性单元测试（L56, L62, L91, L128, L189）。 |
| [docs/Agent10-V4-可观测与评测交接.md](./Agent10-V4-可观测与评测交接.md) | 新增 | 本交接文档。 |

---

## 2. 脱敏白名单与安全保证

### 2.1 允许上报的结构化元数据白名单（`build_trace_payload`）

符合 Langfuse Ingestion API（`POST {langfuse_host}/api/public/ingestion`）的 `{"batch": [...]}`：

- **`trace-create`**：`id`（沿用业务 `trace_id`）、`name`（`erp:{scenario}`）、`timestamp`（UTC ISO）、`tags`（`[app_env, scenario, route, answer_status, answer_mode]` 去空）、`metadata`（仅含 `user_role`、`latency_ms`、`model_used`、`route`、`answer_status`、`answer_mode`、`evidence_count`、`missing_count`、`has_draft`、`v4_ir_enabled`）。
- **`span-create`**：逐条映射 `response.graph_trace`，仅含 `traceId`、`name`（`step.node`）、`statusMessage`（`step.status`）、`metadata.summary`（经 `sanitize_text(..., max_len=180)` 脱敏截断）。
- **`generation-create`**：逐条映射 `(response.model_audit or {}).get("steps", [])`，仅含 `traceId`、`name`（`stage` 脱敏截断至 60）、`model`、`usage`（`input_tokens`/`output_tokens`）、`metadata`（`ms`/`state`），**绝不含 input/output 原始文本**。

### 2.2 严格禁止上报内容

- 用户原始提问文本、原始提示词、模型原始输入/输出；
- 用户账号名、邮箱、权限清单；
- SQL 查询结果行、原始业务金额明细；
- 任何 API Key、Bearer 令牌、`langfuse_secret_key` 或外部 URL。

### 2.3 `sanitize_text` 脱敏规则

1. **受控内部引用保护**：先用占位符保护 `SKU-[A-Z0-9]+(?:-[A-Z0-9]+)*@[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*(?![\w.-])`（避免 `SKU-A100@FBA-US-ONT8` 误伤，同时不放过 `SKU-A100@evil.com`）。
2. **敏感信息替换为 `[redacted]`**：URL（`https?://\S+`）、API Key（`(?i)(?:sk|pk|lf)-[a-z0-9_-]{12,}`）、Bearer 令牌（`(?i)bearer\s+[a-z0-9._-]{8,}`）、邮箱（`[\w.+-]+@[\w-]+(?:\.[\w-]+)+`）、独立 11 位以上连续数字（`(?<!\.)(?<!\d)\d{11,}`，保留长小数如 `5.285714285714286`）。
3. **换行折叠与截断**：`re.sub(r"\s+", " ", ...).strip()` 并截断至 `max_len`。

---

## 3. 环境变量配置与接入行为

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `LANGFUSE_ENABLED` | `false` | 总开关，关闭时 `emit_trace` 立即返回 `False`（零构建、零网络开销） |
| `LANGFUSE_PUBLIC_KEY` | `""` | Langfuse Public Key（Basic Auth 用户名） |
| `LANGFUSE_SECRET_KEY` | `""` | Langfuse Secret Key（Basic Auth 密码，`repr=False` 隐藏） |
| `LANGFUSE_HOST` | `https://cloud.langfuse.com` | Langfuse 服务地址 |

- 默认异步上报：启动 `daemon=True` 后台线程，使用标准库 `urllib.request`（`timeout=2.0`），不引入第三方 SDK 依赖，任何超时或网络异常均静默吞掉、绝不阻塞主请求或污染业务响应。
- 离线归档辅助：`append_local_trace(path, payload)` 支持将脱敏 trace 写入本地 JSONL 供评测分析复用。

---

## 4. 静态检查结果

- `python ast.parse`：全部 5 个新增/修改 `.py` 文件通过（`AST_OK: 5`，`test_agent10_observability.py` 移除未使用 `pytest` 导入后复查通过）。
- 依赖无环核对：`runtime/observability.py` 仅导入标准库与 `app.core.config.settings`。
- 未运行 pytest、构建、接口、数据库、服务、网络请求或真实模型调用，未执行任何 Git 写操作。

A_V4_STAGE3_READY
