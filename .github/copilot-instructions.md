# GitHub Copilot Repository Instructions

在修改任何代码或生成 Git 命令前，必须遵守仓库根目录的 `AI_GIT_RULES.md` 与 `AGENTS.md`（若存在 `.local-member.md` 则优先读取当前成员角色与分支）：

- 只在个人专属分支 `work/<姓名>` 上提交和推送，严禁直推 `main`、严禁 `git push --force`、严禁 `git reset --hard`。
- 成员 A/B/C/D 只能修改各自白名单目录，严禁修改公共 Schema、全局入口文件、他人目录或 `package.json`/`pyproject.toml`/锁文件。
- 严禁提交 `.env`、`*.db`、`node_modules/`、`.venv/`、`dist/` 或临时文件。
- 推送代码统一通过 `.\scripts\safe_push.ps1 -Role <leader|A|B|C|D> -Message "<说明>"`；遇到合并冲突必须立刻 `git merge --abort` 并通知组长。
