# 跨境电商 AI ERP

刘培阳单人开发。V2.14 演示版含 10 个业务模块、系统管理、8 个岗位与 12 个 AI 场景。查看[本地验收记录与 12 分钟演示步骤](./docs/V2.14-验收与演示.md)和[原交付计划](./docs/单人五天交付计划.md)。

---

## 项目简介

基于 **FastAPI + SQLAlchemy + LangChain + LangGraph + Hybrid RAG + React + Vite + Tailwind + shadcn/ui** 构建的跨境电商 AI ERP（五天模拟数据 MVP），默认对接 **通义千问 Qwen（阿里云百炼 OpenAI 兼容接口）**，内置无 Key 确定性降级模式。

- 项目 10 份资料包（单人开发版）：[docs/跨境电商AI_ERP_10个资料包单HTML整合版_V1.3.html](./docs/跨境电商AI_ERP_10个资料包单HTML整合版_V1.3.html)
- 开发指南与跨模块契约（必读）：[AGENTS.md](./AGENTS.md)
- **Git 安全规范（必读）**：[AI_GIT_RULES.md](./AI_GIT_RULES.md)
- Hybrid RAG 知识库原文：[docs/业务名词.md](./docs/业务名词.md)、[docs/业务流程.md](./docs/业务流程.md)

---

## 3 分钟本地启动

### 1. 核对开发分支

```powershell
git branch --show-current
git status --short
```

开发分支为 `work/liupeiyang`。如果不在该分支，先保护未提交改动，再切换工作分支。通过 Gitea Pull Request 合入 `main`。

### 2. 配置环境变量（可选，不填 Key 也可离线跑降级模式）

```powershell
Copy-Item .env.example .env
# 在 .env 中填入 DASHSCOPE_API_KEY 即可启用真实 Qwen（qwen-plus / qwen-turbo）
```

### 3. 启动后端（FastAPI + LangGraph + Hybrid RAG）

```powershell
cd backend
uv sync --extra dev
uv run uvicorn app.main:app --reload --port 8000
```

- Swagger 接口文档：`http://localhost:8000/docs`
- 空库首次启动会自动初始化。`uv run python -m app.seed` 会重建数据表，只在需要清空演示数据时使用。
- 自动化测试会重建所连数据库，请使用[独立测试库](./docs/V2.14-验收与演示.md#独立测试库)。

### 4. 启动前端（React 19 + Vite + Tailwind）

```powershell
cd frontend
pnpm.cmd install
pnpm.cmd run dev
```

- 浏览器访问：`http://localhost:5173`

---

## 本地 Git 工具

首次克隆后可启用仓库钩子（单人开发覆盖全部业务域）：

```powershell
python scripts/git_helper.py setup --branch work/liupeiyang
```

同步、验证、提交及冲突处理见 [Git 安全规范](./AI_GIT_RULES.md)。上传助手会暂存工作区全部改动，有无关文件时请按路径逐项暂存。
