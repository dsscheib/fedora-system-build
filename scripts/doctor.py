#!/usr/bin/python3
"""Show host support, repository restrictions, and checked-in rollout gaps."""
import argparse
import configparser
from pathlib import Path
import platform
import shutil
import sys

import fedora_boot
import parity


def audit_vendors(directory=Path('/etc/yum.repos.d')):
    vendors = parity.read_json('vendors.json')
    issues = parity.vendor_conflicts(vendors, vendors, directory)
    for name, vendor in vendors.items():
        file = directory / (name + '.repo')
        if not file.exists():
            continue
        config = configparser.ConfigParser(interpolation=None)
        try:
            config.read(file)
            cfg = config[name]
            expected = f'file:///etc/pki/rpm-gpg/RPM-GPG-KEY-workstation-{name}'
            if (set(cfg.get('includepkgs', '').replace(',', ' ').split()) != set(vendor['packages'])
                or not cfg.getboolean('gpgcheck', fallback=False)
                or cfg.get('gpgkey') != expected or not Path(expected.removeprefix('file://')).is_file()):
                issues.append(f'{name}: RPM signature checking, local key, or allowlist differs from managed configuration')
        except (KeyError, ValueError, configparser.Error) as exc:
            issues.append(f'{name}: {exc}')
    return issues


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--audit-vendors', action='store_true', help='fail if a vendor source is not scoped as expected')
    args = parser.parse_args()
    issues = audit_vendors()
    for issue in issues:
        print(f'RPM repo issue — {issue}', file=sys.stderr)
    if args.audit_vendors:
        return bool(issues)
    machine = platform.freedesktop_os_release()
    print(f"Host: {machine.get('PRETTY_NAME', 'unknown')} {platform.machine()}")
    if (machine.get('ID') != 'fedora' or machine.get('VERSION_ID') != '45'
            or platform.machine() != 'x86_64' or Path('/run/ostree-booted').exists()):
        print('Supported target: traditional Fedora 45 x86_64.')
    for tool in ('mise', 'uv', 'ansible-playbook', 'dnf5', 'podman', 'flatpak', 'gh'):
        print(f'{tool}: {shutil.which(tool) or "not installed"}')
    try:
        status = fedora_boot.root_status()
        print('Snapshots: ' + ('compatible mounted root' if status['ok'] else status['reason']))
    except PermissionError:
        print('Snapshots: insufficient permissions to inspect existing Snapper configuration; use mise run plan.')
    rows = parity.read_json('parity.json')['entries']
    for row in rows:
        if row['status'] == 'gap':
            print(f"{row['id']} [{row['activation']}]: {row['detail']}")
    print('Run mise run plan on Fedora to check host-specific RPM versions and dependencies.')
    return bool(issues)


if __name__ == '__main__':
    sys.exit(main())
