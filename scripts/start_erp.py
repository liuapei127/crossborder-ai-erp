"""Windows 本地开发启动器。前后端脱离启动窗口，使用 MySQL 演示库。"""

import argparse
import json
import msvcrt
import os
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime
from http.client import HTTPConnection, HTTPException
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOGS = ROOT / "logs"
VENV_PYTHON = ROOT / "backend" / ".venv" / "Scripts" / "python.exe"
HOST = "127.0.0.1"
API, WEB = 8001, 5174
INTEGRATED_PORTS = (8021, 5191)


def backend_python():
    return str(VENV_PYTHON) if VENV_PYTHON.is_file() else sys.executable


def _list_port_processes(port):
    script = (
        f"$conns = Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue; "
        "$pids = @($conns | Select-Object -ExpandProperty OwningProcess -Unique); "
        "$items = foreach ($p in $pids) { "
        "  $proc = Get-CimInstance Win32_Process -Filter \"ProcessId = $p\" -ErrorAction SilentlyContinue; "
        "  if ($proc) { "
        "    $parent = Get-CimInstance Win32_Process -Filter \"ProcessId = $($proc.ParentProcessId)\" -ErrorAction SilentlyContinue; "
        "    [PSCustomObject]@{ "
        "      pid = [int]$proc.ProcessId; "
        "      cmd = [string]$proc.CommandLine; "
        "      parent_pid = if ($parent) { [int]$parent.ProcessId } else { 0 }; "
        "      parent_cmd = if ($parent) { [string]$parent.CommandLine } else { '' } "
        "    } "
        "  } "
        "}; "
        "@($items) | ConvertTo-Json -Compress"
    )
    res = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", script],
        capture_output=True, text=True, check=False,
    )
    raw = (res.stdout or "").strip()
    if not raw:
        return []
    parsed = json.loads(raw)
    return parsed if isinstance(parsed, list) else [parsed]


def _is_erp_process(port, info):
    combined = f"{info.get('cmd', '')} {info.get('parent_cmd', '')}".lower()
    repo_marker = str(ROOT).lower()
    if repo_marker in combined:
        return True
    if port == API and "uvicorn" in combined and "app.main:app" in combined and str(API) in combined:
        return True
    if port == WEB and "vite" in combined and str(WEB) in combined:
        return True
    return False


def stop_service(name, port):
    procs = _list_port_processes(port)
    if not procs:
        print(f"[OK] {name} {port} 未运行")
        return
    pids_to_kill = []
    for info in procs:
        if not _is_erp_process(port, info):
            raise RuntimeError(
                f"端口 {port} 被非本项目的进程占用 (PID {info.get('pid')}): {info.get('cmd') or 'unknown'}，已拒绝终止。"
            )
        pids_to_kill.append(info["pid"])
        parent_cmd = (info.get("parent_cmd") or "").lower()
        if info.get("parent_pid") and (".venv\\scripts\\python.exe" in parent_cmd or str(ROOT).lower() in parent_cmd):
            pids_to_kill.append(info["parent_pid"])

    for pid in dict.fromkeys(pids_to_kill):
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/F", "/T"],
            capture_output=True, text=True, check=False,
        )

    deadline = time.monotonic() + 10
    while listening(port):
        if time.monotonic() >= deadline:
            raise RuntimeError(f"停止 {name} ({port}) 超时，端口仍被占用。")
        time.sleep(0.25)
    print(f"[OK] {name} {port} 已停止")


def print_status():
    ok = True
    for name, port in (("ERP 后端", API), ("ERP 前端", WEB)):
        if not listening(port):
            print(f"[DOWN] {name} {port} 未监听")
            ok = False
            continue
        try:
            check(port)
            print(f"[OK] {name} {port} 运行正常")
        except (OSError, HTTPException, ValueError) as exc:
            print(f"[WARN] {name} {port} 端口监听但检查失败: {exc}")
            ok = False
    if not ok:
        raise RuntimeError("部分 ERP 服务未就绪")


def get(port, path):
    conn = HTTPConnection(HOST, port, timeout=2)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f"{path} HTTP {response.status}")
        return response.read(65536).decode("utf-8")
    finally:
        conn.close()


def check(port):
    if port == WEB and "<title>Aether 跨境电商 AI ERP" not in get(WEB, "/"):
        raise ValueError("首页与 Aether ERP 不符")
    health = json.loads(get(port, "/api/health"))
    if not isinstance(health, dict) or health.get("status") != "ok" or not {
        "demo", "qwen_enabled", "rag_chunks", "llm_model"
    }.issubset(health):
        raise ValueError("健康检查与 ERP 不符")
    if health.get("database_backend") != "mysql" or health.get("database_target") != "demo":
        raise ValueError("当前服务未使用 MySQL 演示库 crossborder_erp_demo")
    if (API, WEB) == INTEGRATED_PORTS:
        if (health.get('model_status') != 'bailian_demo' or not health.get('integrated_demo')
                or health.get('rag_backend') != 'milvus' or not health.get('rag_health', {}).get('ready')):
            raise ValueError('整合版模型、路由或 Milvus 未就绪')
    if port == WEB:
        direct = json.loads(get(API, "/api/health"))
        # Probe age, request counts and backend readiness can change between samples.
        dynamic = {"rag_health", "rag_warmup", "rag_backend"}
        if any(health.get(key) != direct.get(key) for key in (health.keys() | direct.keys()) - dynamic):
            raise ValueError("前端代理与后端健康信息不一致")


