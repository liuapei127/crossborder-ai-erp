# group_liupeiyang_cross_border

cross_border (跨境电商) for Group_LiuPeiyang

现任组长: 刘培阳 (liupeiyang_0914)

---

## 项目简介（V1.3 脚手架）

基于 **FastAPI + SQLAlchemy + LangChain + LangGraph + Hybrid RAG + React + Vite + Tailwind + shadcn/ui** 构建的跨境电商 AI ERP（4 天模拟数据 MVP），默认对接 **通义千问 Qwen（阿里云百炼 OpenAI 兼容接口）**，内置无 Key 确定性降级模式。

- 项目 10 份完整资料包：[docs/跨境电商AI_ERP_10个资料包单HTML整合版_V1.3.html](./docs/跨境电商AI_ERP_10个资料包单HTML整合版_V1.3.html)
- 全组与 AI 编程助手协作宪法（必读）：[AGENTS.md](./AGENTS.md)
- **给 AI 读取的 Git 零冲突与仓库整洁规范（必读）**：[AI_GIT_RULES.md](./AI_GIT_RULES.md)
- Hybrid RAG 知识库原文：[docs/业务名词.md](./docs/业务名词.md)、[docs/业务流程.md](./docs/业务流程.md)

---

## 3 分钟本地启动

### 1. 切换到自己的 Gitea 分支（严禁直接在 `main` 写代码）

```powershell
# 示例：按你的姓名拼音切到对应分支
git checkout work/liupeiyang   # 组长
# git checkout work/luye
# git checkout work/muhataer
# git checkout work/xiadengdong
# git checkout work/yangxiaodong
```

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

## 新手防冲突一键 Git 脚本（推荐全组使用）

为了避免不熟悉 Git 误改他人文件或覆盖主分支，仓库内置了**全平台 AI 自动加载规则**（`AGENTS.md` / `CLAUDE.md` / `.cursor/rules/` / `.github/copilot-instructions.md` / `.windsurfrules`）与 **Git 底层硬拦截钩子**：

```powershell
# 0. 克隆仓库后只需运行一次：启用 Git 防误推钩子 + 记住本机角色和分支（以后每次开新 AI 对话自动生效！）
python scripts/git_helper.py setup --role A --branch work/luye

# 1. 每天开工前：安全同步 main 最新代码到你的分支（遇冲突会自动回滚保护本地代码）
python scripts/git_helper.py sync

# 2. 开发完上传代码：自动检查是否越界改了他人目录/公共文件，绝不 force push，并生成提 PR 链接
python scripts/git_helper.py push --role A -m "feat(catalog): 完善商品与 Listing 管理"
# role 可选：leader | A | B | C | D（跨 Windows/macOS/Linux 通用，不受 PowerShell 脚本策略限制）
```
