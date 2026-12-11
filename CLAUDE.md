# CLAUDE.md — 自动加载项目规则入口

在修改任何代码或执行任何 Git 命令前，**必须先阅读并严格遵守**：
1. [AI_GIT_RULES.md](./AI_GIT_RULES.md)（Git 零冲突与仓库整洁强制协议）
2. [AGENTS.md](./AGENTS.md)（五人垂直分工目录白名单、三大硬契约与业务/AI 红线）
3. 若仓库根目录存在 `.local-member.md`（本地忽略文件），自动读取其中记录的当前用户角色（`leader/A/B/C/D`）与专属分支。

核心铁律速记：
- **严禁**直推 `main`、严禁 `git push --force` / `git reset --hard`、严禁操作他人 `work/*` 分支；
- **严禁** A/B/C/D 修改公共文件（`models/`、`core/`、`main.py`、`App.tsx`、`package.json`、`pyproject.toml`、`*.lock`）或他人目录；
- **严禁**提交 `.env`、`*.db`、`node_modules/`、`.venv/` 或临时文件；
- 推送前必跑检查并优先使用 `.\scripts\safe_push.ps1 -Role <角色> -Message "<说明>"`；遇合并冲突必须立刻 `git merge --abort` 并把冲突文件名交由组长处理。