def listening(port):
    with socket.socket() as sock:
        sock.settimeout(0.25)
        return sock.connect_ex((HOST, port)) == 0


def ensure_service(name, port, cwd, command, env, log_name):
    log = LOGS / log_name
    proc = None
    if not listening(port):
        print(f"正在启动{name} ({port}) ...", flush=True)
        with log.open("ab") as output:
            output.write(f"\n--- {datetime.now():%Y-%m-%d %H:%M:%S} ---\n".encode())
            output.flush()
            # 用 CREATE_NO_WINDOW 替代 DETACHED_PROCESS，避免 .venv 壳进程再拉起
            # 真实 python.exe 时触发 Windows 自动弹出空白 conhost 黑框窗口。
            proc = subprocess.Popen(
                command, cwd=cwd, env={**os.environ, **env},
                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
            )

    deadline = time.monotonic() + (60 if proc else 4)
    while True:
        if proc and proc.poll() is not None:
            raise RuntimeError(f"{name}退出，错误码 {proc.returncode}。日志见 {log}")
        try:
            check(port)
            print(f"[OK] {name} {port} " + ("已启动" if proc else "已在运行"))
            return
        except (OSError, HTTPException, ValueError) as exc:
            if time.monotonic() >= deadline:
                hint = f"日志见 {log}" if proc else "端口已被占用或服务异常，已保留原进程"
                raise RuntimeError(f"{name} {port} 检查失败 ({exc})。{hint}") from exc
            time.sleep(0.4)


def start():
    frontend = ROOT / "frontend"
    node = shutil.which("node.exe")
    if not node:
        raise RuntimeError("未找到 Node.js，请安装后重试。")
    vite = frontend / "node_modules/vite/bin/vite.js"
    if not vite.is_file():
        pnpm = shutil.which("pnpm.cmd")
        if not pnpm:
            raise RuntimeError("缺少前端依赖，请先安装 pnpm。")
        subprocess.run([pnpm, "install", "--frozen-lockfile"], cwd=frontend, check=True)

    env = {"DATABASE_TARGET": "demo", "PYTHONUTF8": "1"}
    if (API, WEB) == INTEGRATED_PORTS:
        env.update(APP_ENV='demo', DEMO_MODE='true', MODEL_CHANNEL='bailian_demo',
                   RAG_BACKEND='milvus', RAG_ONLINE_DEMO='true', RAG_WARMUP_ENABLED='true',
                   COPILOT_DEMO_ROUTER='true', RAG_LOOKUP_TIMEOUT_SECONDS='10',
                   COPILOT_JOINT_BUDGET_SECONDS='12')
    ensure_service(
        "ERP 后端", API, ROOT / "backend",
        [backend_python(), "-m", "uvicorn", "app.main:app", "--host", HOST, "--port", str(API)],
        env,
        "erp-backend.log",
    )
    # Vite 在非 CI 模式会监听 stdin 结束事件，后台运行时不依赖终端输入。
    ensure_service(
        "ERP 前端", WEB, frontend,
        [node, str(vite), "--host", HOST, "--port", str(WEB), "--strictPort"],
        {"VITE_API_TARGET": f"http://{HOST}:{API}", "VITE_PORT": str(WEB), "CI": "true"},
        "erp-frontend.log",
    )


def main():
    global API, WEB
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--integrated', action='store_true', help='整合演示 8021/5191，启用在线模型和口语路由')
    parser.add_argument("--no-open", action="store_true", help="只启动并验证，不打开浏览器")
    parser.add_argument("--status", action="store_true", help="仅检查前后端状态")
    parser.add_argument("--stop", action="store_true", help="安全停止本项目的 8001/5174 服务")
    parser.add_argument("--restart", action="store_true", help="重启前后端 8001/5174 服务")
    parser.add_argument("--restart-backend", action="store_true", help="仅重启后端 8001 服务")
    parser.add_argument("--restart-frontend", action="store_true", help="仅重启前端 5174 服务")
    args = parser.parse_args()
    if args.integrated:
        API, WEB = INTEGRATED_PORTS
    if args.status:
        print_status()
        return
    LOGS.mkdir(exist_ok=True)
    # Windows 在文件关闭时自动释放锁，避免连续双击同时初始化演示库。
    with (LOGS / "erp-start.log").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("已有启动任务正在运行，请稍候。") from exc
        if args.stop:
            stop_service("ERP 后端", API)
            stop_service("ERP 前端", WEB)
            return
        if args.restart or args.restart_backend:
            stop_service("ERP 后端", API)
        if args.restart or args.restart_frontend:
            stop_service("ERP 前端", WEB)
        start()
    url = f"http://{HOST}:{WEB}/"
    print(f"ERP 已就绪，访问 {url}")
    if not args.no_open:
        os.startfile(url)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(f"[ERP] {error}")
