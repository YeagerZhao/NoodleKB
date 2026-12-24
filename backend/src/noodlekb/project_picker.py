"""Show a native local dialog in a short-lived process, outside the API worker threads."""
import os
from pathlib import Path
import subprocess
import sys
from threading import Lock

_dialog = Lock()


def pick_folder():
    from .errors import KnowledgeError
    if os.name != "nt":
        raise KnowledgeError("PICKER_UNAVAILABLE", "此环境请直接填写本机文件夹地址。", 409)
    if not _dialog.acquire(blocking=False):
        raise KnowledgeError("PICKER_BUSY", "已有选择窗口，请先完成或取消。", 409)
    try:
        result = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", __file__],
                                creationflags=subprocess.CREATE_NO_WINDOW, timeout=300,
                                capture_output=True, check=True, encoding="utf-8")
        choice = result.stdout.strip()
        return str(Path(choice)) if choice else None
    except (OSError, subprocess.SubprocessError):
        raise KnowledgeError("PICKER_UNAVAILABLE", "无法打开选择窗口，请直接粘贴本机目录地址。", 409) from None
    finally:
        _dialog.release()


if __name__ == "__main__":
    from tkinter import Tk, filedialog

    window = Tk()
    window.withdraw()
    window.attributes("-topmost", True)
    try:
        print(filedialog.askdirectory(parent=window, mustexist=True, title="NoodleKB · 选择文件夹") or "")
    finally:
        window.destroy()
