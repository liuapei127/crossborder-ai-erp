# 跨境电商 AI ERP

刘培阳单人开发。V2.14 演示版含 10 个业务模块、系统管理、8 个岗位与 12 个 AI 场景。查看[本地验收记录与 12 分钟演示步骤](./docs/V2.14-验收与演示.md)和[原交付计划](./docs/单人五天交付计划.md)。

---

## 项目简介

基于 **FastAPI + SQLAlchemy + LangChain + LangGraph + Hybrid RAG + React + Vite + Tailwind + shadcn/ui** 构建的跨境电商 AI ERP（五天模拟数据 MVP），默认对接 **通义千问 Qwen（阿里云百炼 OpenAI 兼容接口）**，内置无 Key 确定性降级模式。

- 项目 10 份资料包（单人开发版）：[docs/跨境电商AI_ERP_10个资料包单HTML整合版_V1.3.html](./docs/跨境电商AI_ERP_10个资料包单HTML整合版_V1.3.html)
- 开发指南与跨模块契约（必读）：[AGENTS.md](./AGENTS.md)
- **Git 安全规范（必读）**：[AI_GIT_RULES.md](./AI_GIT_RULES.md)
- Hybrid RAG 知识库原文：[docs/业务名词.md](./docs/业务名词.md)、[docs/业务流程.md](./docs/业务流程.md)
- [Agent 12 风险巡检、补货决策、供应商比价与到仓调拨验收](./docs/Agent12-开发交接与验收.md)

---

## 工作台选择商品

在 AI 工作台的 08「利润分析与归因」和 12「智能补货与采购决策」卡片上，点击当前商品，输入内部 SKU 或商品名称，选择匹配项后点击「运行助手」。两张卡片可各选一款，修改顶部「分析目标 SKU」可统一切换。08 支持选择「全部授权商品」，展开「分析条件与提问」可限定店铺、币种和时间。12 必须指定单款商品，仅运行补货诊断。

## Agent 流式输出

全局 Copilot、AI 工作台和各业务页的交互式分析会先显示处理进度，随后逐步显示正文。Copilot 的自由文本综合回答可直接接收千问文本片段。查数、工具选择、引用和结构化建议先经过原有校验，再分段显示可见摘要。完整表格、依据、审批入口与历史记录使用最终结果。拟单和审批沿用原有提交方式。

在 `POST /api/ai/chat`、`POST /api/ai/scenarios/{scenario_key}` 或 `POST /api/ai/replenishment/v2` 发送 `Accept: application/x-ndjson` 可开启流式响应，默认仍返回 JSON。每行是一个 UTF-8 JSON 对象，包含 `type` 和 `data`。按顺序处理 `status`（进度）、`delta`（追加文本）和 `reset`（清空预览）。以 `result` 中完整的 `AIScenarioResponse` 为准。开流前的错误沿用 HTTP 状态码，开流后的 `error` 包含 `status` 和 `detail`。断流且没有最终结果时不自动重发。取消接收后，已开始的后端处理可能仍会完成并记录审计。

## 3 分钟本地启动

### 1. 核对开发分支

```powershell
git branch --show-current
git status --short
```

开发分支为 `work/liupeiyang`。如果不在该分支，先保护未提交改动，再切换工作分支。通过 Gitea Pull Request 合入 `main`。

### 2. 配置环境变量（可选，不填 Key 也可离线跑降级模式）

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
# 默认模型为 qwen4-max / qwen3.8-flash。演示环境仅设置 DASHSCOPE_API_KEY 不会启用真实调用。
```

### 3. 启动后端（FastAPI + LangGraph + Hybrid RAG）

本机根目录 `.env` 已设置 `DATABASE_TARGET=demo`。直接启动 FastAPI 使用 `DEMO_DATABASE_URL` 中的 `erp_demo` 账号连接 `crossborder_erp_demo`。主库、演示库和测试库分别配置连接地址和密码。新环境见[数据库准备与迁移](./docs/V2.14-验收与演示.md#mysql-演示库)。

手动启动 MySQL 演示后端时，在同一 PowerShell 窗口执行以下命令（固定端口 `8001`，避免与本机 `8000` 端口冲突；已安装 Milvus 时请勿运行不带 `--extra milvus` 的 `uv sync`/`uv run`）：

```powershell
cd backend
$env:DATABASE_TARGET = 'demo'
$env:PYTHONUTF8 = '1'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

