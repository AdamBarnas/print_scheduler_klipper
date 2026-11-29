# Print Scheduler - Moonraker component
#
# Schedules G-code files from the "gcodes" root to start printing at a given
# wall-clock time. Jobs are persisted to disk, survive restarts, and can be
# managed from the Mainsail / Fluidd console via Klipper macros
# (see klipper/print_scheduler.cfg) or through the HTTP / JSON-RPC API:
#
#   GET  /server/print_scheduler/list
#   POST /server/print_scheduler/schedule   filename=<path> time=<spec>
#   POST /server/print_scheduler/schedule   queue=true time=<spec>
#   POST /server/print_scheduler/cancel     job_id=<id> | all=true
#
# A "queue" job starts Moonraker's job queue (files added with Mainsail's
# right-click "Add to Queue") at the scheduled time.
#
# Install by linking this file into moonraker/moonraker/components/ and adding
# a [print_scheduler] section to moonraker.conf.
#
# Copyright (C) 2026 Adam Barnas
# This file may be distributed under the terms of the MIT license.

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

try:  # Moonraker >= 2023
    from ..common import RequestType

    _GET = RequestType.GET
    _POST = RequestType.POST
except ImportError:  # older Moonraker
    _GET = ["GET"]
    _POST = ["POST"]

CHECK_INTERVAL = 10.0  # seconds between due-job checks
IDLE_PRINT_STATES = ("standby", "complete", "cancelled", "error")
PREFIX = "print_scheduler"


class SchedulerError(Exception):
    pass


