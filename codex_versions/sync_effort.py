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


def _catalog_models(cache_path=None):
    path = Path(cache_path) if cache_path else Path.home() / ".codex" / "models_cache.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return list(data.get("models") or [])


def supported_efforts(model, cache_path=None):
    """Return the effort list Codex catalog reports for *model*, or [] if unknown."""
    for entry in _catalog_models(cache_path):
        if entry.get("slug") == model or entry.get("model") == model:
            levels = entry.get("supported_reasoning_levels") or []
            return [str(item.get("effort")) for item in levels if item.get("effort")]
    return []


def build_medium_catalog(cache_path=None, output_path=None):
    """Write a catalog copy where low/high/max models also accept "medium".

    The gateways here accept reasoning.effort=medium (verified by direct HTTP),
    but the shipped catalog omits it, and Codex then normalizes medium to low.
    """
    source = Path(cache_path) if cache_path else Path.home() / ".codex" / "models_cache.json"
    target = Path(output_path) if output_path else Path.home() / ".codex" / "models-with-medium.json"
    models = _catalog_models(source)
    if not models:
        return None
    changed = 0
    result = []
    for entry in models:
        entry = dict(entry)
        levels = [dict(item) for item in (entry.get("supported_reasoning_levels") or [])]
        names = [item.get("effort") for item in levels]
        if levels and "medium" not in names and "high" in names:
            levels.insert(
                names.index("high"),
                {"description": "Balances speed and reasoning depth for everyday tasks",
                 "effort": "medium"},
            )
            changed += 1
        entry["supported_reasoning_levels"] = levels
        result.append(entry)
    if not changed:
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"models": result}, ensure_ascii=False), encoding="utf-8")
    return target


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
    parser.add_argument("--db", default="")
    parser.add_argument("--cwd", default="")
    parser.add_argument("--thread", default="")
    parser.add_argument("--effort", default="")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--rollout-only", action="store_true")
    parser.add_argument("--exclude", action="append", default=[])
    parser.add_argument("--resolve-effort", default="")
    parser.add_argument("--build-medium-catalog", action="store_true")
    parser.add_argument("--model", default="")
    args = parser.parse_args()
    if args.build_medium_catalog:
        target = build_medium_catalog()
        if target:
            print(target)
        return 0 if target is not None else 1
    if args.resolve_effort:
        resolved, _supported = resolve_effort(args.model, args.resolve_effort)
        print(resolved)
        return 0
    if not args.effort.isalpha():
        return 2
    if not args.db:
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
