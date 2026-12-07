"""Rewrite stored Codex thread effort so 0.174 resume honors config.toml."""
import argparse
import sqlite3


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--cwd", default="")
    parser.add_argument("--thread", default="")
    parser.add_argument("--effort", required=True)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if not args.effort.isalpha():
        return 2
    try:
        connection = sqlite3.connect(args.db)
        if args.check:
            if args.thread:
                row = connection.execute(
                    "select reasoning_effort from threads where id = ?", (args.thread,)
                ).fetchone()
            else:
                row = connection.execute(
                    "select reasoning_effort from threads where cwd in (?, ?) and archived = 0 and reasoning_effort is not ? limit 1",
                    (args.cwd, "\\\\?\\" + args.cwd, args.effort),
                ).fetchone()
            connection.close()
            return 1 if row else 0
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
        connection.close()
    except sqlite3.Error:
        return 1
    except OSError:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
