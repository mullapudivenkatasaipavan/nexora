# CSP Collaboration Portal v4 (Encryption + Real-time)

- 🔐 **Server-side encryption** for messages (`body_enc`) and files (encrypted bytes on disk).
- ⚡ **Real-time chat** (Flask-SocketIO + eventlet).
- 🔔 **Live notifications** for approvals (users, memberships, groups, files).

## Run (SQLite by default)
```bash
python -m venv venv
# Windows:
venv\Scripts\activate
# macOS/Linux:
# source venv/bin/activate
pip install -r requirements.txt
python run.py
```
Open http://127.0.0.1:5000

Default CSP: `csp@example.com` / `Csp@12345`

## Keep your existing DB
Just copy your old `app.db` into this folder before running `python run.py`.  
The app will auto-migrate SQLite to add columns if missing:
- `users.status`
- `messages.group_id`
- `messages.file_id`
- `messages.body_enc`

## MySQL
Set `DATABASE_URL` like `mysql+pymysql://user:pass@host:3306/dbname`.  
For existing DBs, add the columns above manually.

## Security Notes
- The secret key is stored in `secret.key` (auto-created). Keep it safe.
- Rotating `secret.key` will make old encrypted data unreadable.
