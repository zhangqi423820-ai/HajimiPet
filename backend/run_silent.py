"""
HajimiPet 静默后台启动入口（配合 pythonw.exe 使用，彻底无黑框命令行）
所有标准输出、错误输出、uvicorn 访问日志与异常堆栈统一写入项目根目录 logs/backend.log（自动轮转）。
"""
import logging
from logging.handlers import RotatingFileHandler
import os
import socket
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent
LOGS_DIR = PROJECT_ROOT / "logs"
LOGS_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOGS_DIR / "backend.log"

os.chdir(str(BACKEND_DIR))
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


class _StreamToLogger:
    """将 print / stdout / stderr 重定向到 RotatingFileHandler，防止 pythonw 下 None 报错。"""

    def __init__(self, logger: logging.Logger, level: int):
        self.logger = logger
        self.level = level
        self._buf = ""

    def write(self, message: str):
        if not message:
            return 0
        self._buf += str(message)
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            line = line.rstrip("\r")
            if line:
                self.logger.log(self.level, line)
        return len(message)

    def flush(self):
        if self._buf.strip():
            self.logger.log(self.level, self._buf.rstrip("\r\n"))
            self._buf = ""

    def isatty(self):
        return False


def setup_logging() -> logging.Logger:
    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    handler = RotatingFileHandler(
        str(LOG_FILE),
        maxBytes=2 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    handler.setFormatter(fmt)

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()
    root.addHandler(handler)

    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "fastapi"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.addHandler(handler)
        lg.setLevel(logging.INFO)
        lg.propagate = False

    sys.stdout = _StreamToLogger(logging.getLogger("backend.stdout"), logging.INFO)
    sys.stderr = _StreamToLogger(logging.getLogger("backend.stderr"), logging.ERROR)
    return logging.getLogger("hajimi.launcher")


def is_port_in_use(host: str = "127.0.0.1", port: int = 8765) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.4):
            return True
    except OSError:
        return False


def main():
    logger = setup_logging()
    if is_port_in_use("127.0.0.1", 8765):
        logger.info("端口 127.0.0.1:8765 已有后端在运行，跳过重复启动。")
        return

    logger.info("=== HajimiPet 静默后端启动 (127.0.0.1:8765) ===")
    try:
        import uvicorn

        uvicorn.run(
            "server:app",
            host="127.0.0.1",
            port=8765,
            log_config=None,
            access_log=True,
            use_colors=False,
        )
    except Exception:
        logger.exception("后端运行发生未捕获异常")
        raise
    finally:
        logger.info("=== HajimiPet 后端已退出 ===")


if __name__ == "__main__":
    main()
