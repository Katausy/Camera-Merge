#!/usr/bin/env python3
"""Camera Merge: on-demand JPEG composition and optional Telegram delivery."""
import argparse
import io
import json
import logging
import os
import re
import subprocess
import tempfile
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

from PIL import Image, ImageDraw, ImageFont

VERSION = "0.01"
LOG = logging.getLogger("camera-merge")
MAX_INPUT = 8 * 1024 * 1024
MAX_PIXELS = 10_000_000
Image.MAX_IMAGE_PIXELS = MAX_PIXELS


@dataclass(frozen=True)
class Source:
    name: str
    url: str
    rotate: int = 0
    flip_horizontal: bool = False
    flip_vertical: bool = False


@dataclass(frozen=True)
class Config:
    sources: tuple[Source, ...]
    panel_width: int = 1280
    panel_height: int = 751
    header_height: int = 32
    jpeg_quality: int = 88
    socket_timeout: float = 2.5
    deadline: float = 3.0
    port: int = 8091

    @property
    def size(self):
        n = len(self.sources)
        return (self.panel_width * (1 if n == 1 else 2),
                (self.panel_height + self.header_height) * (1 if n <= 2 else 2))


class ConfigError(ValueError):
    """Safe configuration validation message."""


def bounded(value, lo, hi, name, integer=False):
    if (type(value) not in ((int,) if integer else (int, float))
            or not lo <= value <= hi):
        raise ConfigError(f"{name} must be between {lo} and {hi}")
    return value


def load_config(path):
    with open(path, "rb") as f:
        data = tomllib.load(f)
    if set(data) - {"output", "server", "capture", "sources"}:
        raise ConfigError("unknown configuration section")
    sources = data.get("sources", [])
    if not isinstance(sources, list) or not 1 <= len(sources) <= 4:
        raise ConfigError("configure 1 to 4 sources")
    result = []
    for item in sources:
        if set(item) - {"name", "url", "rotate", "flip_horizontal", "flip_vertical"}:
            raise ConfigError("unknown source setting")
        name, url = item.get("name"), item.get("url")
        if not isinstance(name, str) or not 1 <= len(name) <= 32 or not name.isprintable():
            raise ConfigError("source name must be 1–32 printable characters")
        if not isinstance(url, str):
            raise ConfigError("source URL required")
        p = urlsplit(url)
        if p.scheme not in ("http", "https") or not p.hostname or p.username is not None:
            raise ConfigError("source must be an HTTP(S) JPEG URL without userinfo")
        rotate = item.get("rotate", 0)
        if type(rotate) is not int or rotate not in (0, 90, 180, 270):
            raise ConfigError("rotate must be 0, 90, 180 or 270")
        flips = tuple(item.get(k, False) for k in ("flip_horizontal", "flip_vertical"))
        if any(type(x) is not bool for x in flips):
            raise ConfigError("flip settings must be boolean")
        result.append(Source(name, url, rotate, *flips))
    output, server, capture = (data.get(x, {}) for x in ("output", "server", "capture"))
    for section, allowed in ((output, {"panel_width", "panel_height", "header_height", "jpeg_quality"}),
                             (server, {"port"}), (capture, {"socket_timeout", "deadline"})):
        if set(section) - allowed:
            raise ConfigError("unknown configuration setting")
    return Config(tuple(result),
                  bounded(output.get("panel_width", 1280), 160, 1920, "panel_width", True),
                  bounded(output.get("panel_height", 751), 120, 1080, "panel_height", True),
                  bounded(output.get("header_height", 32), 0, 100, "header_height", True),
                  bounded(output.get("jpeg_quality", 88), 40, 95, "jpeg_quality", True),
                  bounded(capture.get("socket_timeout", 2.5), 0.1, 30, "socket_timeout"),
                  bounded(capture.get("deadline", 3.0), 0.1, 30, "deadline"),
                  bounded(server.get("port", 8091), 1024, 65535, "port", True))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def capture(source, config):
    started = time.monotonic()
    try:
        # Camera traffic never uses environment proxies or HTTP redirects.
        opener = build_opener(ProxyHandler({}), NoRedirect())
        with opener.open(source.url, timeout=config.socket_timeout) as response:
            if response.status != 200:
                raise ValueError("unexpected HTTP status")
            chunks, length = [], 0
            while True:
                if time.monotonic() - started > config.deadline:
                    raise TimeoutError("capture deadline")
                chunk = response.read1(min(65536, MAX_INPUT + 1 - length))
                if not chunk:
                    break
                chunks.append(chunk)
                length += len(chunk)
                if length > MAX_INPUT:
                    raise ValueError("input too large")
            data = b"".join(chunks)
        if not data or len(data) > MAX_INPUT:
            raise ValueError("invalid input size")
        with Image.open(io.BytesIO(data)) as original:
            if original.format != "JPEG" or original.width * original.height > MAX_PIXELS:
                raise ValueError("invalid JPEG or pixel count")
            size = original.size
            image = original.convert("RGB")
        if source.rotate:
            image = image.rotate(-source.rotate, expand=True)
        if source.flip_horizontal:
            image = image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        if source.flip_vertical:
            image = image.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        image.thumbnail((config.panel_width, config.panel_height), Image.Resampling.LANCZOS)
        LOG.info("camera=%s status=ok source=%sx%s bytes=%d elapsed=%.3fs",
                 source.name, *size, len(data), time.monotonic() - started)
        return image, None
    except Exception as exc:
        # Exception messages can contain source URLs or credentials.
        LOG.warning("camera=%s status=failed error=%s", source.name, type(exc).__name__)
        return None, "NO SIGNAL"


