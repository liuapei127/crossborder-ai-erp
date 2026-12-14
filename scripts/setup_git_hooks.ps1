<#
.SYNOPSIS
    一次性本地初始化脚本（单人开发克隆仓库后运行一次）：
    1. 启用仓库内置的 .githooks（pre-commit + pre-push 硬拦截，防止误推 main 或误提交 .env / .db / 冲突标记）；
    2. 写入本机 .local-member.md（已加入 .gitignore，不会上传），便于新开 AI 对话核对开发分支。

.EXAMPLE
    .\scripts\setup_git_hooks.ps1 -Branch work/liupeiyang
#>
param(
    [string]$Branch = "work/liupeiyang"
)

$ErrorActionPreference = "Stop"

git config core.hooksPath .githooks
Write-Host "[1/2] 已启用本地 Git 硬拦截钩子 (.githooks/pre-commit & pre-push)。" -ForegroundColor Green

$content = @"
# 本地开发配置

本文件仅供本机使用（已被 .gitignore 忽略），不提交到 Gitea。

- 开发模式：刘培阳单人开发，覆盖全仓。
- 工作分支：``$Branch``
- 日常同步命令：``python scripts/git_helper.py sync``
- 安全上传命令：``.\scripts\safe_push.ps1 -Message "<type>(<scope>): <说明>"``
"@
Set-Content -Path ".local-member.md" -Value $content -Encoding UTF8
Write-Host "[2/2] 已生成 .local-member.md（单人开发，分支=$Branch）。以后新开任何 AI 对话都将自动识别！" -ForegroundColor Green
