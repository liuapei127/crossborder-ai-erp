# Git 安全规范

本项目由刘培阳单人开发。适用于 `0914/group_liupeiyang_cross_border` 及其 AI 编程助手。开始前读取 [开发指南](./AGENTS.md)，如有 `.local-member.md`，一并核对本地分支。

## 一、工作范围和安全边界

- 使用 `work/liupeiyang` 开发，通过 Gitea Pull Request 合入受保护的 `main`。禁止直接在 `main` 提交或向其推送，不操作其他远端分支。
- 可按任务修改全部业务模块、共享模型、接口、AI 工具、组件、依赖和锁文件。涉及公共契约时，列出调用方，验证兼容性并同步测试和文档。避免改写无关文件。
- 禁止强推，包括 `--force-with-lease`。禁止重写已推送的历史、`git reset --hard` 或 `git clean -fd`。保留已有改动，未经确认不丢弃文件。
- 不提交密钥、`.env`、`*.db`、`*.sqlite3`、`.venv/`、`node_modules/`、`dist/`、`__pycache__/`、`*.tsbuildinfo`、临时脚本、日志和无关截图。

## 二、开始任务与自检

1. 先运行 `git branch --show-current`、`git status --short` 和 `git diff --stat`，核对分支及已存在的改动。工作区干净时可用 `python scripts/git_helper.py sync` 同步主干。若有未提交工作，先识别归属，避免直接合并或覆盖。
2. 按业务功能列出影响范围、接口依赖与验证用例。开发时保持页面、接口、数据库和 AI 证据一致。
3. 后端变更在 `backend/` 下运行 `uv run pytest -v`，前端变更在 `frontend/` 下运行 `pnpm.cmd run build`。公共契约变更两端都要验证。文档变更核对链接、命令和术语。推送前检查 `git diff --check`、`git diff --cached --check` 和工作区状态。

## 三、提交与上传

按功能组织提交。仅在明确要求上传时推送。首次克隆可运行 `python scripts/git_helper.py setup --branch work/liupeiyang`。

**包含其他未完成改动时**，用 `git add -- <本次文件路径>` 或 `git add -p` 精确暂存，使用 `git diff --cached` 核对，确认没有夹带其他变更再提交。保留其他工作，工作区干净后再同步、推送。

**全部改动均已核对且属于本次提交时**，可用以下命令。脚本内部执行 `git add -A`，会暂存全部改动，再同步主干并推送当前分支。

```powershell
python scripts/git_helper.py push -m "docs(readme): 更新本地启动说明"
```

手动推送前先确认工作区干净，运行 `git fetch origin` 和 `git merge origin/main --no-edit`。合并后重新验证受影响功能，确认当前分支为 `work/liupeiyang` 后使用 `git push origin work/liupeiyang`。提交后可打开 [Gitea 对比页面](http://47.106.207.27:3000/0914/group_liupeiyang_cross_border/compare/main...work/liupeiyang) 核对差异并发起 PR。

## 四、提交说明与异常处理

- 提交信息采用 `<type>(<scope>): <说明>`，例如 `fix(sales): 修复重复订单号导入校验`。PR 说明改动目的、文件范围、公共契约或依赖变更、测试结果与复现步骤。
- 合并出现冲突时，先记录冲突文件。如果本次合并仍在进行，执行 `git merge --abort` 恢复合并前状态，再逐项分析。禁止盲目覆盖或提交冲突标记。
- 遇非快进拒绝时，拉取远端引用并比较本地与远端差异，核实后合并并重新测试，不得强推。
- 发现误改时先展示差异，区分原有工作和本次修改，只处理经确认的范围。

## 五、AI 助手任务模板

```text
先阅读 AGENTS.md 和 AI_GIT_RULES.md，核对 work/liupeiyang 和未提交改动。
刘培阳独立开发全部模块。按本次业务目标列出影响范围和验证方案。
保持业务权限、人工审批与审计要求。完成后报告变更、实测结果与未完成事项。
```
