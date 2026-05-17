# Lock Touch

Lock Touch is a Windows desktop utility that lets you control a PC from Telegram or a mobile web page.

It can:

- lock keyboard and mouse input
- unlock the PC remotely
- keep the display awake without fake mouse movement
- pair each installation with its own unique computer token
- expose a phone-friendly local control page
- send startup and control actions through a Telegram bot

## Highlights

- Windows input lock with `BlockInput`
- sleep prevention with `SetThreadExecutionState`
- Telegram pairing with unique computer token
- local Phone UI + WebSocket control
- tray menu with token and connection info
- emergency unlock with `Ctrl+S`
- per-install unique ports and config
- packaged `exe` build for end users

## Best Use Cases

- demo devices
- front desk or counter PCs
- temporary anti-mistouch protection
- kiosk-like desktop control
- keeping a machine visible on the desktop while blocking local input

## Built Files

Main desktop app:

```text
dist\LockTouch.exe
```

## User Install Flow

The end user only needs to run:

```text
dist\LockTouch.exe
```

On first launch, Lock Touch automatically:

- creates `data\config.json`
- creates `logs\lock_touch.log`
- creates `logs\power.log`
- creates `data\ip_access.log`
- generates a unique machine-bound computer token
- generates a unique install id
- assigns unique local ports
- prepares Telegram bot pairing
- prepares Windows firewall rules for local access

## Pairing With Telegram

1. Open the bot: [https://t.me/Unlock_touch_bot](https://t.me/Unlock_touch_bot)
2. Press `Enter PC Token`
3. Send the computer token shown by Lock Touch
4. After pairing, use the bot buttons to control the PC

Bot controls include:

- unlock computer
- lock input and keep display on
- keep display awake only
- show current status

## Phone UI

After launch, the app shows:

- `Computer Token`
- `Install ID`
- `Phone UI URL`
- `WebSocket URL`
- bot link

Open the Phone UI URL on a phone in the same network to control the PC from the mobile page.

## Local Development

Requirements:

- Windows 10 or Windows 11
- Python 3.14 or compatible interpreter
- Administrator privileges

Install:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Run:

```powershell
.\.venv\Scripts\python.exe .\server\main.py
```

## Configuration

Config path:

```text
data\config.json
```

Example:

```json
{
  "token": "machine specific token",
  "machine_id": "machine binding hash",
  "install_id": "install specific id",
  "port_config_version": 1,
  "allowed_devices": [],
  "auto_lock_seconds": 15,
  "lock_on_startup": false,
  "startup_lock_delay_seconds": 15,
  "host": "0.0.0.0",
  "websocket_port": 28322,
  "web_port": 28321,
  "auto_approve_first_device": true,
  "telegram_bot_token": "configured bot token",
  "telegram_allowed_chat_ids": [],
  "prevent_sleep_when_unlocked": true,
  "lock_when_phone_disconnect": true,
  "disconnect_timeout": 300
}
```

## Packaging

Build the main app:

```powershell
pyinstaller --noconfirm --clean --onefile --noconsole --name LockTouch --uac-admin --icon .\assets\locktouch.ico --add-data "web;web" --add-data "assets;assets" --hidden-import websockets --hidden-import pystray --hidden-import PIL .\server\main.py
```

## Project Structure

```text
server/
  main.py
  security.py
  websocket_server.py
  telegram_bot.py
  input_control.py
  power_manager.py

web/
  index.html
  style.css
  app.js

assets/
dist/
data/
logs/
requirements.txt
README.md
```

## Safety Notes

- Run as Administrator for full input control support.
- Test emergency unlock before daily use.
- Do not deploy on a machine unless you can physically access it during setup.

## License

Choose and add your preferred license before publishing publicly.
