# Camera Merge v0.01

[Русская документация](README.ru.md) · [Changelog](CHANGELOG.md)

A small, on-demand JPEG compositor for **1–4 cameras**. Originally developed for a Raspberry Pi 4 running Klipper, Fluidd, Crowsnest and go2rtc. It can also be used independently for any trusted HTTP(S) JPEG snapshot sources.

- Fetches sources concurrently, only when requested.
- Preserves aspect ratios, with independent rotation, mirroring and labels.
- Keeps healthy cameras visible if another source fails.
- Provides a local HTTP snapshot endpoint or sends a photo directly to Telegram.
- Supports a dedicated SOCKS5 proxy for Telegram, independently from camera traffic.
- No video recording, timelapse, database, continuous polling or custom web UI.

## Layout

| Cameras | Arrangement | Default JPEG size |
| --- | --- | --- |
| 1 | Single panel | 1280 × 783 |
| 2 | Side by side | 2560 × 783 |
| 3 | Two above, one centered below | 2560 × 1566 |
| 4 | 2 × 2 | 2560 × 1566 |

Each panel has a 1280 × 751 image area and a 32-pixel label. Smaller source images are not upscaled. All sizes and JPEG quality are configurable within reasonable limits.

## Quick start (Debian 13 / Raspberry Pi OS based on Debian 13)

Requires Python 3.11+, Pillow 10+, and curl for standalone Telegram delivery. Debian 13 ships a suitable Pillow version. On older distributions, use the virtual environment method below if the system Pillow is older.

```bash
sudo apt install python3 python3-pil curl git
git clone https://github.com/Katausy/Camera-Merge.git
cd Camera-Merge
cp config.example.toml config.toml
# Edit config.toml to enter your own camera snapshot URLs.
python3 camera_merge.py --config config.toml check
python3 camera_merge.py --config config.toml snapshot --output snapshot.jpg
python3 camera_merge.py --config config.toml serve
```

Open another terminal:

```bash
curl -fsS http://127.0.0.1:8091/health
curl -fsS http://127.0.0.1:8091/snapshot.jpg -o snapshot.jpg
```

Alternative installation for the standalone CLI, including on other operating systems with Python and curl:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python camera_merge.py --config config.toml snapshot --output snapshot.jpg
```

## Configuration

Edit a copy of [config.example.toml](config.example.toml). The sample sources are placeholders and must be replaced with actual snapshot endpoints.

```toml
[server]
port = 8091

[output]
panel_width = 1280
panel_height = 751
header_height = 32
jpeg_quality = 88

[capture]
socket_timeout = 2.5
deadline = 3.0

[[sources]]
name = "Overview"
url = "http://127.0.0.1:1984/api/frame.jpeg?src=ip_camera&width=1280"
rotate = 0

