# GitHub Copilot Repository Instructions

在编辑文件或执行 Git 操作前，先阅读仓库根目录的 `AGENTS.md` 和 `AI_GIT_RULES.md`。如有 `.local-member.md`，核对本地分支。

- 刘培阳单人开发全部业务模块和 AI 场景。按任务范围维护前后端、公共契约与依赖，验证受影响的调用方，保留无关改动。
- 开发分支为 `work/liupeiyang`，通过 Gitea Pull Request 合入 `main`。禁止在主干直接提交或推送、强推、破坏性重置和改动其他分支。
- 开工前核对分支与工作区。上传前检查暂存内容、测试与构建结果。排除密钥、`.env`、数据库、缓存、依赖目录、构建产物和临时文件。
- 按仓库 Git 规范同步和上传。合并冲突时记录路径，中止本次尚未完成的合并，保留原始改动。