class Compositor:
    """One composition at a time; at most one unfinished capture per source."""
    def __init__(self, config):
        self.config = config
        self.pool = ThreadPoolExecutor(max_workers=len(config.sources), thread_name_prefix="capture")
        self.inflight = {}
        try:
            self.font = ImageFont.truetype("DejaVuSans.ttf", 20)
        except OSError:
            self.font = ImageFont.load_default()

    def close(self):
        self.pool.shutdown(wait=False, cancel_futures=True)

    def compose(self):
        cfg = self.config
        started = time.monotonic()
        pending, results = {}, {}
        for i, source in enumerate(cfg.sources):
            old = self.inflight.get(i)
            if old is not None and not old.done():
                results[i] = (None, "CAMERA BUSY")
                LOG.warning("camera=%s status=busy", source.name)
                continue
            future = self.pool.submit(capture, source, cfg)
            self.inflight[i] = pending[i] = future
        if pending:
            done, _ = wait(pending.values(), timeout=max(0, cfg.deadline - (time.monotonic() - started)))
            for i, future in pending.items():
                if future in done:
                    results[i] = future.result()
                    self.inflight.pop(i, None)
                else:
                    results[i] = (None, "TIMEOUT")
                    LOG.warning("camera=%s status=deadline", cfg.sources[i].name)
        w, h, header = cfg.panel_width, cfg.panel_height, cfg.header_height
        healthy = 0
        with Image.new("RGB", cfg.size, (18, 22, 27)) as canvas:
            draw = ImageDraw.Draw(canvas)
            for i, source in enumerate(cfg.sources):
                x = w // 2 if len(cfg.sources) == 3 and i == 2 else (i % 2) * w
                y = (i // 2) * (h + header)
                image, error = results[i]
                if header:
                    draw.rectangle((x, y, x + w - 1, y + header - 1), fill=(7, 11, 16))
                    # Clip labels within their own panel.
                    with Image.new("RGB", (w, header), (7, 11, 16)) as label:
                        ImageDraw.Draw(label).text((8, 2), source.name, font=self.font, fill="white")
                        canvas.paste(label, (x, y))
                if image is not None:
                    canvas.paste(image, (x + (w - image.width) // 2,
                                         y + header + (h - image.height) // 2))
                    healthy += 1
                    image.close()
                else:
                    draw.text((x + w // 2, y + header + h // 2), error,
                              font=self.font, fill=(245, 180, 95), anchor="mm")
            out = io.BytesIO()
            canvas.save(out, format="JPEG", quality=cfg.jpeg_quality, subsampling=2)
        payload = out.getvalue()
        LOG.info("snapshot version=%s cameras=%d/%d size=%sx%s bytes=%d elapsed=%.3fs",
                 VERSION, healthy, len(cfg.sources), *cfg.size, len(payload),
                 time.monotonic() - started)
        return payload, healthy


class Server(HTTPServer):
    allow_reuse_address = True

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(8)
        return sock, address


def handler_for(compositor):
    class Handler(BaseHTTPRequestHandler):
        server_version = "CameraMerge/" + VERSION

        def log_message(self, fmt, *args):
            # Do not log request URLs or user-controlled headers.
            pass

        def do_GET(self):
            path = urlsplit(self.path).path
            if path not in ("/health", "/snapshot.jpg"):
                self.send_error(404)
                return
            try:
                if path == "/health":
                    data, kind = f"Camera Merge {VERSION}\n".encode(), "text/plain"
                else:
                    data, healthy = compositor.compose()
                    kind = "image/jpeg"
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                if path == "/snapshot.jpg":
                    self.send_header("X-Cameras-OK", str(healthy))
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                LOG.warning("client closed connection")
            except Exception:
                LOG.error("request failed")
                try:
                    self.send_error(500)
                except OSError:
                    pass
    return Handler


def curl_quote(value):
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("invalid control character in curl configuration")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


class TelegramError(RuntimeError):
    """Safe diagnostic without credentials or network response body."""


def telegram_settings():
    token = os.environ.get("CAMERA_MERGE_BOT_TOKEN", "")
    chat = os.environ.get("CAMERA_MERGE_CHAT_ID", "")
    proxy = os.environ.get("CAMERA_MERGE_PROXY", "")
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise ConfigError("set CAMERA_MERGE_BOT_TOKEN")
    if not re.fullmatch(r"-?[0-9]+|@[A-Za-z0-9_]+", chat):
        raise ConfigError("set CAMERA_MERGE_CHAT_ID")
    if proxy:
        p = urlsplit(proxy)
        if p.scheme not in ("socks5", "socks5h") or not p.hostname or not p.port:
            raise ConfigError("proxy must be a socks5:// or socks5h:// URL with port")
    return token, chat, proxy


def telegram_send(payload, settings):
    token, chat, proxy = settings
    with Image.open(io.BytesIO(payload)) as image:
        w, h = image.size
    if len(payload) > 10_000_000 or w + h > 10_000 or max(w, h) > 20 * min(w, h):
        raise TelegramError("photo exceeds Telegram sendPhoto limits; reduce panel dimensions or JPEG quality")
    # The token and proxy credentials are passed through stdin, not argv.
    # curl's default configuration and environment proxy selection are disabled.
    with tempfile.TemporaryDirectory(prefix="camera-merge-") as directory:
        photo = Path(directory) / "snapshot.jpg"
        photo.write_bytes(payload)
        options = {
            "url": f"https://api.telegram.org/bot{token}/sendPhoto",
            "proxy": proxy, "noproxy": "", "form-string": f"chat_id={chat}",
            "form": f"photo=@{photo};type=image/jpeg",
        }
        stdin = "\n".join(f"{key} = {curl_quote(val)}" for key, val in options.items()) + "\n"
        env = {k: v for k, v in os.environ.items() if not k.startswith("CAMERA_MERGE_")}
        proc = subprocess.run(
            ["curl", "--disable", "--silent", "--connect-timeout", "10",
             "--max-time", "40", "--config", "-"],
            input=stdin.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=45, env=env, check=False)
        if proc.returncode:
            raise TelegramError(f"Telegram curl exit={proc.returncode}")
        try:
            response = json.loads(proc.stdout)
        except (ValueError, UnicodeError):
            raise TelegramError("Telegram returned invalid JSON") from None
        if not isinstance(response, dict) or response.get("ok") is not True:
            code = response.get("error_code") if isinstance(response, dict) else None
            raise TelegramError(f"Telegram API rejected photo (code={code if type(code) is int else 'unknown'})")
    LOG.info("telegram status=sent")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("--config", default="config.toml")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve")
    sub.add_parser("check")
    snap = sub.add_parser("snapshot")
    snap.add_argument("--output", required=True, type=Path)
    sub.add_parser("send")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        cfg = load_config(args.config)
        if args.command == "check":
            LOG.info("configuration OK sources=%d size=%sx%s", len(cfg.sources), *cfg.size)
            return 0
        settings = telegram_settings() if args.command == "send" else None
        compositor = Compositor(cfg)
        try:
            if args.command == "serve":
                with Server(("127.0.0.1", cfg.port), handler_for(compositor)) as server:
                    LOG.info("Camera Merge %s listening on 127.0.0.1:%d", VERSION, cfg.port)
                    server.serve_forever()
            else:
                payload, healthy = compositor.compose()
                if not healthy:
                    LOG.error("no healthy cameras")
                    return 1
                if args.command == "snapshot":
                    args.output.write_bytes(payload)
                else:
                    telegram_send(payload, settings)
            return 0
        finally:
            compositor.close()
    except TelegramError as exc:
        LOG.error("%s", exc)
        return 1
    except ConfigError as exc:
        LOG.error("configuration: %s", exc)
        return 1
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        # Avoid dumping configuration values, tokens or URLs.
        LOG.error("operation failed (%s)", type(exc).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
