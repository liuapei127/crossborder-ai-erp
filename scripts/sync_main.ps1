<#
.SYNOPSIS
    新手安全同步脚本：将 origin/main 最新底座同步到当前 work/* 分支。
    若遇到冲突，自动执行 git merge --abort 保护本地代码，不把仓库搞乱。
#>
$ErrorActionPreference = "Stop"

$branch = (git rev-parse --abbrev-ref HEAD).Trim()
if ($branch -eq "main" -or $branch -eq "master") {
    Write-Host "[拦截] 当前处于 $branch 分支！请先切回你自己的 work/<名字> 分支后再同步。" -ForegroundColor Red
    exit 1
}

$dirty = git status --porcelain
if ($dirty) {
    Write-Host "[拦截] 你有未提交的本地修改，请先提交（或运行 safe_push.ps1）后再同步 main：" -ForegroundColor Yellow
    git status -s
    exit 1
}

Write-Host "[1/2] 拉取远端最新信息 (git fetch origin)..." -ForegroundColor Cyan
git fetch origin

Write-Host "[2/2] 将 origin/main 合并到当前分支 $branch..." -ForegroundColor Cyan
$mergeOutput = git merge origin/main --no-edit 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Host "[检测到冲突] 为保护你的代码，已自动取消本次合并 (git merge --abort)。" -ForegroundColor Red
    Write-Host "冲突详情如下，请按 AI_GIT_RULES.md 逐项核对并解决：" -ForegroundColor Yellow
    Write-Host $mergeOutput
    git merge --abort 2>$null
    exit 1
}

Write-Host "[完成] 当前分支 $branch 已安全同步到最新 origin/main！" -ForegroundColor Green
