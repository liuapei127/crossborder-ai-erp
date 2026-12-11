<#
.SYNOPSIS
    一次性本地初始化脚本（每位组员克隆仓库后只需运行一次）：
    1. 启用仓库内置的 .githooks（pre-commit + pre-push 硬拦截，防止误推 main 或误提交 .env / .db / 冲突标记）；
    2. 写入本机专属 .local-member.md（已加入 .gitignore，不会上传），让任意 AI 工具每次开新对话都能自动知道你的角色与分支！

.EXAMPLE
    .\scripts\setup_git_hooks.ps1 -Role A -Branch work/luye
#>
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("leader", "A", "B", "C", "D")]
    [string]$Role,

    [Parameter(Mandatory = $true)]
    [string]$Branch
)

$ErrorActionPreference = "Stop"

git config core.hooksPath .githooks
Write-Host "[1/2] 已启用本地 Git 硬拦截钩子 (.githooks/pre-commit & pre-push)。" -ForegroundColor Green

$content = @"
# 本地成员身份配置（仅本机有效，已被 .gitignore 忽略，绝不提交到 Gitea）
- 当前成员角色：$Role
- 当前专属分支：$Branch
- 上传代码命令：.\scripts\safe_push.ps1 -Role $Role -Message "<type>(<scope>): <说明>"
"@
Set-Content -Path ".local-member.md" -Value $content -Encoding UTF8
Write-Host "[2/2] 已生成 .local-member.md（角色=$Role，分支=$Branch）。以后新开任何 AI 对话都将自动识别你的身份！" -ForegroundColor Green
