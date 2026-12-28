#!/usr/bin/python3
"""Ubuntu <-> iOS 共享剪贴板。

必须用系统自带的 /usr/bin/python3 运行（自带 GTK3 绑定），无需安装任何依赖。

  share_clipboard.py serve   启动服务（平时由 systemd 负责）
  share_clipboard.py url     打印手机要打开的地址和二维码
"""
import argparse
import base64
import email.parser
import email.policy
import hashlib
import hmac
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

ROOT = Path(__file__).resolve().parent
CONFIG = Path(os.environ.get(
    "SHARE_CLIPBOARD_CONFIG",
    str(Path.home() / ".config/share-clipboard/config.json")))
MAX_BODY = 50 * 1024 * 1024


def load_config():
    if CONFIG.exists():
        return json.loads(CONFIG.read_text())
    config = {"port": 8765, "key": secrets.token_urlsafe(16)}
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(CONFIG), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(config, f, indent=2)
    return config


# ---------------------------------------------------------------- 剪贴板

class BadContent(Exception):
    """手机发来的内容无法放进剪贴板。"""


class Clipboard:
    """GTK 剪贴板的线程安全封装。GTK 调用只发生在主线程。"""

    def __init__(self):
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gdk, GdkPixbuf, GLib, Gtk
        self.Gdk, self.GdkPixbuf, self.GLib, self.Gtk = Gdk, GdkPixbuf, GLib, Gtk
        if Gdk.Display.get_default() is None:
            sys.exit("连不上图形界面（DISPLAY=%s）" % os.environ.get("DISPLAY"))
        self.lock = threading.Lock()
        self.epoch = secrets.token_hex(4)  # 重启后版本号不会与旧的混淆
        self.version = 0
        self.kind, self.data, self.digest = "empty", b"", None
        self.reading = self.dirty = False
        self.board = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        self.board.connect("owner-change", lambda *_: self._schedule_read())
        self._schedule_read()

    def snapshot(self):
        with self.lock:
            return "%s-%d" % (self.epoch, self.version), self.kind, self.data

    def _store(self, kind, data, digest):
        with self.lock:
            if digest == self.digest:
                return
            self.version += 1
            self.kind, self.data, self.digest = kind, data, digest

    @staticmethod
    def _text_digest(text):
        return "text", hashlib.sha256(text.encode("utf-8", "replace")).digest()

    @staticmethod
    def _image_digest(pixbuf):
        # 按像素比较：同一张图片经过剪贴板后编码会变，像素不变
        return ("image", pixbuf.get_width(), pixbuf.get_height(),
                hashlib.sha256(pixbuf.read_pixel_bytes().get_data()).digest())

    # --- Ubuntu 上有人复制了东西

    def _schedule_read(self):
        # wait_for_* 会重入主循环，所以读取期间的变化只做标记，读完再读一次
        if self.reading:
            self.dirty = True
            return
        self.reading = True
        self.GLib.timeout_add(50, self._read)

    def _read(self):
        self.dirty = False
        try:
            before = self.version
            content = self._read_content()
            # 读取期间手机发来了新内容，则丢弃这次的旧结果
            if content and before == self.version and not self.dirty:
                self._store(*content)
        finally:
            self.reading = False
            if self.dirty:
                self._schedule_read()
        return False

    def _read_content(self):
        ok, targets = self.board.wait_for_targets()
        names = {t.name() for t in targets} if ok and targets else set()
        if "x-kde-passwordManagerHint" in names:
            return "empty", b"", None  # 密码管理器标记的机密内容不共享
        text = self.board.wait_for_text()
        if text:
            return "text", text.encode("utf-8", "replace"), self._text_digest(text)
        if any(n.startswith("image/") for n in names):
            pixbuf = self.board.wait_for_image()
            if pixbuf:
                ok, png = pixbuf.save_to_bufferv("png", [], [])
                return "image", bytes(png), self._image_digest(pixbuf)
        return None  # 内容为空或来源程序退出：保留上一次内容

    # --- 手机发来了东西（在 HTTP 线程中调用）

    def set_text(self, text):
        text = text.replace("\0", "")

        def apply():
            self._store("text", text.encode("utf-8", "replace"), self._text_digest(text))
            self.board.set_text(text, -1)
        self._on_main(apply)

    def set_image(self, raw):
        try:
            loader = self.GdkPixbuf.PixbufLoader()
            try:
                loader.write(raw)
            finally:
                loader.close()
            pixbuf = loader.get_pixbuf().apply_embedded_orientation()
            png = bytes(pixbuf.save_to_bufferv("png", [], [])[1])
        except (self.GLib.Error, AttributeError):
            raise BadContent("不支持这种图片格式，请先转换为 JPEG 或 PNG")

        def apply():
            self._store("image", png, self._image_digest(pixbuf))
            self.board.set_image(pixbuf)
        self._on_main(apply)

    def _on_main(self, func):
        done, errors = threading.Event(), []

        def run():
            try:
                func()
            except Exception as e:
                errors.append(e)
            done.set()
            return False
        self.GLib.idle_add(run)
        if not done.wait(10):
            raise RuntimeError("图形界面没有响应")
        if errors:
            raise errors[0]


# ---------------------------------------------------------------- HTTP

