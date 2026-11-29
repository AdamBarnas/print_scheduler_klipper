#!/usr/bin/env python3

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

GCODE_DIR = Path.home() / "printer_data" / "gcodes"
MOONRAKER_URL = os.environ.get("MOONRAKER_URL", "http://localhost:7125")
PAGE_SIZE = 10


def clear():
    os.system("clear")


def paginate(items, title):
    page = 0

    while True:
        clear()

        total_pages = max(1, (len(items) + PAGE_SIZE - 1) // PAGE_SIZE)

        print(title)
        print("=" * 20)

        start = page * PAGE_SIZE
        end = min(start + PAGE_SIZE, len(items))

        for i, item in enumerate(items[start:end], start=1):
            print(f"{i}: {item.name}")

        print()
        print(f"Page {page+1}/{total_pages}")

        if page > 0:
            print("P - Previous page")

        if page < total_pages - 1:
            print("N - Next page")

        print("Q - Cancel")

        choice = input("> ").strip().lower()

        if choice == "n" and page < total_pages - 1:
            page += 1
            continue

        if choice == "p" and page > 0:
            page -= 1
            continue

        if choice == "q":
            return None

        try:
            idx = int(choice)
            selected = start + idx - 1

            if start <= selected < end:
                return items[selected]

        except ValueError:
            pass


def select_folder():
    current = GCODE_DIR

    while True:
        entries = []

        if current != GCODE_DIR:
            entries.append(current.parent)

        entries.extend(
            sorted(
                [p for p in current.iterdir() if p.is_dir()],
                key=lambda p: p.name.lower()
            )
        )

        page = 0

        while True:
            clear()

            rel = "/" if current == GCODE_DIR else str(current.relative_to(GCODE_DIR))

            print("SELECT FOLDER")
            print("=" * 20)
            print(rel)
            print()

            total_pages = max(1, (len(entries) + PAGE_SIZE - 1) // PAGE_SIZE)

            start = page * PAGE_SIZE
            end = min(start + PAGE_SIZE, len(entries))

            for i, entry in enumerate(entries[start:end], start=1):
                if current != GCODE_DIR and start + i - 1 == 0:
                    print(f"{i}: ..")
                else:
                    print(f"{i}: {entry.name}")

            print()
            print(f"Page {page+1}/{total_pages}")

            if page > 0:
                print("P - Previous")

            if page < total_pages - 1:
                print("N - Next")

            print("F - Use this folder")
            print("Q - Cancel")

            choice = input("> ").strip().lower()

            if choice == "f":
                return current

            if choice == "q":
                return None

            if choice == "n" and page < total_pages - 1:
                page += 1
                continue

            if choice == "p" and page > 0:
                page -= 1
                continue

            try:
                idx = int(choice)
                selected_idx = start + idx - 1

                if start <= selected_idx < end:
                    selected = entries[selected_idx]

                    if current != GCODE_DIR and selected_idx == 0:
                        current = current.parent
                    else:
                        current = selected

                    break

            except ValueError:
                pass

def select_file(folder):
    files = sorted(
        p for p in folder.iterdir()
        if p.is_file() and p.suffix.lower() == ".gcode"
    )

    if not files:
        clear()
        print("No G-code files found.")
        input("\nPress ENTER...")
        return None

    return paginate(files, f"FILES: {folder.name}")


def schedule_print(filename, at_time):
    """Schedule via the print_scheduler Moonraker component.

    Returns (ok, message).
    """
    req = urllib.request.Request(
        f"{MOONRAKER_URL}/server/print_scheduler/schedule",
        data=json.dumps({"filename": filename, "time": at_time}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            job = json.load(resp)["result"]["job"]
            return True, f"Job #{job['id']}"
    except urllib.error.HTTPError as e:
        try:
            return False, json.load(e)["error"]["message"]
        except Exception:
            return False, f"HTTP {e.code}: {e.reason}"
    except urllib.error.URLError as e:
        return False, f"Cannot reach Moonraker at {MOONRAKER_URL}: {e.reason}"


def main():
    folder = select_folder()

    if not folder:
        return

    file = select_file(folder)

    if not file:
        return

    clear()

    rel_path = str(file.relative_to(GCODE_DIR))

    print("SELECTED FILE")
    print("=" * 20)
    print(file.name[:18])
    print()
    print("Examples:")
    print("01:42")
    print("+2h30m")
    print("2026-12-24T06:00")
    print()

    at_time = input("Time: ").strip()

    ok, message = schedule_print(rel_path, at_time)

    clear()

    if ok:
        print("PRINT SCHEDULED")
        print("=" * 20)
        print(file.name[:18])
        print()
        print(message)
    else:
        print("ERROR")
        print("=" * 20)
        print(message)


if __name__ == "__main__":
    main()
