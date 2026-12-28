"""端到端测试：在独立的 X 显示器里跑真实服务，不碰桌面剪贴板。

  DISPLAY=:1 Xephyr :77 & DISPLAY=:77 /usr/bin/python3 test_share_clipboard.py
"""
import base64, json, os, subprocess, sys, tempfile, time, unittest
import urllib.error, urllib.request
from pathlib import Path

if os.environ.get("DISPLAY") in (None, "", ":0", ":1"):
    sys.exit("请指定独立的 DISPLAY，避免覆盖桌面剪贴板")

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk

PORT, KEY = 18765, "test-key"
URL = "http://127.0.0.1:%d/clip?key=%s" % (PORT, KEY)
board = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)


def spin(seconds=0.5):
    GLib.timeout_add(int(seconds * 1000), Gtk.main_quit)
    Gtk.main()


def http(url=URL, data=None, mime=None):
    req = urllib.request.Request(url, data, {"Content-Type": mime} if mime else {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def form(**fields):
    out = b""
    for name, value in fields.items():
        out += b'--B\r\nContent-Disposition: form-data; name="%s"; filename="x"\r\n\r\n' % name.encode()
        out += value + b"\r\n"
    return out + b"--B--\r\n", "multipart/form-data; boundary=B"


def picture(color, fmt="png"):
    p = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 300, 200)
    p.fill(color)
    return p, bytes(p.save_to_bufferv(fmt, [], [])[1])


class Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        config = Path(cls.tmp.name, "config.json")
        config.write_text(json.dumps({"port": PORT, "key": KEY}))
        cls.proc = subprocess.Popen(
            ["/usr/bin/python3", str(Path(__file__).with_name("share_clipboard.py")), "serve"],
            env=dict(os.environ, SHARE_CLIPBOARD_CONFIG=str(config),
                     DBUS_SESSION_BUS_ADDRESS="disabled:"))
        for _ in range(50):
            try:
                http()
                return
            except urllib.error.URLError:
                time.sleep(0.1)
        raise RuntimeError("服务没有启动")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait()
        cls.tmp.cleanup()

    def test_ubuntu_text(self):
        for text in ("你好 👋\n第二行", "再来一次"):
            board.set_text(text, -1)
            spin()
            self.assertEqual(http()[1]["text"], text)

    def test_ubuntu_image(self):
        pixbuf, _ = picture(0x3366FFFF)
        board.set_image(pixbuf)
        spin()
        clip = http()[1]
        self.assertEqual((clip["type"], clip["text"]), ("image", ""))
        self.assertTrue(base64.b64decode(clip["image"]).startswith(b"\x89PNG"))

    def test_phone_text(self):
        # 快捷指令：两个字段都填剪贴板，file 字段可能是 RTF
        self.assertEqual(http(URL, *form(text="来自手机 📱".encode(), file=b"{\\rtf1 x}"))[0], 200)
        self.assertEqual(board.wait_for_text(), "来自手机 📱")
        for data, mime in ((b'{"text":"j"}', "application/json"), (b"raw", "text/plain"),
                           (b"text=a%2Bb", "application/x-www-form-urlencoded")):
            self.assertEqual(http(URL, data, mime)[0], 200)
        self.assertEqual(board.wait_for_text(), "a+b")

    def test_phone_image(self):
        for fmt in ("png", "jpeg"):
            _, raw = picture(0xFF0000FF, fmt)
            self.assertEqual(http(URL, *form(text=b"IMG_1.png", file=raw))[1]["type"], "image")
            got = board.wait_for_image()
            self.assertEqual((got.get_width(), got.get_height()), (300, 200))
        before = http()[1]["version"]
        spin(1)  # 自己写入的图片不应被当作新内容
        self.assertTrue(http(URL + "&since=" + before)[1].get("unchanged"))

    def test_large_image(self):
        raw = os.urandom(3000 * 2000 * 3)
        p = GdkPixbuf.Pixbuf.new_from_bytes(
            GLib.Bytes.new(raw), GdkPixbuf.Colorspace.RGB, False, 8, 3000, 2000, 9000)
        body = form(file=bytes(p.save_to_bufferv("png", [], [])[1]))
        self.assertEqual(http(URL, *body)[0], 200)
        self.assertEqual(board.wait_for_image().read_pixel_bytes().get_data(), raw)

    def test_rejects(self):
        self.assertEqual(http(URL + "x")[0], 403)
        self.assertEqual(http(URL + "x", b"hi", "text/plain")[0], 403)
        self.assertEqual(http(URL, *form(text=b"", file=b""))[0], 415)
        self.assertEqual(http(URL, *form(file=b"\0\0\0\x18ftypheic1234"))[0], 415)
        self.assertEqual(http(URL, *form(file=b"\x89PNG\r\n\x1a\nbroken"))[0], 415)
        self.assertEqual(http(URL, *form(file=b"\xff\xfe\x00\x81"))[0], 415)


if __name__ == "__main__":
    unittest.main()
