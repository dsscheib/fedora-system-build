#!/usr/bin/python3
"""Install Dropbox's Fedora CLI and vendor daemon without the Nautilus extension."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

from st_assets import extract_tar
from vendor_assets import download, run, verify_file

CLI = '.local/bin/dropbox'
ICON = '.local/share/icons/hicolor/256x256/apps/dropbox-fedora-workstation.png'
DAEMON = '.dropbox-dist/dropboxd'


def stage(home, rpm_url, rpm_sha, daemon_url, daemon_sha, key_url, fingerprint, *, check=False):
    home = Path(home)
    existing_cli = home / CLI
    dist = home / '.dropbox-dist'
    daemon = home / DAEMON
    icon = home / ICON
    marker = home / '.local/state/fedora-workstation/dropbox-fedora-cli.sha256'
    if dist.is_symlink() or (dist.exists() and not os.access(daemon, os.X_OK)):
        raise ValueError('Refusing to replace an existing linked or incomplete Dropbox distribution')
    old_hash = marker.read_text().strip() if marker.is_file() else ''
    if existing_cli.is_symlink():
        raise ValueError('Refusing to replace an existing Dropbox CLI symlink')
    if existing_cli.exists() and not old_hash:
        raise ValueError('Refusing to replace a Dropbox CLI outside this provisioner')
    if old_hash == rpm_sha and existing_cli.is_file() and daemon.is_file() and icon.is_file():
        print('Unchanged Dropbox')
        return
    if check:
        print('Would change Dropbox')
        return
    with tempfile.TemporaryDirectory(dir=home, prefix='.dropbox-fedora-stage-') as workdir:
        work = Path(workdir)
        key, rpm, archive = (work / s for s in ['key.asc', 'dropbox.rpm', 'daemon.tgz'])
        db, gpg = work / 'rpmdb', work / 'gnupg'
        db.mkdir(mode=0o700)
        gpg.mkdir(mode=0o700)
        if old_hash != rpm_sha or not existing_cli.is_file() or not icon.is_file():
            download(key_url, key)
            output = run('gpg', '--no-options', '--batch', '--homedir', gpg, '--with-colons', '--show-keys', key)
            fprs = [line.split(':')[9] for line in output.splitlines() if line.startswith('fpr:')]
            if fprs != [fingerprint]:
                raise ValueError('Dropbox key fingerprint mismatch')
            download(rpm_url, rpm)
            verify_file(rpm, rpm_sha)
            run('rpmkeys', '--dbpath', db, '--import', key)
            sig = run('rpmkeys', '--dbpath', db, '--checksig', '--verbose', rpm)
            if not any('signature' in line.lower() and line.rstrip().endswith(': OK') and fingerprint.lower() in line.lower()
                       for line in sig.splitlines()):
                raise ValueError('Dropbox RPM did not carry the expected verified signature: ' + sig)
            # Read only the Fedora CLI and icon, not the package's extension or scripts.
            for member, out in (('./usr/bin/dropbox', work / 'cli'),
                                ('./usr/share/icons/hicolor/256x256/apps/dropbox.png', work / 'icon')):
                with out.open('wb') as stream, tempfile.TemporaryFile() as cpio:
                    run('rpm2cpio', rpm, stdout=cpio)
                    cpio.seek(0)
                    subprocess.run(['cpio', '--extract', '--to-stdout', '--quiet', member],
                                   stdin=cpio, stdout=stream, stderr=subprocess.PIPE, check=True)
                if not out.stat().st_size:
                    raise ValueError('Missing approved file in Dropbox Fedora RPM: ' + member)
            if not (work / 'cli').read_bytes().startswith(b'#!'):
                raise ValueError('Unexpected Dropbox Fedora CLI format')
        if not daemon.exists():
            download(daemon_url, archive)
            verify_file(archive, daemon_sha)
            with tarfile.open(archive) as source:
                extract_tar(source, work / 'daemon')
            payload = work / 'daemon/.dropbox-dist'
            if not os.access(payload / 'dropboxd', os.X_OK):
                raise ValueError('Dropbox daemon archive has no executable launcher')
            payload.rename(dist)
        if (work / 'cli').exists():
            for source, dest, mode in ((work / 'cli', existing_cli, 0o755), (work / 'icon', icon, 0o644)):
                dest.parent.mkdir(parents=True, exist_ok=True)
                source.chmod(mode)
                source.replace(dest)
            marker.parent.mkdir(parents=True, exist_ok=True)
            (work / 'state').write_text(rpm_sha + '\n')
            (work / 'state').replace(marker)
    print('Changed Dropbox')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('rpm_url')
    parser.add_argument('rpm_sha')
    parser.add_argument('daemon_url')
    parser.add_argument('daemon_sha')
    parser.add_argument('key_url')
    parser.add_argument('fingerprint')
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error('Dropbox must be installed as the target user')
    try:
        stage(Path.home(), args.rpm_url, args.rpm_sha, args.daemon_url, args.daemon_sha,
              args.key_url, args.fingerprint, check=args.check)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f'Dropbox staging: {exc}', file=sys.stderr)
        if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
            print(exc.stderr.decode(errors='replace').strip(), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
