#!/usr/bin/python3
"""Staged artifact handlers that never invoke upstream package managers."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import tarfile
from urllib.parse import urlsplit

from st_assets import extract_tar

MOZILLA = 'https://archive.mozilla.org/pub/devedition/releases'
MOZILLA_FINGERPRINT = '14F26682D0916CDD81E37B6D61B7B526D98F0353'
MOZILLA_KEY = 'https://archive.mozilla.org/pub/firefox/nightly/latest-mozilla-central/KEY'
MOZILLA_LATEST = 'https://download.mozilla.org/?product=firefox-devedition-latest-ssl&os=linux64&lang=en-US'
MOZILLA_PATH = re.compile(r'/pub/devedition/releases/(\d+\.\d+b\d+)/linux-x86_64/en-US/firefox-\1\.tar\.xz')


def run(*args, stdout=None):
    result = subprocess.run([str(arg) for arg in args], check=True, stdout=stdout or subprocess.PIPE,
                            stderr=subprocess.PIPE)
    return result.stdout.decode().strip() if stdout is None else ''


def curl(*args):
    return run('curl', '--proto', '=https', '--proto-redir', '=https', '--tlsv1.2',
               '--fail', '--silent', '--show-error', '--location', '--retry', '2',
               '--connect-timeout', '15', '--max-time', '600', *args)


def latest_developer():
    target = urlsplit(curl('--head', '--output', '/dev/null', '--write-out', '%{url_effective}', MOZILLA_LATEST))
    match = MOZILLA_PATH.fullmatch(target.path)
    if (target.scheme != 'https' or target.netloc not in
        {'archive.mozilla.org', 'download-installer.cdn.mozilla.net', 'ftp.mozilla.org'}
        or not match or target.query or target.fragment):
        raise ValueError('Unexpected Mozilla Developer Edition release URL')
    return match[1]


def verify_file(path, checksum, algo='sha256'):
    if not re.fullmatch('[0-9a-f]{' + str(hashlib.new(algo).digest_size * 2) + '}', checksum):
        raise ValueError('Missing or invalid upstream checksum')
    with Path(path).open('rb') as stream:
        if hashlib.file_digest(stream, algo).hexdigest() != checksum:
            raise ValueError(f'Checksum mismatch for {Path(path).name}')


def download(url, target):
    split = urlsplit(url)
    if split.scheme != 'https' or not split.hostname or split.username or split.password:
        raise ValueError('Expected a credential-free HTTPS artifact URL')
    curl('--output', target, '--', url)


def signed_mozilla_sums(base, work):
    gpg_home = work / 'gpg'
    gpg_home.mkdir(mode=0o700)
    key, sums, sig = (work / name for name in ('KEY', 'SHA512SUMS', 'SHA512SUMS.asc'))
    download(MOZILLA_KEY, key)
    gp = ['gpg', '--no-options', '--batch', '--homedir', gpg_home]
    records = [line.split(':') for line in run(*gp, '--with-colons', '--show-keys', key).splitlines()]
    fingerprints = [records[i + 1][9] for i, fields in enumerate(records[:-1])
                    if fields[0] == 'pub' and records[i + 1][0] == 'fpr']
    if fingerprints != [MOZILLA_FINGERPRINT]:
        raise ValueError('Mozilla release key primary fingerprint mismatch')
    run(*gp, '--import', key)
    download(base + '/SHA512SUMS', sums)
    download(base + '/SHA512SUMS.asc', sig)
    status = run(*gp, '--status-fd', '1', '--verify', sig, sums)
    if not any(record.startswith('[GNUPG:] VALIDSIG ') and record.split()[-1] == MOZILLA_FINGERPRINT
               for record in status.splitlines()):
        raise ValueError('Mozilla archive manifest signature did not match the pinned primary key')
    return sums.read_text()


def mozilla_checksum(sums, path):
    matches = [line.split()[0] for line in sums.splitlines()
               if len(line.split()) == 2 and line.split()[1].lstrip('*') == path]
    if len(matches) != 1:
        raise ValueError('Developer Edition artifact missing or duplicated in Mozilla signed manifest')
    return matches[0]


def developer(root, *, check=False, version=None):
    active = root / 'current'
    if check:
        print('Installed Developer Edition: ' + (Path(os.readlink(active)).name if active.is_symlink() else 'no'))
        return
    version = version or latest_developer()
    if not re.fullmatch(r'\d+\.\d+b\d+', version):
        raise ValueError('Expected a Mozilla Developer Edition beta release version')
    target = root / version
    launcher = target / 'firefox' / 'firefox'
    if target.is_symlink() or (target.exists() and not launcher.is_file()):
        raise ValueError(f'Refusing to replace incomplete or linked release: {target}')
    changed = False
    if not launcher.is_file():
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.stage-', dir=root) as tmp:
            work = Path(tmp)
            base = f'{MOZILLA}/{version}'
            artifact = f'linux-x86_64/en-US/firefox-{version}.tar.xz'
            expected = mozilla_checksum(signed_mozilla_sums(base, work), artifact)
            downloaded = work / 'firefox.tar.xz'
            download(f'{base}/{artifact}', downloaded)
            verify_file(downloaded, expected, 'sha512')
            dest = work / 'unpacked'
            with tarfile.open(downloaded) as archive:
                extract_tar(archive, dest)
            executable = dest / 'firefox' / 'firefox'
            if executable.is_symlink() or not executable.is_file() or not os.access(executable, os.X_OK):
                raise ValueError('Firefox archive is missing its executable')
            conf = dest / 'firefox' / 'defaults' / 'pref' / 'channel-prefs.js'
            if not conf.is_file() or not re.search(r'["\']app.update.channel["\']\s*,\s*["\']aurora["\']', conf.read_text()):
                raise ValueError('Verified archive is not the Firefox aurora (Developer Edition) channel')
            dest.rename(target)
            changed = True
    if active.exists() and not active.is_symlink():
        raise ValueError(f'Refusing to overwrite {active}')
    if not active.is_symlink() or os.readlink(active) != version:
        with tempfile.TemporaryDirectory(prefix='.link-', dir=root) as tmp:
            link = Path(tmp) / 'current'
            link.symlink_to(version)
            link.replace(active)
        changed = True
    print(f"{'Changed' if changed else 'Unchanged'} Firefox Developer Edition {version}")


def extract_synology(deb, expected, destination):
    verify_file(deb, expected)
    entries = run('ar', 't', deb).splitlines()
    member = [name for name in entries if re.fullmatch(r'data\.tar(?:\.(?:gz|xz|bz2|zst))?', name)]
    if len(member) != 1:
        raise ValueError('Expected one data archive in verified Synology package')
    # ar p reads only data.tar.*; do not extract control.tar.* or execute scripts.
    if destination.exists() or destination.is_symlink():
        raise ValueError(f'Synology lab destination already exists: {destination}')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.stage-', dir=destination.parent) as tmp:
        work = Path(tmp)
        data = work / member[0]
        with data.open('wb') as output:
            run('ar', 'p', deb, member[0], stdout=output)
        tree = work / 'unpacked'
        with tarfile.open(data) as archive:
            extract_tar(archive, tree)
        app = tree / 'opt/Synology/SynologyDrive'
        launcher = app / 'bin/launcher'
        desktop = tree / 'usr/share/applications/synology-drive.desktop'
        if not launcher.is_file() or launcher.is_symlink() or not os.access(launcher, os.X_OK) or not desktop.is_file():
            raise ValueError('Unexpected Synology Drive package layout')
        args = next((line.removeprefix('Exec=') for line in desktop.read_text().splitlines()
                     if line.startswith('Exec=')), '')
        original, *options = shlex.split(args) if args else ('',)
        if options not in ([], ['start']):
            raise ValueError('Unexpected Synology launcher options')
        if original not in ('/usr/bin/synology-drive', 'synology-drive', str('/opt/Synology/SynologyDrive/bin/launcher')):
            raise ValueError('Review unexpected Synology entrypoint: ' + original)
        # Keep a lab wrapper separate from the desktop session and use the
        # bundled libraries as installed under the original relative layout.
        wrapper = app / 'run-fedora-lab'
        wrapper.write_text('#!/bin/bash\nset -euo pipefail\nbase=$(cd -- "$(dirname -- "$0")" && pwd)\n'
                           'cd -- "$base"\n'
                           'export LD_LIBRARY_PATH="$base/lib"\n'
                           'exec "$base/bin/launcher" "$@"\n')
        wrapper.chmod(0o755)
        app.rename(destination)
    print(f'Staged Synology Drive data at {destination}. Launcher: {destination / wrapper.name}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    ff = sub.add_parser('developer')
    ff.add_argument('root', type=Path)
    ff.add_argument('--check', action='store_true')
    ff.add_argument('--version')
    syn = sub.add_parser('synology')
    syn.add_argument('destination', type=Path)
    syn.add_argument('sha256')
    origin = syn.add_mutually_exclusive_group(required=True)
    origin.add_argument('--artifact', type=Path)
    origin.add_argument('--url')
    args = parser.parse_args()
    try:
        if os.geteuid() == 0:
            raise ValueError('Stage these vendor applications as the target user, not root')
        if args.action == 'developer':
            developer(args.root, check=args.check, version=args.version)
        elif args.artifact:
            extract_synology(args.artifact, args.sha256, args.destination)
        else:
            with tempfile.TemporaryDirectory(prefix='fedora-synology-') as tmp:
                deb = Path(tmp) / 'synology-drive.deb'
                download(args.url, deb)
                extract_synology(deb, args.sha256, args.destination)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f'Artifact verification/staging failed: {exc}', file=sys.stderr)
        if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
            print(exc.stderr.decode(errors='replace').strip(), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