def parse_time_spec(spec: str, now: Optional[datetime] = None) -> datetime:
    """Turn a user time spec into a local datetime.

    Accepted forms (no spaces needed, so they work as Klipper macro params):
      +90m, +2h, +1h30m, +45       relative (bare number = minutes)
      07:30 / 7:30:15              next occurrence of that time (today or tomorrow)
      2026-12-01T07:30             absolute local date/time ("T" or space)
    """
    now = now or datetime.now()
    s = spec.strip().lower()
    if not s:
        raise SchedulerError("Empty time")

    m = re.fullmatch(r"\+\s*(?:(\d+)\s*h)?\s*(?:(\d+)\s*m?)?", s)
    if m and (m.group(1) or m.group(2)):
        hours = int(m.group(1) or 0)
        minutes = int(m.group(2) or 0)
        return now + timedelta(hours=hours, minutes=minutes)

    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", s)
    if m:
        h, mi, se = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
        if h > 23 or mi > 59 or se > 59:
            raise SchedulerError(f"Invalid time '{spec}'")
        target = now.replace(hour=h, minute=mi, second=se, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        return target

    try:
        return datetime.fromisoformat(s.replace(" ", "T").upper())
    except ValueError:
        pass

    raise SchedulerError(
        f"Unrecognized time '{spec}'. Use HH:MM, +90m, +1h30m "
        "or YYYY-MM-DDTHH:MM"
    )


def _fmt_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _fmt_delta(seconds: float) -> str:
    seconds = int(max(0, seconds))
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    parts = []
    if d:
        parts.append(f"{d}d")
    if h:
        parts.append(f"{h}h")
    parts.append(f"{m}m")
    return " ".join(parts)


class PrintScheduler:
    def __init__(self, config) -> None:
        self.server = config.get_server()
        self.start_window = config.getint("start_window", 15, minval=1) * 60.0
        self.history_size = config.getint("history_size", 20, minval=0)

        data_path = self.server.get_app_args().get(
            "data_path", os.path.expanduser("~/printer_data")
        )
        self.store_path = os.path.join(data_path, "print_scheduler.json")
        self.jobs: List[Dict[str, Any]] = []
        self.next_id = 1
        self._load()
        self._task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()

        self.server.register_endpoint(
            "/server/print_scheduler/list", _GET, self._handle_list
        )
        self.server.register_endpoint(
            "/server/print_scheduler/schedule", _POST, self._handle_schedule
        )
        self.server.register_endpoint(
            "/server/print_scheduler/cancel", _POST, self._handle_cancel
        )

        # Called from Klipper macros via action_call_remote_method()
        self.server.register_remote_method("print_scheduler_add", self._remote_add)
        self.server.register_remote_method("print_scheduler_queue", self._remote_queue)
        self.server.register_remote_method("print_scheduler_list", self._remote_list)
        self.server.register_remote_method("print_scheduler_cancel", self._remote_cancel)

    async def component_init(self) -> None:
        self._task = asyncio.ensure_future(self._run())

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    # ------------------------------------------------------------------ storage
    def _load(self) -> None:
        try:
            with open(self.store_path, "r") as f:
                data = json.load(f)
            self.jobs = list(data.get("jobs", []))
            self.next_id = int(data.get("next_id", 1))
        except FileNotFoundError:
            pass
        except Exception:
            logging.exception(f"{PREFIX}: failed to load {self.store_path}")

    def _save(self) -> None:
        # keep every pending job plus the most recent finished ones
        pending = [j for j in self.jobs if j["state"] == "scheduled"]
        done = [j for j in self.jobs if j["state"] != "scheduled"]
        done = done[-self.history_size:] if self.history_size else []
        self.jobs = sorted(pending + done, key=lambda j: j["id"])
        tmp = self.store_path + ".tmp"
        try:
            with open(tmp, "w") as f:
                json.dump({"next_id": self.next_id, "jobs": self.jobs}, f, indent=2)
            os.replace(tmp, self.store_path)
        except Exception:
            logging.exception(f"{PREFIX}: failed to save {self.store_path}")

    # ------------------------------------------------------------------ helpers
    def _console(self, msg: str, error: bool = False) -> None:
        """Show a message in the Mainsail / Fluidd console."""
        prefix = "!! " if error else "// "
        for line in msg.splitlines():
            self.server.send_event("server:gcode_response", prefix + line)
        (logging.warning if error else logging.info)(f"{PREFIX}: {msg}")

    def _gcode_root(self) -> str:
        fm = self.server.lookup_component("file_manager")
        return fm.get_directory("gcodes")

    def _resolve_file(self, filename: str) -> str:
        name = filename.strip().strip('"').lstrip("/")
        if name.startswith("gcodes/"):
            name = name[len("gcodes/"):]
        if not name:
            raise SchedulerError("No filename given")
        root = os.path.realpath(self._gcode_root())
        full = os.path.realpath(os.path.join(root, name))
        if os.path.commonpath([root, full]) != root:
            raise SchedulerError(f"'{filename}' is outside the gcodes folder")
        if not os.path.isfile(full):
            raise SchedulerError(f"File not found: {name}")
        return os.path.relpath(full, root).replace(os.sep, "/")

    @staticmethod
    def _is_queue(job: Dict[str, Any]) -> bool:
        return job.get("kind") == "queue"

    def _label(self, job: Dict[str, Any]) -> str:
        return "[job queue]" if self._is_queue(job) else job["filename"]

    def _queued_count(self) -> Optional[int]:
        try:
            jq = self.server.lookup_component("job_queue")
        except Exception:
            return None
        return len(getattr(jq, "queued_jobs", {}))

    def _describe(self, job: Dict[str, Any]) -> str:
        line = f"#{job['id']} {self._label(job)} @ {_fmt_ts(job['start_at'])}"
        if job["state"] == "scheduled":
            line += f" (in {_fmt_delta(job['start_at'] - time.time())})"
        else:
            line += f" [{job['state']}]"
            if job.get("message"):
                line += f" {job['message']}"
        return line

    def _pending(self) -> List[Dict[str, Any]]:
        return sorted(
            (j for j in self.jobs if j["state"] == "scheduled"),
            key=lambda j: j["start_at"],
        )

    # ------------------------------------------------------------------ actions
    def add_job(self, filename: str, time_spec: Optional[str] = None,
                start_at: Optional[float] = None,
                queue: bool = False) -> Dict[str, Any]:
        if queue:
            if self._queued_count() is None:
                raise SchedulerError(
                    "Moonraker job queue is not available "
                    "(add [job_queue] to moonraker.conf)")
            rel = ""
        else:
            rel = self._resolve_file(filename)
        if start_at is None:
            if not time_spec:
                raise SchedulerError("No time given")
            start_at = parse_time_spec(time_spec).timestamp()
        if start_at <= time.time():
            raise SchedulerError("Scheduled time is in the past")
        job = {
            "id": self.next_id,
            "kind": "queue" if queue else "print",
            "filename": rel,
            "start_at": start_at,
            "created_at": time.time(),
            "state": "scheduled",
            "message": "",
        }
        self.next_id += 1
        self.jobs.append(job)
        self._save()
        self._console(f"Scheduled {self._describe(job)}")
        if queue:
            count = self._queued_count()
            if count:
                self._console(f"Job queue currently holds {count} file(s); "
                              "the first one will start")
            else:
                self._console("Job queue is empty - add files with "
                              "right-click > Add to Queue before then")
        return job

    def cancel_jobs(self, job_id: Optional[int] = None,
                    cancel_all: bool = False) -> List[Dict[str, Any]]:
        targets = [
            j for j in self._pending() if cancel_all or j["id"] == job_id
        ]
        if not targets:
            raise SchedulerError(
                "No scheduled prints" if cancel_all
                else f"No scheduled print with ID {job_id}"
            )
        for j in targets:
            j["state"] = "cancelled"
            j["message"] = ""
            self._console(f"Cancelled #{j['id']} {self._label(j)}")
        self._save()
        return targets

    def _finish(self, job: Dict[str, Any], state: str, msg: str = "") -> None:
        job["state"] = state
        job["message"] = msg
        self._save()

    # ------------------------------------------------------------------ main loop
    async def _run(self) -> None:
        # Jobs whose start window passed while Moonraker was down are
        # reported as "missed" on the first check.
        while True:
            try:
                async with self._lock:
                    await self._check_due()
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.exception(f"{PREFIX}: error while checking jobs")
            await asyncio.sleep(CHECK_INTERVAL)

    async def _printer_ready(self) -> Optional[str]:
        """Return None if a print can start now, otherwise the reason why not."""
        kapis = self.server.lookup_component("klippy_apis")
        try:
            res = await kapis.query_objects({
                "webhooks": ["state"],
                "print_stats": ["state"],
                "idle_timeout": ["state"],
            })
        except Exception as e:
            return f"Klipper not available ({e})"
        if res.get("webhooks", {}).get("state") != "ready":
            return "Klipper not ready"
        pstate = res.get("print_stats", {}).get("state")
        if pstate not in IDLE_PRINT_STATES:
            return f"printer is {pstate}"
        if res.get("idle_timeout", {}).get("state") == "Printing":
            return "printer is busy"
        return None

    async def _check_due(self) -> None:
        now = time.time()
        for job in self._pending():
            if job["start_at"] > now:
                break
            late = now - job["start_at"]
            if late > self.start_window:
                reason = job.get("message") or "printer was unavailable"
                self._finish(job, "missed", reason)
                self._console(
                    f"Missed scheduled print #{job['id']} {self._label(job)}: "
                    f"{reason}", error=True)
                continue
            try:
                if self._is_queue(job):
                    if not self._queued_count():
                        raise SchedulerError("job queue is empty")
                else:
                    self._resolve_file(job["filename"])
            except SchedulerError as e:
                self._finish(job, "failed", str(e))
                self._console(f"Scheduled print #{job['id']} failed: {e}",
                              error=True)
                continue
            reason = await self._printer_ready()
            if reason is not None:
                if job.get("message") != reason:
                    job["message"] = reason
                    self._save()
                    self._console(
                        f"Scheduled print #{job['id']} waiting: {reason} "
                        f"(will retry for up to "
                        f"{_fmt_delta(self.start_window - late)})")
                return  # only one job can start at a time
            try:
                self._console(f"Starting scheduled print #{job['id']} "
                              f"{self._label(job)}")
                if self._is_queue(job):
                    jq = self.server.lookup_component("job_queue")
                    await jq.start_queue()
                else:
                    kapis = self.server.lookup_component("klippy_apis")
                    await kapis.start_print(job["filename"])
            except Exception as e:
                job["message"] = str(e)
                self._save()
                self._console(f"Could not start #{job['id']}: {e} "
                              "(will retry)", error=True)
                return
            self._finish(job, "started")
            return

    # ------------------------------------------------------------------ remote methods (Klipper macros)
    def _spawn(self, coro) -> None:
        asyncio.ensure_future(coro)

    def _remote_add(self, filename: str = "", time: str = "", **kw) -> None:
        async def run():
            async with self._lock:
                try:
                    self.add_job(str(filename), str(time))
                except SchedulerError as e:
                    self._console(str(e), error=True)
        self._spawn(run())

    def _remote_queue(self, time: str = "", **kw) -> None:
        async def run():
            async with self._lock:
                try:
                    self.add_job("", str(time), queue=True)
                except SchedulerError as e:
                    self._console(str(e), error=True)
        self._spawn(run())

    def _remote_list(self, **kw) -> None:
        async def run():
            pending = self._pending()
            if not pending:
                self._console("No prints scheduled")
                return
            lines = ["Scheduled prints:"] + [self._describe(j) for j in pending]
            self._console("\n".join(lines))
        self._spawn(run())

    def _remote_cancel(self, id: Any = "", all: Any = 0, **kw) -> None:
        async def run():
            async with self._lock:
                try:
                    cancel_all = str(all).lower() in ("1", "true", "yes")
                    job_id = None
                    if not cancel_all:
                        try:
                            job_id = int(str(id).lstrip("#"))
                        except ValueError:
                            raise SchedulerError(
                                "Usage: CANCEL_SCHEDULED_PRINT ID=<n> or ALL=1")
                    self.cancel_jobs(job_id, cancel_all)
                except SchedulerError as e:
                    self._console(str(e), error=True)
        self._spawn(run())

    # ------------------------------------------------------------------ HTTP / JSON-RPC
    async def _handle_list(self, web_request) -> Dict[str, Any]:
        return {"jobs": self.jobs, "server_time": time.time()}

    async def _handle_schedule(self, web_request) -> Dict[str, Any]:
        queue = web_request.get_boolean("queue", False)
        filename = "" if queue else web_request.get_str("filename")
        time_spec = web_request.get_str("time", None)
        start_at = web_request.get_float("start_at", None)
        async with self._lock:
            try:
                job = self.add_job(filename, time_spec, start_at, queue)
            except SchedulerError as e:
                raise self.server.error(str(e), 400)
        return {"job": job}

    async def _handle_cancel(self, web_request) -> Dict[str, Any]:
        cancel_all = web_request.get_boolean("all", False)
        job_id = None if cancel_all else web_request.get_int("job_id")
        async with self._lock:
            try:
                removed = self.cancel_jobs(job_id, cancel_all)
            except SchedulerError as e:
                raise self.server.error(str(e), 404)
        return {"cancelled": removed}


def load_component(config) -> PrintScheduler:
    return PrintScheduler(config)
