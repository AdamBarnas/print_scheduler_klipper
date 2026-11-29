# print_scheduler_klipper

Schedule Klipper prints to start at a set time, from the **Mainsail / Fluidd**
web interface (through Moonraker) or from the terminal.

- A **Moonraker component** holds the schedule. It keeps jobs across restarts
  and starts each print when it is due.
- **Klipper macros** (`SCHEDULE_PRINT`, `SCHEDULE_QUEUE`,
  `LIST_SCHEDULED_PRINTS`, `CANCEL_SCHEDULED_PRINT`,
  `CLEAR_SCHEDULED_PRINTS`) appear in the web UI's Macros panel with input
  fields. Status messages show up in the console.
- **Update Manager** integration lets you update it from the web UI like
  Klipper and Moonraker.
- The interactive `schedule_print.py` terminal script uses the same queue.

## Install

On the printer host (e.g. Raspberry Pi):

```bash
cd ~
git clone https://github.com/AdamBarnas/print_scheduler_klipper.git
cd print_scheduler_klipper
./install.sh
```

Then add this line to `printer.cfg` (above any `SAVE_CONFIG` block):

```ini
[include print_scheduler.cfg]
```

Restart the services with `sudo systemctl restart moonraker klipper`.

`install.sh` links the component into Moonraker and the macros into your
config folder. It also adds the following to `moonraker.conf`:

```ini
[print_scheduler]
start_window: 15     # minutes a late job may still start (printer busy, etc.)
# history_size: 20   # finished jobs kept in the list

[update_manager print_scheduler]
type: git_repo
path: ~/print_scheduler_klipper
origin: https://github.com/AdamBarnas/print_scheduler_klipper.git
primary_branch: main
managed_services: moonraker klipper
```

## Usage (Mainsail / Fluidd)

Use the Macros panel, or type into the console:

```
SCHEDULE_PRINT FILENAME=benchy.gcode TIME=07:30
SCHEDULE_PRINT FILENAME="parts/my part.gcode" TIME=+2h30m
SCHEDULE_PRINT FILENAME=benchy.gcode TIME=2026-12-24T06:00
LIST_SCHEDULED_PRINTS
CANCEL_SCHEDULED_PRINT ID=3
CANCEL_SCHEDULED_PRINT ALL=1
CLEAR_SCHEDULED_PRINTS
```

`FILENAME` is the path relative to the G-code root, as shown in the file
browser. Quote it if it contains spaces.

| `TIME` format       | Meaning                                       |
|---------------------|-----------------------------------------------|
| `07:30`             | next 07:30 (today, or tomorrow if passed)     |
| `+90m`, `+2h`, `+1h30m` | from now                                  |
| `2026-12-24T06:00`  | exact local date and time                     |

Times use the printer host's timezone.

### Scheduling from the file browser (job queue)

Mainsail and Fluidd don't let add-ons put entries in the file right-click
menu. Use Moonraker's job queue instead:

1. Right-click one or more G-code files, then **Add to Queue**. You can
   reorder them in the Queue panel.
2. Run `SCHEDULE_QUEUE TIME=07:30` from the Macros panel, the console or
   KlipperScreen's Macros menu.

At that time the scheduler starts the queue, and the first file prints. With
Moonraker's default `automatic_transition: False`, the queue then pauses
until you start the next job, so nothing prints onto a full bed.

### What happens at start time

- If Klipper is ready and idle, the print starts.
- If the printer is printing or busy, the scheduler retries every 10 seconds
  for up to `start_window` minutes. After that the job is marked **missed**.
  Overlapping jobs therefore run one after another.
- If Moonraker was offline and the window has passed, the job is marked
  missed instead of starting hours late.

> ⚠️ A scheduled print starts with nobody at the printer. Make sure the bed
> is clear and the right filament is loaded.

## Terminal script

```bash
python3 ~/print_scheduler_klipper/schedule_print.py
```

Browse to a folder and file, then enter a time in one of the formats above.
Set `MOONRAKER_URL` if Moonraker is not on `http://localhost:7125`.

## HTTP API

| Method | Endpoint                            | Params                               |
|--------|-------------------------------------|--------------------------------------|
| GET    | `/server/print_scheduler/list`      | –                                    |
| POST   | `/server/print_scheduler/schedule`  | `filename` or `queue=true`; `time` or `start_at` (epoch) |
| POST   | `/server/print_scheduler/cancel`    | `job_id` or `all=true`               |

Jobs are stored in `~/printer_data/print_scheduler.json`.
