# Main_Aziz_VPN

Telegram bot for AzizVPN — integrates with **3X-UI** for VPN subscription management, wallet payments, and admin tools.

## Requirements

- Python 3.10+
- Telegram Bot Token
- 3X-UI panel with API access

## Local setup (Windows)

1. Clone the repository and open a terminal in the project folder.
2. Copy `.env.example` to `.env` and fill in your values (never commit `.env`).
3. Create and activate a virtual environment:

```powershell
py -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
python main.py
```

If `Activate.ps1` is blocked:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\venv\Scripts\Activate.ps1
```

## Deploy on Railway

1. Connect this repo to Railway (New Project → Deploy from GitHub).
2. Add a PostgreSQL service.
3. Set environment variables from `.env.example`. Use Railway’s `DATABASE_URL` for PostgreSQL.
4. The `Procfile` runs: `worker: python main.py`

## Environment variables

See [`.env.example`](.env.example) for all supported options (bot token, 3X-UI URL/token, payment card info, wallet limits, etc.).

## Security

- Keep real tokens only in `.env` (local) or Railway Variables (production).
- Rotate any token that was ever shared in chat or committed by mistake.
