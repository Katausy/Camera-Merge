# Camera Merge v0.01

[English](README.md) · [История версий](CHANGELOG.md)

Небольшой сервис для объединения кадров с **1–4 камер** в единое JPEG-изображение. Разработан на базе рабочего прототипа для Raspberry Pi 4 с Klipper, Fluidd, Crowsnest и go2rtc. Может использоваться независимо от 3D-принтера.

## Возможности

- Параллельное получение кадров по запросу, без фонового опроса.
- Индивидуальные подписи, поворот и отражение изображений.
- Сохранение пропорций без растягивания и принудительного увеличения.
- Заглушка на месте недоступной камеры; остальные камеры продолжают работать.
- Получение JPEG через локальный HTTP-сервис или отправка непосредственно в Telegram.
- Отдельный SOCKS5-прокси для Telegram, не влияющий на запросы локальных камер.

| Камеры | Раскладка | Итоговый размер по умолчанию |
| --- | --- | --- |
| 1 | Один кадр | 1280 × 783 |
| 2 | Два кадра рядом | 2560 × 783 |
| 3 | Два сверху, один по центру снизу | 2560 × 1566 |
| 4 | 2 × 2 | 2560 × 1566 |

## Быстрый запуск

Для Debian 13 / Raspberry Pi OS на базе Debian 13 (Python 3.11+, Pillow 10+; curl нужен для автономного Telegram). На более старых ОС можно использовать Python virtual environment, инструкция в [README.md](README.md).

```bash
sudo apt install python3 python3-pil curl git
git clone https://github.com/Katausy/Camera-Merge.git
cd Camera-Merge
cp config.example.toml config.toml
nano config.toml
python3 camera_merge.py --config config.toml check
python3 camera_merge.py --config config.toml snapshot --output snapshot.jpg
python3 camera_merge.py --config config.toml serve
```

В [примере конфигурации](config.example.toml) замени URL на реальные. Источники должны возвращать одиночные JPEG-снимки, а не RTSP, MJPEG или HTML. Для RTSP-камер можно использовать go2rtc. Прямые HTTP-запросы с логином и паролем в URL пока не поддерживаются; используйте локальный шлюз.

`rotate` — угол поворота по часовой стрелке (0/90/180/270), затем применяются `flip_horizontal` и `flip_vertical`. Размеры панели и подписи, качество JPEG, порт и таймауты задаются в TOML. Для отключения подписи установи `header_height = 0`. Неудачные захваты не ставятся повторно в очередь, пока прежний захват не завершится. Таймаут ожидания формирования кадра не является жёстким ограничением всего процесса (например, DNS может задержать завершение рабочего потока).

## Установка сервиса

```bash
sudo bash install.sh
sudoedit /etc/camera-merge/config.toml
sudo /usr/bin/python3 /opt/camera-merge/camera_merge.py --config /etc/camera-merge/config.toml check
sudo systemctl enable --now camera-merge
systemctl status camera-merge --no-pager
journalctl -u camera-merge -n 25 --no-pager
```

Установщик не запускает сервис сам и не перезаписывает существующую установку. Используется непривилегированный динамический пользователь systemd. После изменения конфигурации перезапусти только Camera Merge. Удаление: `sudo bash uninstall.sh` (конфигурация сохраняется).

```bash
curl -fsS http://127.0.0.1:8091/health
curl -fsS http://127.0.0.1:8091/snapshot.jpg -o snapshot.jpg
```

`/health` проверяет только доступность процесса, не камер. В ответе `/snapshot.jpg` заголовок `X-Cameras-OK` содержит число успешных захватов; при полном отказе возвращается JPEG с заглушками. Сервис привязан к loopback, обрабатывает один запрос за раз и не имеет авторизации — не открывай его напрямую в интернет.

## Klipper и Moonraker Telegram Bot

Обычные камеры во Fluidd оставляем без изменений. В `telegram.conf` для получения объединённого JPEG:

```ini
[camera]
host: http://127.0.0.1:8080/?action=stream
type: mjpeg
host_snapshot: http://127.0.0.1:8091/snapshot.jpg
flip_vertically: false
flip_horizontally: false
```

Остальные настройки бота не меняются. Переворот задаётся внутри Camera Merge отдельно для каждой камеры. Совместимость настроек проверена по исходному коду Moonraker Telegram Bot v2.1.0, но реальная доставка в Telegram ещё не проверена. Объединённое видео и timelapse не реализованы.

## Автономная отправка в Telegram

Создай бота через BotFather, запусти диалог с ним или дай ему право отправлять сообщения в нужный чат. В переменных среды указываются токен и chat ID; отдельный SOCKS5-прокси опционален.

```bash
read -rsp 'Bot token: ' CAMERA_MERGE_BOT_TOKEN; echo
export CAMERA_MERGE_BOT_TOKEN
read -rp 'Chat ID: ' CAMERA_MERGE_CHAT_ID
export CAMERA_MERGE_CHAT_ID

# Удали эту переменную, если прокси не требуется.
export CAMERA_MERGE_PROXY='socks5h://proxy.example.invalid:1080'

python3 camera_merge.py --config config.toml send
unset CAMERA_MERGE_BOT_TOKEN CAMERA_MERGE_CHAT_ID CAMERA_MERGE_PROXY
```

Формат прокси с авторизацией: `socks5h://user:password@host:port`. Специальные символы в логине и пароле должны быть URL-кодированы. Реальный пароль лучше вводить через скрытый запрос, а не оставлять в истории команд. Токен и реквизиты прокси передаются curl через stdin. Для запуска по расписанию используй systemd timer или cron и защищённый файл переменных среды с правами 0600. CLI самостоятельно собирает новый кадр; запущенный HTTP-сервис ему не нужен. При отказе всех камер отправки не будет, код возврата 1. При частичном отказе отправляется изображение с заглушками. Telegram может дополнительно сжимать фото.

## Проверки

```bash
python3 -m unittest discover -s tests -v
bash -n install.sh uninstall.sh
```

Исходный двухкамерный прототип проверен на Raspberry Pi 4. Универсальная версия проверена локальными автоматическими тестами с эмуляцией камер и ответов Telegram, но ещё не на реальном оборудовании и Telegram. Проект не является системой аварийной защиты принтера.

MIT — см. [LICENSE](LICENSE).
