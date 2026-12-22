# Agent 10 V4 阶段 6 · 学习中心闭环交接（窗口 B）

2026-12-22 · `work/liupeiyang` · 基线 `0c0cbf2` · 演示数据

## 从纠错到离线样本

1. 用户在诊断卡底栏展开「纠错反馈」，单选意图理解、数据取数、指标口径或结论解释，可补充 400 字以内的说明。提交内容包含 SKU 和结论标题组成的摘要、错误环节、回答追踪号、路由和说明。表单不发送完整对话、证据行或权限清单。
2. `feedback_store.submit_feedback` 只接收规定字段，服务端生成编号、UTC 时间和提交角色，强制写入 `pending_review`。问题、说明、追踪号、路由和复核备注复用 `sanitize_text`，额外遮盖短 Bearer 值及带特殊字符的令牌。请勿在自由文本中填写客户资料或粘贴业务行，规则脱敏无法识别所有敏感语义。
3. 只有 `admin` 或 `approver` 能复核。审批通过必须标注 2 至 48 位英文字母、数字、下划线或连字符组成的母题编号和合法任务类型。业务域按白名单去重，最多 5 项。改判拒绝会清空训练标签。每次复核记录复核人、UTC 时间及脱敏备注。
4. 窗口 A 的 `trainer.py` 在手动离线训练时调用 `load_approved_samples(base_dir)`。读取时再次检查通过状态、复核人、复核时间、母题编号、任务类型和业务域。仅导出编号、母题、问题、任务类型、业务域、`is_write_request=false` 和 `source=human_reviewed`。待审、拒绝和无效标签都不导出。后续拒绝影响下一次读取，已生成的离线产物不会自动更新。

队列位于 `settings.copilot_learning_dir / "feedback_queue.jsonl"`，默认在 `backend/data/learning/`。同进程线程锁覆盖读改写，同目录临时文件关闭后原子替换，每条反馈保留最新状态。适用于单进程本地队列，多进程同时写入不在该锁的保护范围内。学习队列不写业务表，提交和审批均不触发训练、部署或业务操作。

## 网关契约

统一前缀为 `/api/ai/learning`。使用现有登录身份，演示环境缺少显式身份时返回 401，避免默认管理员访问。下表中的复核角色为 `admin` 和 `approver`，其他已登录角色访问受限端点返回 403。

| 方法和路径 | 权限 | 参数与响应 |
| --- | --- | --- |
| POST `/feedback` | 已登录 | 必填 `question` 1–500 字、`issue_stage`。可选 `trace_id`、`predicted_route` 各限 64 字，`comment` 限 400 字。返回 `feedback` 和 `message`。 |
| GET `/feedback` | 复核角色 | `status` 可筛选 `pending_review`、`approved`、`rejected`。按创建时间倒序，`limit` 默认 50，范围 1–200。返回全队列 `counts` 和筛选后 `items`。 |
| POST `/feedback/{feedback_id}/review` | 复核角色 | `decision` 取 `approved` 或 `rejected`。通过时必填 `mother_topic_id`、`task_kind`，可选 `domains` 最多 5 项和 `note` 最多 400 字。返回 `feedback`。 |
| GET `/status` | 复核角色 | 返回 `feedback_counts`、`shadow`、`auto_training_disabled=true`。模型缺失时可返回 `model_loaded=false`，影子模块不可用时退回空对象。 |

错误环节依次为 `understanding`、`retrieval`、`metric`、`explanation`。任务类型为 `fact_query`、`method_policy`、`hypothetical_calc`、`diagnostic`、`followup`、`chat`。两个请求体均拒绝多余字段。字段结构或长度校验失败返回 422，业务校验失败返回 400，复核编号不存在返回 404。

## 前端和影子观察

前端通过 `submitCopilotFeedback` 提交，`fetchLearningStatus` 供复核角色读取状态。提交过程中锁定输入与按钮，失败时保留输入并允许重试。只有收到带编号的待复核回执后，当前卡片才将表单替换为绿色提示「已提交脱敏线索（待人工复核，不直接改动模型或数据）」。防重复限当前卡片实例，刷新或网络回执丢失后的重试没有服务端幂等保证。

`v4_router.try_handle` 在意图解析成功且非空后检查模式。默认 `off` 跳过影子导入和调用，其他模式延迟导入 `observe_shadow`，忽略返回值并隔离异常，原 `apply_v4_ir` 和拒绝分支保持不变。按约定读取 `params["_trace_id"]`，缺少时传空串。当前网关在处理器返回后赋值 `response.trace_id`，未发现向参数预填该键的路径，影子日志与反馈可能无法按追踪号关联。

## 静态核查与待验收项

- `ast.parse` 检查反馈存储、V4 路由、网关和测试文件，结果为 `AST_OK: 4`。
- Babel 解析 `api.ts` 与 `DiagnosticCard.tsx`，PostCSS 解析 `diagnostic-card.css`。静态核对卡片 11 个 API 导入和 18 个 `dc-` 样式类，均匹配。
- `test_agent10_v4_learning_loop.py` 编写 12 个测试函数，使用临时学习目录，覆盖脱敏、字段边界、并发、权限、审批与撤销、导出二次校验、网关和模型缺失降级。有效 IntentIR 依赖真实模型，三项挂钩测试通过 AST 检查开关、入参与异常后控制流，不替换模型或回放解析结果。
- 本窗口未执行测试、构建、类型检查、数据库、服务、接口或模型调用。协调者获授权后仍需验证 L1、L2/L3、前端严格类型及交互、真实解析后影子调用与异常隔离。

B_V4_STAGE6_READY
