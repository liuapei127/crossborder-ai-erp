# 跨境电商 AI ERP

刘培阳单人开发，五天内交付。范围覆盖 10 个业务模块与 12 个 AI 场景。进度和验收以 [单人五天交付计划](./docs/单人五天交付计划.md) 为准。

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
uv run python -m app.seed
uv run uvicorn app.main:app --reload --port 8000
```

- Swagger 接口文档：`http://localhost:8000/docs`
- 自动化测试：`cd backend && uv run pytest -v`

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
