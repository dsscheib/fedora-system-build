#!/usr/bin/env python3
"""Copy changed Mise per-package lockfiles into the Chezmoi dotfiles source.

`mise upgrade` replaces per-package lockfiles. Files changed or created here
are added to the source and files deleted here are forgotten. Files changed
only in the source (pulled from another machine) are left alone, so `chezmoi
apply` still brings those in.

Only the already-managed Mise lock tree is touched. Generated agent memories
are machine-local, even if an older dotfiles checkout still tracks them.
Committing is left to you.
"""
import argparse
import fnmatch
import os
import shlex
from pathlib import Path
import subprocess
import sys

# (managed anchor, captured roots under it), relative to $HOME.
AREAS = (
    ('.config/mise/locks', '.config/mise/locks'),
)


def chezmoi(*args, check=True):
    return subprocess.run(('chezmoi', '--no-tty', *args), check=check, text=True, capture_output=True)


def in_root(path, pattern):
    """Whether relative `path` is a root matching `pattern` or lies under one."""
    parts = Path(path).parts
    depth = len(Path(pattern).parts)
    return len(parts) >= depth and fnmatch.fnmatchcase('/'.join(parts[:depth]), pattern)


def outermost(paths):
    """Drop paths that lie under another path in the list."""
    kept = []
    for path in sorted(set(paths), key=lambda p: (len(Path(p).parts), p)):
        if not any(Path(path).is_relative_to(parent) for parent in kept):
            kept.append(path)
    return kept


def has_files(path):
    path = Path(path)
    return path.is_file() or (path.is_dir() and any(p.is_file() for p in path.rglob('*')))


def plan(home):
    """Return (paths to add, paths to forget, untracked roots with files, managed anchors)."""
    home = Path(home)
    add, forget, untracked, anchors = [], [], [], []
    for anchor, pattern in AREAS:
        if chezmoi('source-path', str(home / anchor), check=False).returncode != 0:
            continue  # The dotfiles don't manage this area.
        anchors.append(str(home / anchor))
        status = chezmoi('status', str(home / anchor)).stdout
        for line in status.splitlines():
            if len(line) < 4 or line[2] != ' ' or not in_root(line[3:], pattern):
                continue
            target = home / line[3:]
            # First column: change since Chezmoi last wrote the target.
            if line[0] == 'D' and not target.exists():
                forget.append(str(target))
            elif line[0] == 'M' and target.is_file():
                add.append(str(target))
        managed = set(chezmoi('managed', '--path-style', 'absolute', '--include', 'dirs',
                              str(home / anchor)).stdout.splitlines())
        roots = []
        for path in sorted(home.glob(pattern)):
            if path.is_dir() and str(path) in managed:
                roots.append(str(path))
            elif has_files(path):
                untracked.append(str(path))
        if roots:
            unmanaged = chezmoi('unmanaged', '--path-style', 'absolute', *roots).stdout
            add.extend(line for line in unmanaged.splitlines() if line and has_files(line))
    return outermost(add), outermost(forget), untracked, anchors


# Chezmoi source-name attributes, stripped (in any order) to get the target name.
SOURCE_PREFIXES = ('after_', 'before_', 'create_', 'empty_', 'encrypted_', 'exact_', 'executable_', 'external_',
                   'literal_', 'modify_', 'once_', 'onchange_', 'private_', 'readonly_', 'remove_', 'run_',
                   'symlink_')
# Targets `update` may commit besides the capture areas: the Mise config it bumps.
MISE_TARGETS = ('.config/mise/config.toml', '.config/mise/mise.lock')


def source_to_target(path):
    """The target path, relative to $HOME, of a source path relative to the source root.

    Works from the name alone, so it also covers files deleted from the source.
    """
    parts = []
    for part in Path(path).parts:
        while True:
            for prefix in SOURCE_PREFIXES:
                if part.startswith(prefix):
                    part = part[len(prefix):]
                    break
            else:
                break
            if prefix == 'literal_':
                break  # Chezmoi reads no attributes after literal_: the rest is the name.
        if part.startswith('dot_'):
            part = '.' + part[4:]
        for suffix in ('.tmpl', '.age', '.literal'):
            part = part.removesuffix(suffix)
        parts.append(part)
    return str(Path(*parts))


# Attributes capture never produces (it only `chezmoi add`s plain files and folders):
# a source with any of these is a script, template or encrypted file, not a capture.
NOT_CAPTURED = ('after_', 'before_', 'create_', 'encrypted_', 'external_', 'modify_', 'once_', 'onchange_',
                'remove_', 'run_', 'symlink_')


