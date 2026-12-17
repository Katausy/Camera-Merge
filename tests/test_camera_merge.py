import io
import os
import shutil
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen

from PIL import Image
import camera_merge as cm


def jpeg(color="red", size=(400, 200)):
    with Image.new("RGB", size, color) as image:
        out = io.BytesIO()
        image.save(out, "JPEG")
        return out.getvalue()


class Photos(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/slow":
            time.sleep(.8)
        if self.path == "/dead":
            self.send_error(503)
            return
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/red")
            self.end_headers()
            return
        color = "blue" if self.path == "/blue" else "red"
        data = b"not a jpeg" if self.path == "/bad" else jpeg(color)
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Photos)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def config(self, *paths, **kwargs):
        return cm.Config(tuple(cm.Source(str(i), self.base + path)
                               for i, path in enumerate(paths)),
                         panel_width=320, panel_height=200, **kwargs)

    def compose(self, cfg):
        comp = cm.Compositor(cfg)
        self.addCleanup(comp.close)
        return comp.compose()

    def test_layouts(self):
        for n, size in [(1, (320, 232)), (2, (640, 232)),
                        (3, (640, 464)), (4, (640, 464))]:
            with self.subTest(n=n):
                payload, healthy = self.compose(self.config(*(["/red"] * n)))
                with Image.open(io.BytesIO(payload)) as image:
                    self.assertEqual(image.size, size)
                    self.assertEqual(image.format, "JPEG")
                    if n == 3:
                        self.assertLess(max(image.getpixel((20, 350))), 40)
                        self.assertGreater(image.getpixel((320, 350))[0], 200)
                self.assertEqual(healthy, n)

    def test_default_dimensions(self):
        cfg = cm.load_config("config.example.toml")
        self.assertEqual(cfg.size, (2560, 783))

    def test_failures_and_redirect(self):
        payload, healthy = self.compose(self.config("/red", "/dead", "/bad", "/redirect"))
        self.assertEqual(healthy, 1)
        with Image.open(io.BytesIO(payload)) as image:
            self.assertGreater(image.getpixel((160, 132))[0], 200)
            self.assertLess(max(image.getpixel((480, 70))), 40)

    def test_all_failed(self):
        self.assertEqual(self.compose(self.config("/dead", "/bad"))[1], 0)

    def test_deadline_and_busy(self):
        cfg = self.config("/slow", "/red", deadline=.18)
        comp = cm.Compositor(cfg)
        self.addCleanup(comp.close)
        start = time.monotonic()
        _, healthy = comp.compose()
        self.assertEqual(healthy, 1)
        self.assertLess(time.monotonic() - start, .65)
        old = comp.inflight[0]
        self.assertEqual(comp.compose()[1], 1)
        self.assertIs(comp.inflight[0], old)
        old.result(timeout=2)

    def test_rotation_and_flips(self):
        with Image.new("RGB", (20, 10), "red") as original:
            for x in range(10, 20):
                for y in range(10):
                    original.putpixel((x, y), (0, 0, 255))
            out = io.BytesIO()
            original.save(out, "JPEG")
        class Response(io.BytesIO):
            status = 200
        cfg = self.config("/red")
        source = cm.Source("test", self.base + "/red", 90, False, True)
        with patch("camera_merge.build_opener") as opener:
            opener.return_value.open.return_value = Response(out.getvalue())
            image, error = cm.capture(source, cfg)
        self.assertIsNone(error)
        self.assertEqual(image.size, (10, 20))
        self.assertGreater(image.getpixel((5, 2))[2], 200)
        image.close()

    def test_http(self):
        comp = cm.Compositor(self.config("/red", "/blue"))
        self.addCleanup(comp.close)
        with cm.Server(("127.0.0.1", 0), cm.handler_for(comp)) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                with urlopen(base + "/health") as r:
                    self.assertIn(b"0.01", r.read())
                with urlopen(base + "/snapshot.jpg") as r:
                    self.assertEqual(r.headers["X-Cameras-OK"], "2")
                    self.assertEqual(r.headers["Content-Type"], "image/jpeg")
                    self.assertGreater(len(r.read()), 100)
            finally:
                server.shutdown()
                thread.join()

    def test_configuration_rejects_bad_inputs(self):
        with tempfile.TemporaryDirectory() as d:
            config = Path(d) / "config.toml"
            for value in ("", "[[sources]]\nname='x'\nurl='rtsp://example.invalid/a'",
                          "[[sources]]\nname='x'\nurl='http://example.invalid/'\nrotate=45",
                          "[[sources]]\nname='x'\nurl='http://example.invalid/'\n" * 5):
                config.write_text(value)
                with self.assertRaises(ValueError):
                    cm.load_config(config)

    def test_telegram_contract_and_cleanup(self):
        token = "123:fake_test"
        proxy = "socks5h://user:pass@proxy.example.invalid:1080"
        payload = jpeg()
        photo_paths = []
        def fake_curl(argv, **kwargs):
            self.assertNotIn(token, " ".join(argv))
            self.assertNotIn(proxy, " ".join(argv))
            self.assertIn("--disable", argv)
            config = kwargs["input"].decode()
            self.assertIn(token, config)
            self.assertIn(proxy, config)
            form = next(line for line in config.splitlines() if line.startswith("form ="))
            photo = Path(form.split("@", 1)[1].split(";")[0])
            self.assertEqual(photo.read_bytes(), payload)
            photo_paths.append(photo)
            return cm.subprocess.CompletedProcess(argv, 0, stdout=b'{"ok":true}', stderr=b"")
        with patch("camera_merge.subprocess.run", side_effect=fake_curl):
            cm.telegram_send(payload, (token, "-123", proxy))
        self.assertFalse(photo_paths[0].exists())

    @unittest.skipUnless(shutil.which("curl"), "curl not installed")
    def test_real_curl_socks5h_handshake(self):
        # The local fake proxy never connects to Telegram.
        received = []
        def exact(conn, n):
            data = b""
            while len(data) < n:
                part = conn.recv(n - len(data))
                if not part:
                    raise EOFError
                data += part
            return data
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            sock.settimeout(4)
            port = sock.getsockname()[1]
            def serve():
                try:
                    conn, _ = sock.accept()
                    with conn:
                        conn.settimeout(4)
                        version, n = exact(conn, 2)
                        methods = exact(conn, n)
                        received.extend([version, 2 in methods])
                        conn.sendall(b"\x05\x02")
                        version, n = exact(conn, 2)
                        user = exact(conn, n)
                        password = exact(conn, exact(conn, 1)[0])
                        received.extend([version, user, password])
                        conn.sendall(b"\x01\x00")
                        received.append(exact(conn, 4))
                        received.append(exact(conn, exact(conn, 1)[0]))
                        received.append(exact(conn, 2))
                        conn.sendall(b"\x05\x01\x00\x01" + b"\x00" * 6)
                except (OSError, EOFError):
                    pass
            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            try:
                with self.assertRaises(cm.TelegramError):
                    cm.telegram_send(jpeg(), ("123:fake", "-123",
                        f"socks5h://user:pass@127.0.0.1:{port}"))
            finally:
                thread.join(5)
        self.assertEqual(received, [5, True, 1, b"user", b"pass", b"\x05\x01\x00\x03",
                                   b"api.telegram.org", b"\x01\xbb"])

    def test_telegram_rejection_and_settings(self):
        with patch.dict(os.environ, {"CAMERA_MERGE_BOT_TOKEN": "123:fake",
                                     "CAMERA_MERGE_CHAT_ID": "-123",
                                     "CAMERA_MERGE_PROXY": "socks5h://proxy.example.invalid:1080"}):
            self.assertEqual(cm.telegram_settings()[1], "-123")
        result = cm.subprocess.CompletedProcess([], 0, stdout=b'{"ok":false,"error_code":401}', stderr=b"")
        with patch("camera_merge.subprocess.run", return_value=result):
            with self.assertRaisesRegex(RuntimeError, "401"):
                cm.telegram_send(jpeg(), ("123:fake", "-123", ""))


if __name__ == "__main__":
    unittest.main()
