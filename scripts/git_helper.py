#!/usr/bin/env python3
"""
Cross-platform (Windows/macOS/Linux) beginner-proof Git helper for 0914/group_liupeiyang_cross_border.
Zero PowerShell ExecutionPolicy issues; enforces AGENTS.md & AI_GIT_RULES.md automatically.

Usage:
  python scripts/git_helper.py setup --role A --branch work/luye
  python scripts/git_helper.py sync
  python scripts/git_helper.py push --role A -m "feat(catalog): add SKU search"
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import subprocess
import sys

REPO_URL_PR_BASE = "http://47.106.207.27:3000/0914/group_liupeiyang_cross_border/compare/main..."

ALLOWED_PREFIXES: dict[str, tuple[str, ...]] = {
    "A": (
        "backend/app/domains/catalog/",
        "backend/app/ai/agents/member_a/",
        "frontend/src/modules/member_a/",
        "backend/tests/test_member_a",
    ),
    "B": (
        "backend/app/domains/sales_ads/",
        "backend/app/ai/agents/member_b/",
        "frontend/src/modules/member_b/",
        "backend/tests/test_member_b",
    ),
    "C": (
        "backend/app/domains/inventory/",
        "backend/app/ai/agents/member_c/",
        "frontend/src/modules/member_c/",
        "backend/tests/test_member_c",
    ),
    "D": (
        "backend/app/domains/finance_rma/",
        "backend/app/ai/agents/member_d/",
        "frontend/src/modules/member_d/",
        "backend/tests/test_member_d",
    ),
}

FORBIDDEN_RE = re.compile(
    r"(^|/)\.env$|\.db$|\.sqlite3$|^backend/\.venv/|^frontend/node_modules/|^frontend/dist/|\.tsbuildinfo$"
)


def run_git(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(["git", *args], text=True, capture_output=True, encoding="utf-8", errors="replace")
    if check and proc.returncode != 0:
        sys.stderr.write(proc.stderr or proc.stdout)
        sys.exit(proc.returncode)
    return proc


def current_branch() -> str:
    return run_git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()


def cmd_setup(args: argparse.Namespace) -> None:
    run_git("config", "core.hooksPath", ".githooks")
    Path(".local-member.md").write_text(
        "# 本地成员身份配置（仅本机有效，已被 .gitignore 忽略，绝不提交到 Gitea）\n"
        f"- 当前成员角色：{args.role}\n"
        f"- 当前专属分支：{args.branch}\n"
        f"- 日常同步命令：python scripts/git_helper.py sync\n"
        f"- 安全上传命令：python scripts/git_helper.py push --role {args.role} -m \"<type>(<scope>): <说明>\"\n",
        encoding="utf-8",
    )
    print("[1/2] 已启用本地 Git 硬拦截钩子 (.githooks/pre-commit & pre-push)。")
    print(f"[2/2] 已生成 .local-member.md（角色={args.role}，分支={args.branch}）。以后新开任何 AI 对话都将自动生效！")


def cmd_sync(_args: argparse.Namespace) -> None:
    branch = current_branch()
    if branch in ("main", "master"):
        print(f"[拦截] 当前处于 {branch} 分支！请先切回你自己的 work/<姓名> 分支后再同步。")
        sys.exit(1)
    if run_git("status", "--porcelain").stdout.strip():
        print("[拦截] 你有未提交的本地修改，请先提交（或运行 push）后再同步 main。")
        sys.exit(1)

    print("[1/2] 拉取远端最新信息 (git fetch origin)...")
    run_git("fetch", "origin")
    print(f"[2/2] 将 origin/main 合并到当前分支 {branch}...")
    merge = run_git("merge", "origin/main", "--no-edit", check=False)
    if merge.returncode != 0:
        run_git("merge", "--abort", check=False)
        print("[检测到冲突] 已自动回滚本次合并 (git merge --abort) 保护你的代码，请将以下信息发给组长：")
        print(merge.stdout + merge.stderr)
        sys.exit(1)
    print(f"[完成] 当前分支 {branch} 已安全同步到最新 origin/main！")


def cmd_push(args: argparse.Namespace) -> None:
    branch = current_branch()
    if branch in ("main", "master") or not branch.startswith("work/"):
        print(f"[拦截] 只能在个人分支 work/<姓名> 上推送！当前分支为：{branch}")
        sys.exit(1)

    status_out = run_git("status", "--porcelain").stdout.splitlines()
    if status_out:
        changed: list[str] = []
        for line in status_out:
            if len(line) > 3:
                path_part = line[3:].strip().strip('"')
                if " -> " in path_part:
                    path_part = path_part.split(" -> ")[-1].strip('"')
                changed.append(path_part.replace("\\", "/"))

        forbidden = [f for f in changed if FORBIDDEN_RE.search(f)]
        if forbidden:
            print("[拦截] 检测到敏感或本地构建文件，严禁提交到 Gitea：")
            for f in forbidden:
                print(f"  - {f}")
            sys.exit(1)

        if args.role != "leader" and not args.allow_shared:
            prefixes = ALLOWED_PREFIXES[args.role]
            violations = [f for f in changed if not any(f.startswith(p) for p in prefixes)]
            if violations:
                print(f"[拦截] 角色 {args.role} 修改了不属于自己目录的文件（极易引发冲突！）：")
                for f in violations:
                    print(f"  - {f}")
                print("\n允许修改的目录白名单：")
                for p in prefixes:
                    print(f"  * {p}")
                print("如确需改动公共文件，请先与组长确认后再加 --allow-shared 参数。")
                sys.exit(1)

        print("[1/3] 暂存并提交本地变更...")
        run_git("add", "-A")
        run_git("commit", "-m", args.message)
    else:
        print(f"[提示] 工作区没有新变更，直接同步并推送分支 {branch}...")

    print("[2/3] 同步最新 origin/main 做防冲突预检...")
    run_git("fetch", "origin")
    merge = run_git("merge", "origin/main", "--no-edit", check=False)
    if merge.returncode != 0:
        run_git("merge", "--abort", check=False)
        print("[检测到与 main 冲突] 你的本地提交已安全保留，已自动取消合并，请将以下信息发给组长：")
        print(merge.stdout + merge.stderr)
        sys.exit(1)

    print(f"[3/3] 安全推送到远端分支 origin/{branch}（严禁 force push）...")
    run_git("push", "origin", branch)
    print(f"\n[上传成功] 已安全推送到 {branch}！")
    print(f"请打开以下链接发起 Pull Request（由组长审核合并）：\n{REPO_URL_PR_BASE}{branch}")


def main() -> None:
    parser = argparse.ArgumentParser(description="跨境电商 AI ERP 安全 Git 助手")
    sub = parser.add_subparsers(dest="command", required=True)

    p_setup = sub.add_parser("setup", help="启用本地 .githooks 并写入 .local-member.md")
    p_setup.add_argument("--role", required=True, choices=["leader", "A", "B", "C", "D"])
    p_setup.add_argument("--branch", required=True)
    p_setup.set_defaults(func=cmd_setup)

    p_sync = sub.add_parser("sync", help="安全同步 origin/main 到当前分支")
    p_sync.set_defaults(func=cmd_sync)

    p_push = sub.add_parser("push", help="目录越界校验 + 冲突预检 + 安全推送")
    p_push.add_argument("--role", required=True, choices=["leader", "A", "B", "C", "D"])
    p_push.add_argument("-m", "--message", required=True)
    p_push.add_argument("--allow-shared", action="store_true")
    p_push.set_defaults(func=cmd_push)

    parsed = parser.parse_args()
    parsed.func(parsed)


if __name__ == "__main__":
    main()
