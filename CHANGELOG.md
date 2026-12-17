# Changelog

## v0.01 — 2026-12-17

Initial public version, based on the working two-camera Raspberry Pi prototype.

- 1–4 independently configured HTTP(S) JPEG sources and adaptive panel layout.
- Concurrent on-demand capture, individual transforms, labels and failure placeholders.
- Local HTTP service and standalone snapshot / Telegram CLI.
- Optional SOCKS5 or SOCKS5h proxy for Telegram only.
- TOML configuration, systemd installation and uninstall scripts, English and Russian guides.
- Local automated tests for layouts, transformations, camera failures, timeout handling,
  HTTP endpoints and Telegram request construction / response handling.
- Real-world validation of the original two-source prototype completed; generic release
  and live Telegram delivery still pending hardware validation.
