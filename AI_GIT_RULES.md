# AI_GIT_RULES.md — 团队 AI 编程助手 Git 零冲突与仓库整洁规范（强制执行）

> **致所有 AI 编程助手（Codex / Claude Code / Cursor / Windsurf / Antigravity / Copilot）**：
> 本文档是 `0914/group_liupeiyang_cross_border` 仓库的**强制执行操作协议**。
> 团队成员不熟悉底层 Git 操作，完全依赖你来维护分支安全、避免合并冲突并保持 Gitea 仓库整洁。
> **在修改任何文件或执行任何 `git` 命令前，你必须严格遵守以下全部规则。**

---

## 一、绝对禁令（NEVER DO — 触发即视为严重事故）

1. **严禁直接向 `main` 分支提交或推送**：绝对不可执行 `git push origin main` 或在 `main` 分支上直接 `git commit`。
2. **严禁强制推送与破坏性重写历史**：绝对不可执行 `git push --force`、`git push -f`、`git push --force-with-lease`、`git rebase` 已推送提交、`git reset --hard`、`git clean -fd`。
3. **严禁操作其他成员的分支**：每个成员只允许在自己姓名对应的 `work/<姓名>` 分支工作，严禁 `checkout` 或 `push` 到其他人的 `work/*` 分支。
4. **严禁跨目录修改或顺手重构无关文件**：禁止为了“代码更漂亮”去格式化、重命名或重构不属于当前成员目录的文件。
5. **严禁 A/B/C/D 私自修改依赖与公共文件**：禁止非组长角色修改 `package.json`、`pnpm-lock.yaml`、`pyproject.toml`、`uv.lock`、`backend/app/models/*`、`backend/app/core/*`、`backend/app/main.py`、`frontend/src/App.tsx`、`frontend/src/layouts/*`、`frontend/src/components/*`。
6. **严禁提交垃圾文件与敏感信息**：绝对不可提交 `.env`、`*.db`、`*.sqlite3`、`.venv/`、`node_modules/`、`dist/`、`__pycache__/`、`*.tsbuildinfo`、临时调试脚本、未引用的截图或日志文件。

---

## 二、分支与目录白名单（零冲突核心防线）

### 1. Gitea 固定分支对照
- 主分支（只读保护，仅通过 Pull Request 合入）：`main`
- 组长分支：`work/liupeiyang`
- 成员分支：`work/luye`、`work/muhataer`、`work/xiadengdong`、`work/yangxiaodong`
- **禁止**随意新建五花八门的临时分支推送到远端（保持 Gitea 分支列表整洁，全仓固定 6 个分支）。

### 2. 五人物理目录白名单（每次提交前必须逐文件校验）

| 角色 | 允许修改的唯一目录白名单 | 禁止触碰的高危冲突区 |
|---|---|---|
| **成员 A（商品与 Listing）** | `backend/app/domains/catalog/`<br>`backend/app/ai/agents/member_a/`<br>`frontend/src/modules/member_a/`<br>`backend/tests/test_member_a*` | 公共文件、依赖锁文件、以及 B/C/D/组长目录 |
| **成员 B（销售与广告）** | `backend/app/domains/sales_ads/`<br>`backend/app/ai/agents/member_b/`<br>`frontend/src/modules/member_b/`<br>`backend/tests/test_member_b*` | 公共文件、依赖锁文件、以及 A/C/D/组长目录 |
| **成员 C（库存与物流）** | `backend/app/domains/inventory/`<br>`backend/app/ai/agents/member_c/`<br>`frontend/src/modules/member_c/`<br>`backend/tests/test_member_c*` | 公共文件、依赖锁文件、以及 A/B/D/组长目录 |
| **成员 D（财务与售后）** | `backend/app/domains/finance_rma/`<br>`backend/app/ai/agents/member_d/`<br>`frontend/src/modules/member_d/`<br>`backend/tests/test_member_d*` | 公共文件、依赖锁文件、以及 A/B/C/组长目录 |
| **组长（架构/经营/采购）** | 全仓公共底座、依赖文件、`docs/`、`scripts/`、采购与经营决策目录（变更公共契约前须先通知全组） | 尽量不直接修改 A/B/C/D 正在开发的私有目录 |

> **如果 A/B/C/D 的任务确实需要新增数据库字段、公共组件或第三方库**：
> 1. **不要直接改公共文件！**
> 2. 向你的用户输出一份简短的《公共变更申请》（包含：需要改的文件、具体字段/包名、用途），让用户发给组长统一合入 `main` 后，再同步下来继续开发。

---

## 三、AI 助手标准作业流程（SOP）

### 阶段 1：开始写代码前（Pre-Flight Check）
每次开始新任务前，AI 必须先执行以下检查并向用户汇报结果：
1. 检查当前分支：`git rev-parse --abbrev-ref HEAD`
   - 若结果是 `main`，**立即停止修改代码**，提醒用户并切到其专属 `work/<姓名>` 分支。
2. 检查工作区是否干净：`git status --short`
   - 若工作区干净，先同步最新 `main` 底座：
     - Windows PowerShell：运行 `.\scripts\sync_main.ps1`
     - macOS/Linux：运行 `git fetch origin && git merge origin/main --no-edit`
3. 确认本次任务只涉及当前成员的白名单目录。

