# Local A/C Balance Monitor

Tracks the TCU Jieren Campus Dormitory A/C balance for room B108 Female Dorm.

Run on Docker preferably on a laptop that runs 24/7 or a VM. Current data is
for my room. Ignore the Supabase and Railway files unless you specifically want
to revisit hosted deployment; Railway ran out of the free $5 credit.

For maintainer context, current runtime state, restart steps, and known
configuration details, read:

```text
C:\Users\user\Desktop\ac-balance-app\handoff.md
```

Open:

```text
http://127.0.0.1:8765
```

## Permanent hosting setup

Installed on this computer using the Windows Startup folder. Task Scheduler creation was denied by Windows permissions, so Startup-folder autostart is the reliable no-admin option.

Installed startup launcher:

```text
C:\Users\user\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup\ac_balance_monitor.vbs
```

That hidden launcher runs:

```text
C:\Users\user\Desktop\ac-balance-app\run_ac_balance_app.bat
```

`run_ac_balance_app.bat` loops forever. If `python app.py` exits or crashes, it waits 10 seconds and restarts it. This keeps the app hosted as long as the Windows user session is running.

Logs:

```text
C:\Users\user\Desktop\ac-balance-app\logs\app.log
```

Persistent database:

```text
D:\B108-ac-tracker\data\balance_history.sqlite3
```

## Change Room Or Gender

The dorm API uses these settings:

```text
AC_ROOM_ID=B108
AC_SEX=0
```

`AC_ROOM_ID` is the room number. `AC_SEX=0` is Female Dorm and `AC_SEX=1` is Male Dorm.

For the local Windows app, change both files below because the startup batch
file sets environment variables before running `app.py`:

```text
C:\Users\user\Desktop\ac-balance-app\.env
C:\Users\user\Desktop\ac-balance-app\run_ac_balance_app.bat
```

Then restart the app. The simplest restart is to stop the current `python app.py`
process and run:

```text
C:\Users\user\Desktop\ac-balance-app\run_ac_balance_app.bat
```

For Docker, change `AC_ROOM_ID` and `AC_SEX` in:

```text
C:\Users\user\Desktop\ac-balance-app\docker-compose.yml
```

For Railway, change the Railway Variables:

```text
AC_ROOM_ID=<room number>
AC_SEX=<0 female, 1 male>
```

For the static GitHub Pages / Supabase dashboard, change the JavaScript constants
in `docs/index.html`:

```text
const ROOM_ID = 'B108';
const SEX = '0';
```

If you change room or gender, consider using a new SQLite DB path or filtering by
room/gender in Supabase so histories from different rooms are not mixed.

## Dashboard features

- Current balance
- Used in 1 hour
- Used in 1 day
- Used in 1 week
- Total used in saved history
- Average interval per 0.5元 drop
- Average usage rate in 元/hour
- Balance history graph for the last 7 days
- Cumulative usage graph
- Inferred AC usage sessions: approximate start time, stop time, amount used, active/stopped state

Important: the dorm endpoint only exposes current balance. Start/stop sessions are inferred from balance drops between local polls. Exact AC on/off times are not available from the school endpoint.

## Manual run

Terminal:

```bash
cd /c/Users/user/Desktop/ac-balance-app
python app.py
```

Or double-click:

```text
C:\Users\user\Desktop\ac-balance-app\run_ac_balance_app.bat
```

## Reinstall / disable autostart

Install startup launcher again:

```text
C:\Users\user\Desktop\ac-balance-app\install_startup_forever.bat
```

Disable auto-start:

```text
C:\Users\user\Desktop\ac-balance-app\uninstall_startup_forever.bat
```

Stop the current Python server:

```bash
netstat -ano | grep ':8765'
MSYS2_ARG_CONV_EXCL='*' taskkill /PID <PID> /F
```

## GitHub Pages hosting

The static dashboard lives in `docs/index.html` and is ready for GitHub Pages.

GitHub Pages settings:

```text
Source: Deploy from a branch
Branch: main
Folder: /docs
```

Public URL after Pages finishes deploying:

```text
https://pearlyjam21.github.io/ac-balance-app/
```

The Pages dashboard reads live data from Supabase table `ac_balance` every 5 minutes. GitHub Pages is static only: it cannot run `app.py`. Keep the local Python collector running separately so new dorm balance samples continue to be written to Supabase.

The frontend uses the Supabase publishable key. That is unavoidable for a direct static GitHub Pages dashboard; never expose a privileged write/admin key in `docs/index.html`.

## Supabase storage option

Default storage is local SQLite:

```text
AC_STORAGE=sqlite
```

To store/read AC samples from Supabase:

1. Run this SQL in Supabase Dashboard -> SQL Editor:

```text
C:\Users\user\Desktop\ac-balance-app\supabase_ac_balance_setup.sql
```

2. Copy `.env.example` to `.env` and set:

```text
AC_STORAGE=supabase
AC_SUPABASE_URL=https://your-project.supabase.co
AC_SUPABASE_KEY=your-service-role-or-publishable-key
AC_SUPABASE_TABLE=ac_balance
```

Use a service-role key for the local backend if possible. It stays in `.env`, which is gitignored. The publishable key can read the existing `ac_balance` table, but INSERT needs the RLS insert policy in `supabase_ac_balance_setup.sql`; otherwise syncing/polling will fail with `new row violates row-level security policy`.

3. Optional: upload existing local SQLite history after the table exists:

```bash
cd /c/Users/user/Desktop/ac-balance-app
python app.py --sync-sqlite-to-supabase
```

4. Restart the app.

## Railway deployment

Railway should deploy the Python collector/backend from the repo root, not the static `docs/` site. The repo includes `railway.json` to force Dockerfile deployment.

Set these Railway Variables:

```text
AC_STORAGE=supabase
AC_SUPABASE_URL=https://ymqtnmwoejsgdvamjivf.supabase.co
AC_SUPABASE_KEY=<your Supabase publishable key or service-role key>
AC_SUPABASE_TABLE=ac_balance
AC_ROOM_ID=B108
AC_SEX=0
AC_POLL_SECONDS=300
```

Do not set `AC_PORT` on Railway. Railway injects `PORT`; the app now prefers Railway's `PORT` automatically and binds to `0.0.0.0`.

If Railway shows no data, check `/healthz` on the Railway URL. It should report `"storage":"supabase"` and `"supabase_configured":true`. Railway deployments default to Supabase because Railway's local filesystem is ephemeral; an explicit `AC_STORAGE=sqlite` will create an empty disposable database inside the container.

If the Railway deploy fails during startup with `Supabase storage requires AC_SUPABASE_URL and AC_SUPABASE_KEY`, set the Supabase variables above. If writes fail with `new row violates row-level security policy`, run `supabase_ac_balance_setup.sql` in Supabase SQL Editor or use a server-side service-role key in Railway Variables.

## Docker option

Docker files are included. If Docker Desktop is running:

```bash
cd /c/Users/user/Desktop/ac-balance-app
docker compose up -d --build
```

The container uses:

```text
restart: unless-stopped
```

and stores the DB through the bind mount:

```text
./data:/app/data
```

## Behavior

- Polls `http://203.72.75.10:808/Dormitory/GetRoomInfoByID?ID=B108&SEX=0`
- Saves samples every 5 minutes
- Shows current balance immediately after the first successful poll
- Shows historical usage only when enough local history exists
- If the balance increases because of a top-up, usage is treated as top-up and not counted as consumption

No external Python packages are required for the non-Docker version.