[[sources]]
name = "Nozzle"
url = "http://127.0.0.1:8080/?action=snapshot"
rotate = 180
flip_horizontal = false
flip_vertical = false
```

- Sources must return a **single JPEG**, not an RTSP stream, MJPEG stream or HTML player.
- Rotation is clockwise (0, 90, 180 or 270 degrees), followed by horizontal and vertical mirroring.
- Set `header_height = 0` to remove labels.
- The capture deadline bounds the composition's wait for cameras; JPEG assembly adds a small amount of time. Socket timeouts are per blocking operation, not a hard process watchdog. Slow requests may briefly keep a worker busy, including after the composition has returned; no new capture for that source is queued until the old worker finishes.
- HTTP redirects and environment proxies are disabled for camera fetches. Input is limited to 8 MiB and 10 million pixels per camera.
- A failed source occupies its panel with a placeholder (NO SIGNAL, TIMEOUT or CAMERA BUSY).
- Direct JPEG endpoints that require URL userinfo authentication are not supported in this initial version. Use a trusted local camera gateway, such as go2rtc, instead. Protect any configured URLs containing access keys.

## Systemd service (Debian / Raspberry Pi OS)

Install system packages as above. The installer refuses to overwrite an existing Camera Merge installation, including the original prototype. It runs only with system Python, not the optional virtual environment.

```bash
sudo bash install.sh
sudoedit /etc/camera-merge/config.toml
sudo /usr/bin/python3 /opt/camera-merge/camera_merge.py --config /etc/camera-merge/config.toml check
sudo systemctl enable --now camera-merge
systemctl status camera-merge --no-pager
journalctl -u camera-merge -n 25 --no-pager
```

The service uses a dynamic unprivileged user, systemd credentials for the root-owned config, and binds only to loopback. The installer does not start or enable it automatically. After configuration edits, restart only `camera-merge`.

Uninstall: `sudo bash uninstall.sh` (preserves the configuration). If you already run the original private prototype, do not overwrite it; test this version side by side using another port and a local config first.

### HTTP API

| Endpoint | Result |
| --- | --- |
| GET /health | 200, process health only; does not contact cameras |
| GET /snapshot.jpg | 200 JPEG, including partial or all-failed placeholders |
| Other paths | 404 |

The JPEG response has an `X-Cameras-OK` header and `Cache-Control: no-store`. The built-in server handles one request at a time; it is intended for local, low-frequency consumers. **No authentication is provided by this endpoint. Do not expose it directly to the internet.**

## Klipper / Fluidd / Moonraker Telegram Bot

Keep original camera streams in Fluidd unchanged. Camera Merge consumes their JPEG snapshot endpoints.

For Moonraker Telegram Bot (verified against its v2.1.0 configuration/source; end-to-end Telegram delivery pending), use the existing USB stream for video and the merged JPEG for snapshots:

```ini
[camera]
host: http://127.0.0.1:8080/?action=stream
type: mjpeg
host_snapshot: http://127.0.0.1:8091/snapshot.jpg
flip_vertically: false
flip_horizontally: false
```

Keep your other required bot settings unchanged. Apply flips per source in Camera Merge; the bot's global flips would otherwise also affect the entire merged image. The merged endpoint does not provide video or timelapse. The existing bot manages Telegram credentials and delivery in this mode.

## Standalone Telegram delivery

Use your own Telegram bot token (BotFather) and chat ID. Start a conversation with your bot or grant it the necessary permission in the target chat. The CLI captures a fresh composite itself; no running service is required.

```bash
read -rsp 'Bot token: ' CAMERA_MERGE_BOT_TOKEN; echo
export CAMERA_MERGE_BOT_TOKEN
read -rp 'Chat ID: ' CAMERA_MERGE_CHAT_ID
export CAMERA_MERGE_CHAT_ID

# Optional: remote DNS via SOCKS5. Omit for direct connection.
export CAMERA_MERGE_PROXY='socks5h://proxy.example.invalid:1080'
# For authenticated proxy, use socks5h://user:password@host:port
# URI-encode special characters in credentials.

python3 camera_merge.py --config config.toml send
unset CAMERA_MERGE_BOT_TOKEN CAMERA_MERGE_CHAT_ID CAMERA_MERGE_PROXY
```

For unattended operation, use a protected environment file (mode 0600) with a systemd timer or a cron wrapper. Do not commit credentials; if you use authenticated proxies, enter their URL via a hidden read prompt rather than putting the password in shell history. The sender passes the token and proxy URL to curl over stdin, disables curl's default config and checks Telegram's JSON response. No retry is performed automatically (to avoid duplicate photos). Partial success sends a composite with placeholders; all cameras failed means CLI exit 1 and no image sent. Telegram may recompress JPEGs.

More: [Telegram sendPhoto API](https://core.telegram.org/bots/api#sendphoto), [curl SOCKS5 options](https://curl.se/docs/manpage.html#--socks5-hostname).

## Tests and limitations

```bash
python3 -m unittest discover -s tests -v
bash -n install.sh uninstall.sh
```

Tests use synthetic JPEGs, local HTTP mock cameras and mocked Telegram subprocess responses, with no external credentials. The original two-camera prototype was tested on a Raspberry Pi 4; the generic public version has local automated tests, not yet hardware or real Telegram end-to-end validation. There is no automatic RTSP decoding: use a local JPEG gateway if your camera outputs only RTSP. This is a monitoring aid, not a print safety system.

## License

MIT. See [LICENSE](LICENSE).