def looks_like_image(raw):
    return (raw.startswith((b"\x89PNG\r\n", b"\xff\xd8\xff", b"GIF8", b"BM",
                            b"II*\0", b"MM\0*"))
            or (raw[:4] == b"RIFF" and raw[8:12] == b"WEBP")
            or (raw[4:8] == b"ftyp" and raw[8:12] in
                (b"heic", b"heix", b"mif1", b"msf1", b"heif", b"avif")))


def parse_push(content_type, body):
    """返回 ("text", str) 或 ("image", bytes)。

    快捷指令以表单提交：file 字段给图片，text 字段给纯文本（富文本会被
    iOS 自动转成纯文本）。两个字段都填剪贴板，由这里判断该用哪个。
    """
    mime = content_type.split(";")[0].strip().lower()
    fields = {}
    if mime == "multipart/form-data":
        message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
            b"Content-Type: " + content_type.encode("latin-1") + b"\r\n\r\n" + body)
        for part in message.iter_parts():
            name = part.get_param("name", header="content-disposition")
            fields[name] = part.get_payload(decode=True) or b""
    elif mime == "application/x-www-form-urlencoded":
        parsed = parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)
        fields = {k: v[0].encode() for k, v in parsed.items()}
    elif mime == "application/json":
        try:
            fields = {"text": str(json.loads(body.decode("utf-8"))["text"]).encode()}
        except (ValueError, KeyError, TypeError):
            raise BadContent("JSON 应为 {\"text\": \"...\"}")
    else:
        fields = {"file": body}

    raw = fields.get("file", b"")
    if looks_like_image(raw):
        return "image", raw
    data = fields.get("text") or raw
    if not data:
        raise BadContent("剪贴板是空的")
    try:
        return "text", data.decode("utf-8")
    except UnicodeDecodeError:
        raise BadContent("只支持文字和图片")


def notify(kind, preview):
    title = "收到 iPhone 的" + ("图片" if kind == "image" else "文字")
    try:
        subprocess.run(["notify-send", "-i", "edit-paste", "-h", "int:transient:1",
                        title, preview], timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass


class Handler(BaseHTTPRequestHandler):
    clipboard = None
    key = ""
    timeout = 60

    def log_message(self, *args):
        pass  # 请求地址里有密钥，不写日志

    def reply(self, status, body, mime="application/json; charset=utf-8"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def route(self):
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        allowed = hmac.compare_digest(query.get("key", "").encode(), self.key.encode())
        return url.path, query, allowed

    def do_GET(self):
        path, query, allowed = self.route()
        if path == "/":  # 页面本身不含任何机密
            return self.reply(200, (ROOT / "index.html").read_bytes(),
                              "text/html; charset=utf-8")
        if path != "/clip":
            return self.reply(404, {"error": "not found"})
        if not allowed:
            return self.reply(403, {"error": "密钥不对"})
        version, kind, data = self.clipboard.snapshot()
        if query.get("since") == version:
            return self.reply(200, {"version": version, "unchanged": True})
        self.reply(200, {
            "version": version,
            "type": kind,
            "text": data.decode("utf-8") if kind == "text" else "",
            "image": base64.b64encode(data).decode() if kind == "image" else "",
        })

    def do_POST(self):
        path, _, allowed = self.route()
        self.close_connection = True
        if path != "/clip":
            return self.reply(404, {"error": "not found"})
        if not allowed:
            return self.reply(403, {"error": "密钥不对"})
        try:
            length = int(self.headers["Content-Length"])
        except (TypeError, ValueError):
            return self.reply(411, {"error": "缺少 Content-Length"})
        if not 0 <= length <= MAX_BODY:
            return self.reply(413, {"error": "内容太大，上限 50 MB"})
        body = self.rfile.read(length)
        if len(body) != length:
            return self.reply(400, {"error": "内容没有传完"})
        try:
            kind, content = parse_push(self.headers.get("Content-Type", ""), body)
            if kind == "image":
                self.clipboard.set_image(content)
                preview = "可以直接粘贴了"
            else:
                self.clipboard.set_text(content)
                preview = content[:80]
        except BadContent as e:
            return self.reply(415, {"error": str(e)})
        except Exception as e:
            print("写入剪贴板失败: %r" % e, file=sys.stderr, flush=True)
            return self.reply(500, {"error": "写入 Ubuntu 剪贴板失败"})
        self.reply(200, {"ok": True, "type": kind})
        notify(kind, preview)


# ---------------------------------------------------------------- 命令行

def serve(config):
    Handler.clipboard = Clipboard()
    Handler.key = config["key"]
    server = ThreadingHTTPServer(("0.0.0.0", config["port"]), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print("共享剪贴板已启动，端口 %d" % config["port"], flush=True)
    import signal
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    Handler.clipboard.Gtk.main()


def lan_ip():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("192.0.2.1", 9))  # UDP connect 不发包，只用来查默认网卡
        return s.getsockname()[0]


def print_url(config):
    url = "http://%s:%d/?key=%s" % (lan_ip(), config["port"], quote(config["key"]))
    sys.path.insert(0, str(ROOT / "vendor"))
    try:
        import segno
        segno.make(url).terminal(compact=True)
    except ImportError:
        pass
    print(url)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Ubuntu <-> iOS 共享剪贴板")
    parser.add_argument("command", choices=["serve", "url"])
    {"serve": serve, "url": print_url}[parser.parse_args().command](load_config())
