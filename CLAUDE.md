# CLAUDE.md — 自动加载项目规则入口

在编辑文件或执行 Git 操作前，先阅读仓库根目录的 `AGENTS.md` 和 `AI_GIT_RULES.md`。如有 `.local-member.md`，核对本地分支。

- 刘培阳单人开发全部业务模块和 AI 场景。按任务范围维护前后端、公共契约与依赖，验证受影响的调用方，保留无关改动。
- 开发分支为 `work/liupeiyang`，通过 Gitea Pull Request 合入 `main`。禁止在主干直接提交或推送、强推、破坏性重置和改动其他分支。
- 开工前核对分支与工作区。上传前检查暂存内容、测试与构建结果。排除密钥、`.env`、数据库、缓存、依赖目录、构建产物和临时文件。
- 按仓库 Git 规范同步和上传。合并冲突时记录路径，中止本次尚未完成的合并，保留原始改动。
- 本地开发固定端口：**后端 `127.0.0.1:8001`**、**前端 `127.0.0.1:5174`**（禁止占用或误杀 `8000`/`5173` 端口的其他项目）。启动后端务必使用 `backend\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8001`（切勿直接调用 `AppData\Roaming\uv\python\...\python.exe`，也切勿执行不带 `--extra milvus` 的 `uv run`/`uv sync`）。如需安全查看/停止/重启本机服务，使用 `backend\.venv\Scripts\python.exe -X utf8 scripts\start_erp.py --status|--stop|--restart|--restart-backend --no-open`（在交互终端或 Orca 持久终端中运行，避免随代理短会话退出）。
