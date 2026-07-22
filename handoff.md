# AC Balance App Handoff

## Current State

- Project: `C:\Users\user\Desktop\ac-balance-app`
- Local database: `D:\B108-ac-tracker\data\balance_history.sqlite3`
- Local URL: `http://127.0.0.1:8765`
- Storage mode: SQLite
- Poll interval: 5 minutes (`AC_POLL_SECONDS=300`)
- Current room: `AC_ROOM_ID=B108`
- Current gender/dorm selector: `AC_SEX=0` for Female Dorm

## Important Files

- `app.py`: local web server, dorm API poller, usage calculations, dashboard HTML, and HTTP API routes.
- `.env`: local runtime defaults loaded by `app.py`.
- `run_ac_balance_app.bat`: Windows startup runner. It also sets runtime environment variables and restarts the app if it exits.
- `docs/index.html`: static GitHub Pages dashboard that reads Supabase with the publishable key.
- `supabase_ac_balance_setup.sql`: Supabase table and RLS policy setup.
- `tests/test_app.py`: unit tests for parsing, usage calculations, config, local SQLite, Supabase REST, and dashboard expectations.

## How It Runs

The Windows startup launcher runs:

```text
C:\Users\user\Desktop\ac-balance-app\run_ac_balance_app.bat
```

That batch file loops forever and runs:

```text
python app.py
```

Logs are written to:

```text
C:\Users\user\Desktop\ac-balance-app\logs\app.log
```

## Change Room Or Gender

The dorm endpoint uses room ID plus sex selector:

```text
AC_ROOM_ID=B108
AC_SEX=0
```

Use `AC_SEX=0` for Female Dorm and `AC_SEX=1` for Male Dorm.

For the local Windows runner, update both:

```text
C:\Users\user\Desktop\ac-balance-app\.env
C:\Users\user\Desktop\ac-balance-app\run_ac_balance_app.bat
```

For Docker, update:

```text
C:\Users\user\Desktop\ac-balance-app\docker-compose.yml
```

For Railway, update the Railway Variables:

```text
AC_ROOM_ID=<room number>
AC_SEX=<0 female, 1 male>
```

For GitHub Pages / Supabase display, update these constants in `docs/index.html`:

```text
const ROOM_ID = 'B108';
const SEX = '0';
```

Restart after changing local config.

## Restart Locally

Find the process:

```powershell
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*app.py*' -or $_.CommandLine -like '*run_ac_balance_app.bat*' }
```

Stop the batch runner and Python child processes, then start:

```text
C:\Users\user\Desktop\ac-balance-app\run_ac_balance_app.bat
```

Check:

```text
http://127.0.0.1:8765/healthz
http://127.0.0.1:8765/api/status?graph_window=24h
```

`/api/status` should report `poll_seconds: 300` and `storage: sqlite`.

## Verification

Run tests from the project root:

```powershell
cd C:\Users\user\Desktop\ac-balance-app
python -m unittest discover -s tests -v
```

Expected result at handoff time:

```text
Ran 27 tests
OK
```

## Notes

- The school dorm endpoint only returns current balance. AC usage sessions are inferred from balance drops between samples.
- Top-ups are ignored as consumption.
- If changing to a different room/gender, avoid mixing histories. Use a new SQLite DB path or separate Supabase rows by `room_id` and `sex`.
- Static GitHub Pages can only read from Supabase. It cannot run the local Python collector.