- Swagger 接口文档：`http://127.0.0.1:8001/docs`
- MySQL 启动时只检查表是否齐全，缺表时由管理员完成结构迁移。结构完整的空演示库可显式运行 `uv run python -m app.seed` 填入期初样本。已有数据时命令会拒绝执行。
- 未设置 `DATABASE_TARGET` 时，手动启动使用 `DATABASE_URL` 原地址。仅使用本地 SQLite 沙盒时，保留示例中的 `erp_demo.db` 配置，跳过上面的演示目标设置，首次运行先执行 `app.seed`。
- 自动化测试仅使用 [MySQL 专用测试库](./docs/V2.14-验收与演示.md#mysql-专用测试库)。

#### 可选的 Milvus 2.5 知识库

默认 `RAG_BACKEND=local` 使用 BM25 与内存 TF-IDF。启用 Milvus 时，将上面的同步命令换成 `uv sync --extra dev --extra milvus`。仅同步 dev 会移除可选依赖。先确认 19530 映射到预期的独立 Milvus，模型 `BAAI/bge-large-zh-v1.5` 已完整缓存，也可以把 `BGE_MODEL_PATH` 指向本地模型目录。模型只从本机加载，知识问答仍沿用 Qwen 配置，启用时会将问题和命中的片段交给对话模型。

在根目录 `.env` 设置 `RAG_BACKEND=milvus`、`MILVUS_URI=http://127.0.0.1:19530` 和 `DATABASE_TARGET=demo`。若启用认证，在本机配置 `MILVUS_TOKEN`。从 backend 目录执行以下命令。

```powershell
uv sync --extra dev --extra milvus
uv run --extra milvus python -m app.index_knowledge
```

索引命令仅处理 docs 中的《业务名词》和《业务流程》。按 MySQL 目标选取同名的 Milvus 逻辑库，演示库为 `crossborder_erp_demo`，主库为 `crossborder_erp`，APP_ENV=test 时为 `crossborder_erp_test`。逻辑库分开，账号权限另由 Milvus 管理。pytest 默认只用本地检索，不会连接 Milvus。

每个知识版本对应一个 `erp_knowledge_<摘要>` 集合，向量为 1024 维，使用 FLAT 和 COSINE。中断后可重复执行以补齐缺失片段。文档、切片或模型路径变化后重新建索引并重启后端，旧集合保留。更换模型权重时应使用新的模型目录。后端启动不建库、不写向量。

Milvus 模式默认后台预热。AI 工作台的「知识库管理中心」显示检索状态、降级率、P95 和超时次数。预热和故障期间允许本地检索。`/api/health` 的 `rag_backend` 可为 `pending`、`milvus`、`fallback` 或 `local`。单独检查检索就绪状态用 `GET /api/health/rag?require_ready=true`。默认每 15 秒巡检，连接故障退避 30 秒再重试，详见[故障恢复与监控](docs/agent10-eval/README.md#故障恢复与监控)。词表直接命中时，检索接口返回 `retrieval_mode=glossary`，其余结果通过 RRF 融合。索引只包含公共文档，不要将受限资料放入这两个文件。

#### 知识库管理中心

进入 **AI 工作台 → 知识库管理中心**。两份随系统发布的手册只读。管理员选择「上传文档」，指定岗位并确认发布。支持 UTF-8 的 MD、TXT、文字版 PDF 和 DOCX 正文与表格，每份不超过 5 MB、5 万字、200 个切片，PDF 最多 100 页。扫描件需要先做文字识别。首次使用本机模型会较慢，完成前请保留弹窗。

- 文档默认仅管理员可见。指定岗位后管理员仍可维护。普通用户按角色查阅当前版本，无权查看其他版本或归档文档。原有工作台菜单权限不变，未开放工作台的岗位可通过全局 Copilot 询问授权内容，例如「海外仓交接流程是什么？」。
- 点击文档名可预览提取的正文和切片、调整岗位、重建向量或归档。上传新版不改变岗位，版本切换也不会恢复旧权限。归档立即退出检索，恢复后沿用当前可见范围。归档不会物理清除历史或向量。
- 启用 Milvus 时，发布必须完成向量写入与校验。系统按岗位及当前版本过滤后搜索，服务故障时可降级为本地检索。上传资料采用本地摘录，命中片段不传给 Qwen，Trace 不留摘录。不要把真实机密或凭据放入演示系统，演示身份由客户端选择，不提供生产级身份认证。
- 单机存储目录为 `backend/data/knowledge/<环境库名>/`，可用 `KNOWLEDGE_DIR` 配置上级目录。备份时保留目录清单与各版本 JSON，系统保留提取的文字，不保存上传的二进制文件。Milvus 同名逻辑库的 `erp_managed_knowledge_v1` 只存版本键、切片键及向量，首次发布时自动建集合。MySQL 的 `audit_logs` 记录变更。仅执行 `app.index_knowledge` 不会更新上传资料。
- 新增接口位于 `/api/ai/knowledge/documents`，GET 列表和详情，POST 表单上传，PATCH 变更权限、版本或归档状态。提交变更时携带列表中的 revision，版本冲突返回 409。使用 `uv run --extra dev --extra milvus pytest tests/test_knowledge_center.py tests/test_milvus_rag.py` 验收，前提为配置好专用 MySQL 测试库。

#### 全局 Copilot 历史对话

点击顶部「全局 Copilot」后，可通过「历史对话」查看当前账号在当前岗位下已完成的会话，点击任一会话可恢复多轮问答和「分析与依据」，并继续追问；「新对话」会开始新会话，但不会删除旧记录。历史记录从服务端 `ai_analyses` 读取，按用户和岗位隔离，不在浏览器本地持久化；受限上传资料的命中内容沿用既有 Trace 脱敏规则，不返回原文摘录。

### 4. 启动前端（React 19 + Vite + Tailwind）

```powershell
cd frontend
pnpm.cmd install
pnpm.cmd run dev
```

- 浏览器访问：`http://127.0.0.1:5174`（默认固定 `5174` 端口并代理 `/api` 到 `http://127.0.0.1:8001`）

---

## 本地 Git 工具

首次克隆后可启用仓库钩子（单人开发覆盖全部业务域）：

```powershell
python scripts/git_helper.py setup --branch work/liupeiyang
```

同步、验证、提交及冲突处理见 [Git 安全规范](./AI_GIT_RULES.md)。上传助手会暂存工作区全部改动，有无关文件时请按路径逐项暂存。
