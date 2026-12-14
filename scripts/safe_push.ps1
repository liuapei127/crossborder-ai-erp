<#
.SYNOPSIS
    单人开发安全上传脚本：
    1. 禁止直接在 main 分支推送，禁止 force push；
    2. 拦截敏感文件（.env / *.db / *.sqlite3）和本地构建产物；
    3. 自动同步 origin/main（遇冲突自动回滚不破坏提交），推送当前 work/* 分支并打印 Gitea PR 链接。

.EXAMPLE
    .\scripts\safe_push.ps1 -Message "feat(catalog): 新增 SKU 筛选功能"
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$Message
)

$ErrorActionPreference = "Stop"

$branch = (git rev-parse --abbrev-ref HEAD).Trim()
if ($branch -eq "main" -or $branch -eq "master" -or (-not $branch.StartsWith("work/"))) {
    Write-Host "[拦截] 只能在开发分支 work/* 上推送！当前分支为：$branch" -ForegroundColor Red
    Write-Host "请先运行：git checkout work/liupeiyang" -ForegroundColor Yellow
    exit 1
}

$statusLines = git status --porcelain
if (-not $statusLines) {
    Write-Host "[提示] 工作区没有待提交的新修改。将直接检查同步并推送分支 $branch..." -ForegroundColor Yellow
} else {
    $changedFiles = @()
    foreach ($line in $statusLines) {
        if ($line.Length -gt 3) {
            $p = $line.Substring(3).Trim().Trim('"')
            if ($p -match " -> ") { $p = ($p -split " -> ")[-1].Trim('"') }
            $changedFiles += ($p -replace "\\", "/")
        }
    }

    # Block secrets & local build/db artifacts
    $forbidden = $changedFiles | Where-Object { $_ -match "(^|/)\.env$|\.db$|\.sqlite3$|^backend/\.venv/|^frontend/node_modules/|^frontend/dist/|\.tsbuildinfo$" }
    if ($forbidden) {
        Write-Host "[拦截] 检测到敏感或本地运行文件，严禁提交到 Gitea：" -ForegroundColor Red
        $forbidden | ForEach-Object { Write-Host "  - $_" -ForegroundColor Red }
        exit 1
    }

    Write-Host "[1/3] 暂存并提交本地变更..." -ForegroundColor Cyan
    git add -A
    git commit -m $Message
}

Write-Host "[2/3] 拉取并尝试合并最新 origin/main（防冲突预检）..." -ForegroundColor Cyan
git fetch origin
$mergeOut = git merge origin/main --no-edit 2>&1
if ($LASTEXITCODE -ne 0) {
    git merge --abort 2>$null
    Write-Host "[检测到与 main 冲突] 你的本地提交已安全保留，但暂不推送，已自动取消合并。" -ForegroundColor Red
    Write-Host "请按 AI_GIT_RULES.md 逐项核对以下冲突文件：" -ForegroundColor Yellow
    Write-Host $mergeOut
    exit 1
}

Write-Host "[3/3] 安全推送到远端分支 origin/$branch（严禁 force push）..." -ForegroundColor Cyan
git push origin $branch
if ($LASTEXITCODE -ne 0) {
    Write-Host "[推送失败] 请检查网络连接或 Gitea 登录凭证。" -ForegroundColor Red
    exit 1
}

Write-Host "`n[上传成功] 已安全推送到 $branch！" -ForegroundColor Green
Write-Host "请打开以下链接向 main 发起 Pull Request：" -ForegroundColor Cyan
Write-Host "http://47.106.207.27:3000/0914/group_liupeiyang_cross_border/compare/main...$branch" -ForegroundColor White
