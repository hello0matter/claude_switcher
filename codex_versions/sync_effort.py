"""Rewrite stored Codex thread effort so 0.174 resume honors config.toml."""
import argparse
import json
import os
import shutil
import sqlite3
from pathlib import Path

EFFORT_KEYS = {"effort", "effort_level", "effortLevel", "reasoning_effort", "reasoningEffort"}
BACKUP_DIR = Path.home() / ".codex" / "effort-backups"


def _with_effort(value, effort):
    """Update every effort key found in this JSON node; return (value, hits, changed)."""
    hits = 0
    changed = False
    if isinstance(value, dict):
        for key in list(value):
            if key in EFFORT_KEYS and isinstance(value[key], str):
                hits += 1
                if value[key] != effort:
                    value[key] = effort
                    changed = True
                continue
            nested, nested_hits, nested_changed = _with_effort(value[key], effort)
            value[key] = nested
            hits += nested_hits
            changed = changed or nested_changed
    elif isinstance(value, list):
        for index, item in enumerate(value):
            nested, nested_hits, nested_changed = _with_effort(item, effort)
            value[index] = nested
            hits += nested_hits
            changed = changed or nested_changed
    return value, hits, changed


def rewrite_rollout(path, effort, dry_run=False):
    """Rewrite effort in every JSON line of a rollout. Return (hits, changed)."""
    path = Path(path)
    if not path.is_file():
        return 0, 0
    hits = 0
    changed_lines = 0
    output = []
    with path.open("r", encoding="utf-8", errors="replace") as stream:
        for line in stream:
            stripped = line.rstrip("\r\n")
            if not stripped or "effort" not in stripped:
                output.append(line)
                continue
            try:
                value = json.loads(stripped)
            except ValueError:
                output.append(line)
                continue
            value, line_hits, line_changed = _with_effort(value, effort)
            hits += line_hits
            if line_changed:
                changed_lines += 1
                ending = line[len(stripped):]
                line = json.dumps(value, ensure_ascii=False, separators=(",", ":")) + ending
            output.append(line)
    if changed_lines and not dry_run:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        backup = BACKUP_DIR / (path.name + ".bak")
        if not backup.exists():
            shutil.copy2(path, backup)
        payload = "".join(output)
        try:
            # The running session keeps the rollout open, so WriteAllText fails on replace.
            try:
                with path.open("r+b") as stream:
                    stream.write(payload.encode("utf-8"))
                    stream.truncate()
                    stream.flush()
                    os.fsync(stream.fileno())
            except OSError:
                temporary = path.with_name(path.name + ".effort-tmp")
                temporary.write_text(payload, encoding="utf-8")
                temporary.replace(path)
        except OSError:
            return hits, 0
    return hits, changed_lines


def _threads(connection, args):
    excluded = {value for value in (args.exclude or []) if value}
    if args.thread:
        rows = connection.execute(
            "select id, rollout_path from threads where id = ?", (args.thread,)
        ).fetchall()
    elif args.cwd:
        rows = connection.execute(
            "select id, rollout_path from threads where cwd in (?, ?) and archived = 0",
            (args.cwd, "\\\\?\\" + args.cwd),
        ).fetchall()
    else:
        rows = []
    return [row for row in rows if row[0] not in excluded]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--cwd", default="")
    parser.add_argument("--thread", default="")
    parser.add_argument("--effort", required=True)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--rollout-only", action="store_true")
    parser.add_argument("--exclude", action="append", default=[])
    args = parser.parse_args()
    if not args.effort.isalpha():
        return 2
    try:
        connection = sqlite3.connect(args.db)
        rows = _threads(connection, args)
        # Test fixtures and legacy databases may lack the nullable rollout path column.
        stale = [row for row in rows if len(row) > 1 and row[1]]
        if args.check:
            pending = 0
            for _thread_id, rollout in stale:
                if not rollout or not Path(rollout).is_file():
                    continue
                try:
                    _hits, changed = rewrite_rollout(rollout, args.effort, dry_run=True)
                except OSError:
                    continue
                if changed:
                    pending += 1
            if not args.rollout_only:
                if args.thread:
                    row = connection.execute(
                        "select 1 from threads where id = ? and reasoning_effort is not ?",
                        (args.thread, args.effort),
                    ).fetchone()
                elif args.cwd:
                    row = connection.execute(
                        "select 1 from threads where cwd in (?, ?) and archived = 0 and reasoning_effort is not ? limit 1",
                        (args.cwd, "\\\\?\\" + args.cwd, args.effort),
                    ).fetchone()
                else:
                    row = None
                if row:
                    pending += 1
            connection.close()
            return 1 if pending else 0
        if not args.rollout_only:
            if args.thread:
                connection.execute(
                    "update threads set reasoning_effort = ? where id = ?",
                    (args.effort, args.thread),
                )
            elif args.cwd:
                connection.execute(
                    "update threads set reasoning_effort = ? where cwd in (?, ?) and archived = 0",
                    (args.effort, args.cwd, "\\\\?\\" + args.cwd),
                )
            else:
                return 2
            connection.commit()
        for _thread_id, rollout in stale:
            try:
                rewrite_rollout(rollout, args.effort)
            except OSError:
                # A locked or missing rollout must not undo the database update.
                continue
        connection.close()
    except sqlite3.Error:
        return 1
    except OSError:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
