"""Remove Python __pycache__ folders from this application source tree.

Never traverse .venv, instance (SQLite and workstation data), .git, or
other dependency directories. Run after stopping the ARM server.
"""

import argparse
import os
import shutil
from pathlib import Path

SKIP_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "instance", ".tox"})


def clean(root: Path, dry_run: bool = False) -> int:
    removed = 0
    errors = 0
    for directory, children, _ in os.walk(root, topdown=True, followlinks=False):
        keep = []
        for name in children:
            target = Path(directory) / name
            # Never follow symlinks or Windows directory junctions outside the repo.
            if target.is_symlink() or target.is_junction() or name in SKIP_DIRS:
                continue
            if name != "__pycache__":
                keep.append(name)
                continue
            print(f"{'Would remove' if dry_run else 'Removing'}: {target.relative_to(root)}")
            if dry_run:
                removed += 1
                continue
            try:
                shutil.rmtree(target)
                removed += 1
            except OSError as exc:
                errors += 1
                print(f"ERROR: Cannot remove {target}: {exc}")
        children[:] = keep
    print(f"{'Found' if dry_run else 'Removed'}: {removed} __pycache__ folders; errors: {errors}.")
    return 1 if errors else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Clean project Python __pycache__ folders safely.")
    parser.add_argument("--dry-run", action="store_true", help="Show matching folders without deleting them.")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    return clean(root, dry_run=args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
