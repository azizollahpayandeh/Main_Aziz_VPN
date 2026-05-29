AzizVPN Telegram Bot - 3X-UI v3

LOCAL WINDOWS RUN:
1) Put files in your bot folder.
2) Copy .env.example to .env and fill secrets.
3) Open PowerShell in this folder.
4) Run:
   py -m venv venv
   .\venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   python main.py

If Activate.ps1 is blocked:
   Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
   .\venv\Scripts\Activate.ps1

RAILWAY:
1) Push this folder to a private GitHub repo.
2) Railway -> New Project -> Deploy from GitHub.
3) Add PostgreSQL service.
4) Add variables from .env.example. Set DATABASE_URL from Railway PostgreSQL variables.
5) Railway will run Procfile: worker: python main.py

SECURITY:
- Revoke old Telegram Bot Token and 3X-UI API Token that were shared in chat.
- Put real secrets only in .env locally or Railway Variables.
