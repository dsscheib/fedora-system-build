#!/usr/bin/env python3
"""Print targets that `chezmoi apply` would stop to ask about, read from `chezmoi status` on stdin.

The first status column compares the last state chezmoi wrote with the actual
state; the second compares the actual state with the target. When both are set,
something else changed the target since chezmoi wrote it and chezmoi still wants
to change it, so `chezmoi apply` prompts (and fails with EOF under --no-tty).

Targets built by a modify_ script are the exception: chezmoi reruns the script
on the file as it is now, without asking, so they are left out.

With --explain, print a message instead that shows what changed in each file
(from `chezmoi diff`) and the two commands that settle it. With --skip-captured,
leave out Mise lockfiles that chezmoi_capture.py copies into the dotfiles
before apply runs, so check mode reports what apply would actually do.
"""
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

# A diff line that names or contains a credential is masked: the message lands in
# terminal scrollback, and a local edit can add a token to any dotfile.
SECRET_LINE = re.compile(
    r'(?i)(token|secret|passw(or)?d|passphrase|api[_-]?key|private[_-]?key|credential|bearer|authorization)'
    r'|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_|sk-[A-Za-z0-9_-]{20,}|xox[abprs]-|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}')


def conflicts(status_text):
    """Return target paths whose `chezmoi status` line shows a change on both sides."""
    paths = []
    for line in status_text.splitlines():
        if len(line) < 4 or line[2] != ' ':
            continue
        if line[0] != ' ' and line[1] != ' ':
            paths.append(line[3:])
    return paths


def generated_memory(path):
    """Whether a relative home path is in a machine-local agent memory directory."""
    parts = Path(path).parts
    return (parts[:2] in (('.codex', 'memories'), ('.codex', 'memories_v2')) or
            (len(parts) >= 4 and parts[:2] == ('.claude', 'projects') and parts[3] == 'memory'))


def source_name(path):
    """The source file name chezmoi builds ~/`path` from, or '' if it can't tell."""
    result = subprocess.run(['chezmoi', 'source-path', str(Path(os.environ['HOME']) / path)],
                            text=True, capture_output=True, check=False)
    return Path(result.stdout.strip()).name if result.returncode == 0 else ''


def prompting(paths, lookup=None):
    """Drop targets that a modify_ script builds; chezmoi never prompts for those."""
    lookup = lookup or source_name
    return [path for path in paths if not lookup(path).startswith('modify_')]


DIFF_LINES = 40
# Lines of `chezmoi diff` that describe the file rather than show its contents.
DIFF_HEADERS = ('diff --git', 'index ', '--- ', '+++ ', 'old mode', 'new mode', 'new file mode',
                'deleted file mode', 'similarity', 'rename ')


_CAPTURE_PLAN = None


def captured(path, plan=None):
    """Whether chezmoi_capture.py would copy (or forget) ~/`path` before apply.

    Asks the capture script for the paths it would actually handle, not just
    whether `path` is in the Mise locks directory: a permissions-only change to a
    folder, for example, is in that directory but isn't captured, so apply still stops.
    """
    global _CAPTURE_PLAN
    home = Path(os.environ['HOME'])
    if plan is None:
        if _CAPTURE_PLAN is None:
            import chezmoi_capture
            add, forget, _, _ = chezmoi_capture.plan(home)
            _CAPTURE_PLAN = [Path(p) for p in add + forget]
        plan = _CAPTURE_PLAN
    target = home / path
    return any(target == p or target.is_relative_to(p) for p in plan)


def chezmoi_diff(path):
    """What `chezmoi apply` would change in ~/`path`, or None if chezmoi can't say."""
    result = subprocess.run(['chezmoi', 'diff', '--no-pager', '--color', 'false',
                             str(Path(os.environ['HOME']) / path)],
                            text=True, capture_output=True, check=False)
    return result.stdout if result.returncode == 0 else None


