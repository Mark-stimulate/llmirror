"""Portable entry point for the Windows executable and Linux Python runtime."""
import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

import uvicorn
from app import VERSION, create_app
from store import Store, password_hash


def root_dir():
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent


def bundle_dir():
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def acquire_lock(folder, filename="app.lock"):
    handle = open(folder / filename, "a+b")
    if os.fstat(handle.fileno()).st_size == 0:
        handle.write(b"0")
        handle.flush()
    handle.seek(0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, IOError):
        handle.close()
        return None
    return handle


def server_available(url):
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url + "/api/health", timeout=1) as response:
            return json.load(response).get("product") == "llmirror"
    except (OSError, ValueError):
        return False


def open_when_ready(url):
    for _ in range(100):
        if server_available(url):
            webbrowser.open(url)
            return
        time.sleep(0.3)


def is_installed(root):
    return os.name == "nt" and any(
        root.is_relative_to(Path(folder).resolve())
        for name in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")
        if (folder := os.environ.get(name))
    )


def data_location(root, override, installed):
    if override:
        return Path(override).resolve()
    portable = root / "data"
    if installed and not any((portable / name).is_file() for name in ("llmirror.db", "pulse.db", "vault.key")):
        if local := os.environ.get("LOCALAPPDATA"):
            return Path(local) / "llmirror"
    return portable


def tray_enabled(argv):
    headless = {"--no-browser", "--backup", "--reset-password", "-h", "--help"}
    return os.name == "nt" and getattr(sys, "frozen", False) and not headless.intersection(argv)


def show_tray_error(message):
    import ctypes
    ctypes.windll.user32.MessageBoxW(None, message, "词镜 llmirror", 0x10)


def main():
    for stream in (sys.stdout, sys.stderr):
        if stream and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="词镜 llmirror · Windows / Linux API 实测看板")
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    parser.add_argument("--data-dir")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--backup", action="store_true")
    parser.add_argument("--reset-password", action="store_true")
    args = parser.parse_args()
    root = root_dir()
    installed = is_installed(root)
    data_dir = data_location(root, args.data_dir, installed)
    data_dir.mkdir(parents=True, exist_ok=True)
    config_path = root / "server.json"
    if installed and not config_path.is_file():
        config_path = data_dir / "server.json"
    config = {"host": "127.0.0.1", "port": 8765}
    if config_path.exists():
        config.update(json.loads(config_path.read_text(encoding="utf-8-sig")))
    else:
        config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    host = args.host or config["host"]
    port = args.port or int(config["port"])
    if not 1 <= port <= 65535:
        raise ValueError("端口必须在1—65535之间")
    if args.backup:
        migration_lock = None
        if not (data_dir / "llmirror.db").exists() and (data_dir / "pulse.db").exists():
            migration_lock = acquire_lock(data_dir)
            if migration_lock is None:
                raise RuntimeError("请先停止旧实例，再执行首次数据迁移或备份。")
        try:
            print("备份已创建：", Store(data_dir).backup())
        finally:
            if migration_lock is not None:
                migration_lock.close()
        return
    url = f"http://127.0.0.1:{port}"
    if tray_enabled(sys.argv[1:]):
        tray_lock = acquire_lock(data_dir, "tray.lock")
        if tray_lock is None:
            if server_available(url):
                webbrowser.open(url)
            else:
                show_tray_error("词镜已在任务栏通知区域。右键图标可启动服务。")
            return
        with tray_lock:
            configure_logging(data_dir)
            from windows_tray import TrayServer, run_tray

            def make_server():
                return uvicorn.Server(uvicorn.Config(
                    lambda: create_app(data_dir, asset_location(root)), factory=True, host=host, port=port,
                    log_config=None, **server_options()))

            controller = TrayServer(make_server, lambda: acquire_lock(data_dir))
            run_tray(controller, bundle_dir() / "icon.ico", url, lambda: server_available(url))
        return

    lock = acquire_lock(data_dir)
    if lock is None:
        print("词镜已在运行。请先停止已有窗口或 Windows 服务后，再调整运行方式。")
        if not args.no_browser:
            open_when_ready(url)
        return
    if args.reset_password:
        import getpass
        store = Store(data_dir)
        username = input("要重置的账号：").strip()
        user = store.one("SELECT id FROM users WHERE username=?", (username,))
        if not user:
            print("账号不存在。")
            return
        first = getpass.getpass("新密码（至少6个字符，不显示输入）：")
        second = getpass.getpass("再输入一次：")
        if first != second or not 6 <= len(first) <= 128:
            print("两次密码不一致，或长度不符合要求。未修改。")
            return
        with store.connection() as db:
            db.execute("UPDATE users SET password=? WHERE id=?", (password_hash(first), user["id"]))
            db.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
        print("密码已重置。请重新启动词镜。")
        return
    configure_logging(data_dir)
    app = create_app(data_dir, asset_location(root))
    print(f"\n  词镜 llmirror · API 实测看板 v{VERSION}\n")
    print("  本机访问：", url)
    if host == "0.0.0.0":
        try:
            addresses = sorted({x[4][0] for x in socket.getaddrinfo(socket.gethostname(), port, socket.AF_INET)})
            for address in addresses:
                if not address.startswith("127."):
                    print(f"  局域网参考：http://{address}:{port} （需放行防火墙）")
        except OSError:
            pass
    print("  数据目录：", data_dir)
    print("  首次使用请在本机网页创建管理员账号。\n  此窗口保持运行；按 Ctrl+C 可停止。\n")
    if not args.no_browser:
        threading.Thread(target=open_when_ready, args=(url,), daemon=True).start()
    try:
        uvicorn.run(app, host=host, port=port, **server_options())
    finally:
        lock.close()


def asset_location(root):
    assets = root / "static"
    return assets if (assets / "index.html").is_file() else bundle_dir() / "static"


def configure_logging(data_dir):
    logs = data_dir / "logs"
    logs.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, handlers=[
        RotatingFileHandler(logs / "runtime.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"),
    ], format="%(asctime)s %(levelname)s %(name)s %(message)s")


def server_options():
    return dict(workers=1, access_log=False, log_level="warning", proxy_headers=True,
                forwarded_allow_ips="127.0.0.1", timeout_keep_alive=5,
                timeout_graceful_shutdown=15, limit_concurrency=100)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        if tray_enabled(sys.argv[1:]):
            show_tray_error(f"启动失败：{exc}")
            raise SystemExit(1)
        print("启动失败：", str(exc))
        print("请确认目录可写、端口未占用，或查看使用说明。")
        if sys.stdin and sys.stdin.isatty():
            input("按回车退出…")
        raise SystemExit(1)
