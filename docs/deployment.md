# Running the engine every day (systemd)

Six systemd **user** units in `deploy/systemd/` keep the engine running on a Linux
machine: no root, no cron, and everything restarts by itself after a reboot.

| Unit | What it does | When |
|---|---|---|
| `risk-worker.service` | The worker. Schedules the daily run itself, catches up after downtime, executes "Run now" requests. | Always running, from boot |
| `risk-ui.service` | The dashboard on `http://127.0.0.1:8501` (localhost only). | Always running, from boot |
| `risk-daily.timer` → `risk-daily.service` | Backstop for the daily run: `risk-worker --once`. If the worker is up it exits at once (the worker handles it); if the worker is down it does the run itself. | 20:30 Asia/Kolkata |
| `risk-backup.timer` → `risk-backup.service` | `risk-backup create --verify`, then, only if that passed, `risk-backup prune --keep $RISK_BACKUP_KEEP`. | 02:30 Asia/Kolkata (± 15 min) |

Both timers are `Persistent=true`: if the machine was off at the scheduled time,
the job runs shortly after the next boot.

## Install

From the repository (any location; the script rewrites the paths):

    python3 -m venv .venv
    .venv/bin/pip install -e ".[yahoo,ui]"
    deploy/systemd/install.sh

The script checks the virtualenv, copies the units to `~/.config/systemd/user/`,
creates `~/.config/risk-engine/risk.env` from `deploy/systemd/risk.env.example`
(mode 600, never overwritten once it exists) and reloads systemd. Use
`--venv PATH` if the virtualenv lives elsewhere.

Edit `~/.config/risk-engine/risk.env`:

| Variable | Meaning |
|---|---|
| `RISK_DATA_DIR` | Required. Absolute path of the data directory, outside the repository. |
| `RISK_SOURCE` | `yahoo` or `synthetic` for a new data directory. |
| `RISK_BACKUP_DIR` | Where backups go. Put it on another disk. Default `$RISK_DATA_DIR/backups`. |
| `RISK_BACKUP_KEEP` | Backups to keep (default 14). |
| `RISK_UI_PORT` | Dashboard port (default 8501). |

Then start everything, now and at every boot:

    systemctl --user enable --now risk-worker.service risk-ui.service risk-daily.timer risk-backup.timer
    loginctl enable-linger "$USER"

`enable-linger` lets user units start at boot without anyone logging in.
`deploy/systemd/install.sh --enable` does both steps for you.

## Check on it

    systemctl --user status risk-worker risk-ui
    systemctl --user list-timers 'risk-*'
    journalctl --user -u risk-worker -f          # live log (also $RISK_DATA_DIR/logs/worker.jsonl)
    journalctl --user -u risk-backup --since today
    systemctl --user start risk-backup.service   # take a backup now
    risk-status                                  # runs, worker heartbeat, open findings

A failed daily backstop run or a failed backup shows as a `failed` unit in
`systemctl --user --failed`.

## Changing things

- **Schedule time.** The worker's schedule is a setting (default 20:00
  Asia/Kolkata), changed in the dashboard. Keep `risk-daily.timer` after it: before
  that time nothing is due, so the backstop does nothing. To move the timer:
  `systemctl --user edit risk-daily.timer` and add
  `[Timer]` / `OnCalendar=` (empty, to clear) / `OnCalendar=*-*-* 21:30:00 Asia/Kolkata`.
- **Backup time or retention.** The same with `risk-backup.timer`, or set
  `RISK_BACKUP_KEEP` in the env file.
- **No always-on worker.** Enable only the two timers. The daily backstop then does
  the scheduled run at 20:30, but "Run now" requests from the dashboard wait until
  the next timer run, so keeping the worker running is better.
- **Code updates.** After `git pull` and `pip install -e .`, run
  `systemctl --user restart risk-worker risk-ui`. A restart waits for the current
  run to finish for up to 5 minutes; a run that is cut off is requeued
  automatically when the worker starts again.

## Restore

    systemctl --user stop risk-worker risk-ui
    risk-backup --root /mnt/backup-disk/risk-engine list
    risk-backup verify /mnt/backup-disk/risk-engine/backup-20261208T210000Z
    risk-backup restore /mnt/backup-disk/risk-engine/backup-20261208T210000Z --target $HOME/risk-data-restored

Point `RISK_DATA_DIR` in the env file at the restored directory and start the units
again. Restore never writes into a non-empty directory, so the old data stays where
it was until you delete it.

## Remove

    systemctl --user disable --now risk-worker.service risk-ui.service risk-daily.timer risk-backup.timer
    rm ~/.config/systemd/user/risk-{worker,ui,daily,backup}.{service,timer} 2>/dev/null
    systemctl --user daemon-reload

The data directory, the backups and the env file are left alone.
