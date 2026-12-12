#!/usr/bin/env python3
"""Check a user's subordinate ID ranges for rootless Podman, and suggest a free range.

  subid_range.py USER [SUBUID_FILE SUBGID_FILE]

Prints JSON: {"ok": bool, "problems": [...], "command": "sudo usermod ..."}.
A range is fine when the user has at least 65536 IDs in each file and none of
them overlap another user's range (overlapping ranges let one user's containers
reach the other's files). The suggested range starts after every range already
assigned in either file, so it is free on this machine.
"""
import json
import sys

NEEDED = 65536
FIRST = 100000


def read_ranges(path):
    ranges = []
    try:
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                parts = line.strip().split(':')
                if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
                    ranges.append((parts[0], int(parts[1]), int(parts[2])))
    except FileNotFoundError:
        pass
    return ranges


def covered(ranges):
    """How many distinct IDs a set of (start, count) ranges covers."""
    total, end = 0, -1
    for start, count in sorted(ranges):
        stop = start + count - 1
        if stop > end:
            total += stop - max(start, end + 1) + 1
            end = stop
    return total


def has_container_storage(home=None):
    """Whether rootless Podman may already hold containers or images for this account.

    Asks Podman where its storage is. Without Podman, only a clean default setup
    (no storage folder and no storage.conf moving it elsewhere) counts as empty;
    anything unknown is treated as existing storage.
    """
    import shutil
    import subprocess
    from pathlib import Path
    home = Path(home or Path.home())
    if shutil.which('podman'):
        # This machine's own Podman only (never a remote service), and never wait long.
        import os
        env = {k: v for k, v in os.environ.items() if k not in ('CONTAINER_HOST', 'CONTAINER_CONNECTION')}
        try:
            result = subprocess.run(['podman', '--remote=false', 'info', '--format', '{{.Store.GraphRoot}}'],
                                    capture_output=True, text=True, check=False, env=env, timeout=20)
        except subprocess.TimeoutExpired:
            return True  # Unknown counts as existing storage.
        root = Path(result.stdout.strip()) if result.returncode == 0 and result.stdout.strip() else None
        return root is None or (root.is_dir() and any(root.iterdir()))
    return (home / '.local/share/containers').exists() or (home / '.config/containers/storage.conf').exists()


def owners(user):
    """Names an entry for `user` can use: the user name, or its numeric UID."""
    import pwd
    try:
        return {user, str(pwd.getpwnam(user).pw_uid)}
    except KeyError:
        return {user}


def check(user, files, names=None, storage=None):
    names = owners(user) if names is None else names
    problems, overlapping = [], []
    highest = FIRST
    for path in files:
        ranges = read_ranges(path)
        highest = max([highest] + [start + count for _, start, count in ranges])
        mine = [(start, count) for owner, start, count in ranges if owner in names]
        if not mine:
            problems.append(f'{user} has no range in {path}')
            continue
        # Overlapping or repeated entries for the same account count once.
        if covered(mine) < NEEDED:
            problems.append(f'{user} has fewer than {NEEDED} IDs in {path}')
        for start, count in mine:
            for owner, other_start, other_count in ranges:
                if owner not in names and start < other_start + other_count and other_start < start + count:
                    problems.append(f"{user}'s range {start}-{start + count - 1} in {path} overlaps {owner}'s")
                    overlapping.append((path, start, count))
    first = highest
    last = first + NEEDED - 1
    # An overlapping range has to go: adding a new one alone would leave it in place.
    removals = []
    for path, start, count in dict.fromkeys(overlapping):
        flag = '--del-subuids' if path.endswith('subuid') else '--del-subgids'
        removals.append(f'{flag} {start}-{start + count - 1}')
    command = ' '.join(['sudo usermod', *removals, f'--add-subuids {first}-{last} --add-subgids {first}-{last}', user])
    # Only an overlap repair needs to know about existing containers, so only then ask Podman.
    if removals and (has_container_storage() if storage is None else storage):
        # Stored container files keep the old IDs, so the existing storage has to go.
        command = ('podman system reset (back up any container data first: this deletes your containers, images'
                   ' and volumes, whose files are owned by the old IDs), then ' + command
                   + ', then pull your images again')
    return {'ok': not problems, 'problems': problems, 'command': command}


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) not in (1, 3):
        raise SystemExit(__doc__.splitlines()[2].strip())
    files = args[1:] if len(args) == 3 else ['/etc/subuid', '/etc/subgid']
    print(json.dumps(check(args[0], files)))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
