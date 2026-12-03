"""Windows notification-area controls for a single llmirror server."""

import logging
import threading
import webbrowser

from PIL import Image
from pystray import Icon, Menu, MenuItem


class TrayServer:
    def __init__(self, make_server, acquire_lock):
        self.make_server = make_server
        self.acquire_lock = acquire_lock
        self._guard = threading.Lock()
        self._thread = None
        self._server = None
        self._state = "stopped"

    @property
    def state(self):
        with self._guard:
            if self._state == "starting" and self._server.started:
                return "running"
            return self._state

    def start(self):
        with self._guard:
            if self._thread is not None:
                return
            self._server = self.make_server()
            self._state = "starting"
            self._thread = threading.Thread(target=self._serve, args=(self._server,), name="llmirror-server")
            self._thread.start()

    def stop(self):
        with self._guard:
            if self._thread is not None:
                self._state = "stopping"
                self._server.should_exit = True

    def close(self):
        with self._guard:
            thread = self._thread
        self.stop()
        if thread is not None:
            thread.join()

    def _serve(self, server):
        lock = None
        outcome = "failed"
        try:
            lock = self.acquire_lock()
            if lock is None:
                outcome = "external"
                return
            if not server.should_exit:
                server.run()
        except (Exception, SystemExit):
            logging.getLogger("llmirror.tray").exception("服务启动或运行失败")
        finally:
            if lock is not None:
                lock.close()
            with self._guard:
                self._state = "stopped" if self._state == "stopping" else outcome
                self._server = None
                self._thread = None


def run_tray(controller, icon_path, url, existing_server_available):
    captions = {
        "starting": "正在启动", "running": "服务运行中", "stopping": "正在停止",
        "stopped": "服务已停止", "external": "另一词镜实例在运行", "failed": "启动失败，请查看日志",
    }
    open_browser = threading.Event()
    finished = threading.Event()

    def open_workbench(icon, item):
        if controller.state != "stopping":
            open_browser.set()
            controller.start()

    def start_server(icon, item):
        controller.start()

    def stop_server(icon, item):
        open_browser.clear()
        controller.stop()

    def exit_app(icon, item):
        finished.set()
        icon.stop()

    with Image.open(icon_path) as source:
        icon_image = source.convert("RGBA")
    icon = Icon("llmirror", icon_image, "词镜 · 正在启动", Menu(
        MenuItem("打开工作台", open_workbench, default=True),
        Menu.SEPARATOR,
        MenuItem("启动服务", start_server),
        MenuItem("停止服务", stop_server),
        Menu.SEPARATOR,
        MenuItem("退出词镜", exit_app),
    ))

    def refresh_status():
        previous = "starting"
        while not finished.wait(0.25):
            state = controller.state
            if state != previous:
                icon.title = f"词镜 · {captions[state]}"
                if state == "failed" and icon.HAS_NOTIFICATION:
                    icon.notify("无法启动，请查看数据目录下的 logs/runtime.log。", "词镜")
                previous = state
            if open_browser.is_set() and state in {"running", "external", "failed"}:
                open_browser.clear()
                if state == "running" or (state == "external" and existing_server_available()):
                    webbrowser.open(url)

    monitor = threading.Thread(target=refresh_status, name="llmirror-tray-status", daemon=True)

    def setup(ready_icon):
        ready_icon.visible = True
        open_browser.set()
        controller.start()
        monitor.start()

    try:
        icon.run(setup)
    finally:
        finished.set()
        controller.close()
        if monitor.is_alive():
            monitor.join()