def is_committable(source_path):
    """Whether `update` may commit this changed source path: a captured file or the Mise config."""
    for part in Path(source_path).parts:
        rest = part
        while True:
            # Walk the leading attributes; stop at the first one that isn't an attribute.
            for prefix in SOURCE_PREFIXES:
                if rest.startswith(prefix):
                    if prefix in NOT_CAPTURED:
                        return False
                    rest = rest[len(prefix):]
                    break
            else:
                break
            if prefix == 'literal_':
                break  # The rest is the file's own name, not another attribute.
        if part.endswith(('.tmpl', '.age')):
            return False
    target = source_to_target(source_path)
    return target in MISE_TARGETS or any(in_root(target, pattern) for _, pattern in AREAS)


def status_paths(porcelain_z):
    """Paths in `git status --porcelain -z` output, one per file, both sides of a rename."""
    entries, paths, index = porcelain_z.split('\0'), [], 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if len(entry) >= 4:
            paths.append(entry[3:])
            if entry[0] in 'RC':
                # A staged rename or copy is followed by its old path; a rename's is a deletion.
                if entry[0] == 'R' and index < len(entries):
                    paths.append(entries[index])
                index += 1
    return paths


def changed_source_paths(source):
    """Paths with uncommitted changes in the Chezmoi source, one per file."""
    return status_paths(subprocess.run(
        ['git', '-C', str(source), 'status', '--porcelain', '-z', '--untracked-files=all'],
        text=True, capture_output=True, check=True).stdout)


def source_areas(home, anchors=None):
    """Captured areas the dotfiles manage, as paths relative to the Chezmoi source."""
    if anchors is None:
        anchors = [str(Path(home) / anchor) for anchor, _ in AREAS
                   if chezmoi('source-path', str(Path(home) / anchor), check=False).returncode == 0]
    if not anchors:
        return []
    root = Path(chezmoi('source-path').stdout.strip())
    return [str(Path(chezmoi('source-path', anchor).stdout.strip()).relative_to(root))
            for anchor in anchors]


def literal_pathspecs(paths):
    """Pathspecs that match these exact names, never as patterns.

    Per-path :(literal) rather than git --literal-pathspecs, which git exports to hooks as
    GIT_LITERAL_PATHSPECS=1, breaking every pathspec-taking git command the hook runs.
    """
    return [f':(literal){p}' for p in paths]


def commit_hint_for(paths):
    """A command that commits exactly these source paths, never anything else in the source."""
    quoted = ' '.join(shlex.quote(p) for p in literal_pathspecs(paths))
    # `commit -- <paths>` commits only those paths, even if something else is staged.
    return (f"Commit when ready: chezmoi git -- add --all -- {quoted} && "
            f"chezmoi git -- commit -m 'Capture Mise lockfiles' -- {quoted} && "
            "chezmoi git -- push (it sends every unpushed commit; check them with: chezmoi git -- log @{u}..)")


def commit_hint(anchors):
    source = Path(chezmoi('source-path').stdout.strip())
    try:
        paths = [p for p in changed_source_paths(source) if is_committable(p)]
    except subprocess.CalledProcessError:
        return ''  # The source isn't a git repository: nothing to commit with.
    return commit_hint_for(paths) if paths else ''


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--dry-run', action='store_true', help='Only list what would be captured')
    parser.add_argument('--no-hint', action='store_true', help="Don't print the commit command")
    args = parser.parse_args(argv)
    home = Path(os.environ['HOME'])
    try:
        add, forget, untracked, anchors = plan(home)
        hint = ''
        if not args.dry_run and (add or forget):
            if add:
                chezmoi('add', *add)
            if forget:
                chezmoi('forget', '--force', *forget)
            if not args.no_hint:
                hint = commit_hint(anchors)
    except subprocess.CalledProcessError as error:
        print(f'chezmoi {" ".join(error.cmd[2:3])} failed: {error.stderr.strip()}', file=sys.stderr)
        return 1
    verb = 'Would capture' if args.dry_run else 'Captured'
    for path in add:
        print(f'{verb}: ~/{Path(path).relative_to(home)}')
    for path in forget:
        print(f'{verb} deletion: ~/{Path(path).relative_to(home)}')
    for path in untracked:
        print(f'Not in your dotfiles, so not synced: ~/{Path(path).relative_to(home)} '
              f'(to sync it: chezmoi add ~/{Path(path).relative_to(home)})')
    if hint:
        print(hint)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