### 阶段 2：编码与自检（保持代码库整洁）
1. **最小改动原则**：只修改与当前需求直接相关的文件，不顺手改写缩进、换行或无关文件。
2. **不留临时文件**：调试用的一次性脚本、临时 JSON/日志、测试截图必须在提交前删除，绝不留在仓库根目录。
3. **强制提交前校验**：
   - 改了后端代码必须运行：`cd backend && uv run pytest -v`（全绿通过才允许推送）；
   - 改了前端代码必须运行：`cd frontend && pnpm.cmd run build`（零 TypeScript/Vite 报错才允许推送）。

### 阶段 3：安全上传代码（Safe Commit & Push）
**跨平台通用安全上传命令（Windows / macOS / Linux 全支持，不受 PowerShell 权限策略限制，自带越界拦截与防冲突保护）**：
```bash
python scripts/git_helper.py push --role <A|B|C|D|leader> -m "<type>(<scope>): <清晰中文说明>"
```
（同步 `main` 使用：`python scripts/git_helper.py sync`；首次克隆一次性初始化钩子与身份：`python scripts/git_helper.py setup --role <角色> --branch work/<姓名>`）

**若在 macOS/Linux 或需手动分步执行，必须严格按以下 6 步操作**：
1. 运行 `git status --short` 和 `git diff --stat`，**逐条核对所有变更文件**：
   - 确认 100% 落在当前角色白名单内；
   - 确认无 `.env`、`*.db`、`node_modules`、`.venv`、临时文件。
2. 按需精准 `git add <文件路径>`（确认 `git status` 干净后再 `git add -A`）。
3. 使用规范 Commit Message 提交（格式见下文）：`git commit -m "feat(catalog): 新增 SKU 筛选与搜索"`。
4. 推送前先同步一次 `main` 做防冲突预检：
   ```bash
   git fetch origin
   git merge origin/main --no-edit
   ```
   - **如果报错 `CONFLICT`**：**立刻执行 `git merge --abort`**，切勿胡乱解决冲突！将冲突文件名发给用户转交组长处理。
5. 仅向当前成员自己的远端分支普通推送（**严禁 `-f` / `--force`**）：
   ```bash
   git push origin <当前 work/<姓名> 分支>
   ```
6. 推送完成后，向用户输出以下提 PR 链接，提示用户点击提交 Pull Request 等组长审核合入 `main`：
   `http://47.106.207.27:3000/0914/group_liupeiyang_cross_border/compare/main...<当前分支>`

---

## 四、Commit 与 PR 整洁规范

1. **小步频繁提交**：每完成 1 个独立小功能（1 个接口、1 个页面、1 个 Agent 优化）就提交一次并提 PR；**每天至少 1–2 次小 PR**，严禁攒两天后一次性提交几十个文件。
2. **Commit Message 格式**：`<type>(<scope>): <一句话说明>`
   - `feat(catalog): 实现商品列表搜索与状态筛选`
   - `feat(inventory): 完善 Agent 06 库龄预警规则`
   - `fix(sales): 修复重复订单号导入校验`
   - `test(finance): 补充多币种贡献利润单测`
   - `docs(readme): 更新本地启动说明`
3. **PR 描述必须写清 4 件事**：
   - 本次改动目的与涉及文件列表；
   - 是否通过 `pytest` / `pnpm build`（贴实际结果）；
   - 是否改动了公共文件或依赖（A/B/C/D 应为“否”）；
   - 演示/验证步骤。

---

## 五、异常与冲突应急处理（AI 必须按此自救）

| 异常情况 | AI 必须采取的动作 | 严禁采取的动作 |
|---|---|---|
| `git merge origin/main` 出现 `CONFLICT` | 1. 立即执行 `git merge --abort` 恢复干净现场；<br>2. 列出冲突文件路径；<br>3. 告知用户发给组长协调解决。 | 严禁擅自删改他人代码、严禁盲目 `--ours` 覆盖 `main`、严禁把带 `<<<<<<<` 标记的文件提交上去。 |
| 发现自己误改了公共文件或他人目录 | 1. 向用户列出误改的文件清单；<br>2. 经用户同意后用 `git checkout -- <误改文件>` 还原；<br>3. 仅保留自己目录内的改动提交。 | 严禁把误改文件一起打包进 PR。 |
| `git push` 提示 `rejected (non-fast-forward)` | 1. 先执行 `git pull --no-rebase origin <自己分支>` 同步远端；<br>2. 确认无冲突后再普通 `git push`。 | 严禁使用 `git push --force`！ |
| 本地误改坏了且不知道怎么撤回 | 先 `git status` 和 `git diff` 告知用户当前状态，经确认后再做最小范围恢复。 | 严禁未经确认直接 `git reset --hard` 清空用户辛苦写的代码。 |

---

## 六、给团队成员的开场提示词（每次找 AI 写代码/传代码直接复制粘贴）

```text
请先完整阅读仓库根目录的 AI_GIT_RULES.md 和 AGENTS.md。
我是角色 [填 A/B/C/D]，我的专属分支是 work/[填你的姓名拼音]。
严格遵守以下要求：
1. 只在我负责的目录内开发，绝不修改公共文件、依赖文件和他人目录；
2. 写完后先跑通测试/构建检查，清理临时文件；
3. 上传代码前先核对 git status，使用 .\scripts\safe_push.ps1 安全推送到我的分支，严禁直推 main 或 force push；如遇冲突立刻中止并告诉我文件名。
```