def world_readable(path):
    """Whether ~/`path` on disk is readable by every account (so printing it reveals nothing new).

    The file must be readable by others, and every folder above it searchable by
    others: a 0644 file in a 0700 folder is private too.
    """
    target = Path(os.environ['HOME']) / path
    try:
        if not os.stat(target).st_mode & 0o004:
            return False
        return all(os.stat(folder).st_mode & 0o001 for folder in target.parents)
    except OSError:
        return False


def describe(path, diff_text, source, readable=None):
    """Lines describing one changed file: what changed, and the two ways out."""
    target = f'~/{path}'
    lines = [target]
    readable = world_readable(path) if readable is None else readable
    # Contents are shown only for plain, world-readable dotfiles: anything else may hold
    # a secret that no pattern can recognize, and this message lands in scrollback.
    if not source:
        lines.append(f"  (Couldn't tell how your dotfiles build it, so not shown here. See it with: chezmoi diff {target})")
    elif 'encrypted_' in source:
        lines.append(f'  (Encrypted in your dotfiles, so not shown here. See it with: chezmoi diff {target})')
    elif 'private_' in source or not readable:
        # Judged by the dotfiles source and by the file on disk: a file only you can read
        # may hold a secret no pattern recognizes.
        lines.append(f'  (A private file, so not shown here. See it with: chezmoi diff {target})')
    elif source.endswith('.tmpl'):
        # Templates often pull secrets from a password manager or Chezmoi data.
        lines.append(f'  (Built from a template that may hold secrets, so not shown here. '
                     f'See it with: chezmoi diff {target})')
    elif diff_text is None:
        lines.append(f"  (Couldn't show the difference. See it with: chezmoi diff {target})")
    else:
        body = []
        for line in diff_text.splitlines():
            if line.startswith(DIFF_HEADERS):
                continue
            if line.startswith('@@'):
                body.append('  ...')
            elif SECRET_LINE.search(line):
                body.append(f'  {line[:1]}(line hidden: it looks like it holds a secret)')
            else:
                body.append(f'  {line}')
        if not any(line.strip() not in ('', '...') for line in body):
            lines.append('  (Only its permissions differ.)')
        else:
            lines.extend(body[:DIFF_LINES])
            if len(body) > DIFF_LINES:
                lines.append(f'  ... and {len(body) - DIFF_LINES} more lines. See them all with: chezmoi diff {target}')
    lines.append(f'  Drop the local change and use your dotfiles: chezmoi apply --force {target}')
    lines.append(f'  Keep the local change and save it to your dotfiles: chezmoi re-add {target}')
    return lines


def explain(paths, diff=None, lookup=None, readable=None):
    """A message that shows what changed in each file and how to settle it."""
    paths = tuple(paths)
    diff = diff or chezmoi_diff
    lookup = lookup or source_name
    lines = ["'chezmoi apply' would stop to ask about these files, because something on this "
             "computer changed them after Chezmoi last wrote them."]
    show_diffs = any(not generated_memory(path) for path in paths)
    if show_diffs:
        lines.append("In each difference below, '-' lines are in the file now and would be removed, "
                     "and '+' lines would be added.")
    lines.append('')
    for path in paths:
        if generated_memory(path):
            lines.extend([f'~/{path}', '  Generated memory belongs on this machine. Back it up, then stop managing it '
                          'with Chezmoi and keep the home copy.'])
        else:
            lines.extend(describe(path, diff(path), lookup(path), readable=readable(path) if readable else None))
        lines.append('')
    if show_diffs:
        lines.append('For other dotfiles, check whether the local change was intentional before choosing which '
                     'version to keep. Then run this again.')
    return '\n'.join(lines)


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if any(a not in ('--explain', '--skip-captured') for a in args):
        raise SystemExit('Usage: chezmoi status | chezmoi_conflicts.py [--explain] [--skip-captured]')
    paths = prompting(conflicts(sys.stdin.read()))
    if '--skip-captured' in args:
        paths = [path for path in paths if not captured(path)]
    if '--explain' in args:
        if paths:
            print(explain(paths))
        return 0
    for path in paths:
        print(path)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
