#!/usr/bin/python3
"""Build a scoped Fedora parity report and the exact DNF5 install inputs."""
import argparse
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlsplit

import local_rpms

ROOT = Path(__file__).resolve().parents[1]
FEDORA = ('fedora', 'updates')
FEDORA_CODEC = 'fedora-cisco-openh264'
# Weak dependencies are off as well. This list protects the DNF solver against
# accidental new required dependencies on desktops, login managers or compositors.
DESKTOP_GUARD = [
    'gnome-shell', 'gnome-session*', 'plasma-workspace*', 'kwin*',
    'cosmic-session', 'cosmic-comp', 'cosmic-greeter*', 'gdm', 'plasma-login-manager', 'sddm*',
    'lightdm*', 'ly', 'greetd*', 'sway', 'Hyprland', 'hyprland', 'labwc',
    'weston', 'wayfire', 'xfce4-session', 'xfwm4', 'cinnamon', 'muffin',
    'mate-session-manager', 'marco', 'lxqt-session', 'lxsession',
    'budgie-desktop', 'i3', 'i3-gaps', 'openbox',
]


def read_json(name):
    return json.loads((ROOT / 'inventory' / name).read_text())


def run(argv):
    return subprocess.run(argv, text=True, capture_output=True, timeout=300,
                          env={**os.environ, 'LC_ALL': 'C'}, check=False)


def installed(name):
    return run(['/usr/bin/rpm', '-q', '--quiet', name]).returncode == 0


def desktop_excludes(vendors):
    result = run(['/usr/bin/rpm', '-qa', '--qf', '%{NAME}\n'])
    if result.returncode:
        raise ValueError(result.stderr.strip() or 'Could not list installed RPMs.')
    installed_names = set(result.stdout.splitlines())
    matched_globs = [pattern for pattern in DESKTOP_GUARD if '*' in pattern
                     and any(fnmatchcase(name, pattern) for name in installed_names)]
    excluded = set(DESKTOP_GUARD) - installed_names - set(matched_globs)
    # Expand only guards that overlap with an existing desktop. Allow those
    # installed names to co-upgrade while blocking new variants in the repos.
    if matched_globs:
        candidates = query('fedora', matched_globs, vendors)
        excluded.update(set(candidates) - installed_names)
    if 'nautilus' not in installed_names:
        excluded.add('nautilus')
    return sorted(excluded)


def scope(row, tags, skipped, conditions):
    return (not set(row['tags']).intersection(skipped)
            and (('all' in tags and 'bootstrap' not in row['tags'] and 'stm32' not in row['tags']
                  and 'synology_lab' not in row['tags'])
                 or bool(set(row['tags']).intersection(tags)))
            and (row['activation'] == 'always' or conditions.get(row['activation'], False)))


def version_prefix(row):
    return row['version'][:-1] if row['version'].endswith('.x') else ''


def repository_args(source, vendors):
    if source == 'fedora':
        return [f"--repo={','.join(FEDORA)}"]
    repo = vendors[source]
    name = 'fedora-parity-preview-' + source
    return [f"--repofrompath={name},{repo['url']}", f'--repo={name}',
            f"--setopt={name}.includepkgs={','.join(repo['packages'])}",
            f'--setopt={name}.skip_if_unavailable=False']


def query(source, packages, vendors, runner=run):
    proc = runner(['/usr/bin/dnf5', '--disable-plugin=*',
                   '--setopt=skip_if_unavailable=False', *repository_args(source, vendors),
                   'repoquery', '--available', '--arch=x86_64,noarch',
                   '--queryformat=%{name}\t%{version}\n', *sorted(packages)])
    if proc.returncode:
        raise ValueError(proc.stderr.strip() or f'DNF5 exited {proc.returncode}')
    found = {}
    for line in proc.stdout.splitlines():
        fields = line.split('\t')
        if len(fields) == 2:
            found.setdefault(fields[0], set()).add(fields[1])
    return found


def solve(packages, vendors, excludes, runner=run, *, fedora_repos=FEDORA):
    if not any(packages.values()):
        return
    # A temporary repository has exactly the same allowlist as its real source.
    # Never import keys or execute an RPM transaction while planning.
    args, ids = [], list(fedora_repos)
    for source in sorted(set(packages) - {'fedora'}):
        opts = repository_args(source, vendors)
        args.extend(opt for opt in opts if not opt.startswith('--repo='))
        ids.append('fedora-parity-preview-' + source)
    specs = sorted({spec for values in packages.values() for spec in values})
    proc = runner(['/usr/bin/dnf5', '--disable-plugin=*', '--assumeno',
                   '--setopt=skip_if_unavailable=False', '--setopt=install_weak_deps=False',
                   '--exclude=' + ','.join(excludes), '--repo=' + ','.join(ids),
                   *args, 'install', *specs])
    lines = (proc.stdout + '\n' + proc.stderr).splitlines()
    # DNF5 returns nonzero for a declined transaction. Do not confuse it with a
    # solver error, which never prints a successful summary + user-abort message.
    if proc.returncode and not (
        any(line.strip().startswith('Transaction Summary') for line in lines)
        and any(line.strip().rstrip('.!') == 'Operation aborted by the user' for line in lines)
        and not any('Problem:' in line or line.startswith('Error:') for line in lines)
    ):
        raise ValueError('\n'.join(lines).strip() or f'DNF5 exited {proc.returncode}')
    if any('Skipping packages' in line or 'Problem:' in line for line in lines):
        raise ValueError('\n'.join(lines).strip())


def vendor_conflicts(sources, vendors, path=Path('/etc/yum.repos.d')):
    # Do not silently overwrite a differently configured or duplicate existing
    # source. Files with exactly the managed name, ID and base URL can be adopted.
    import configparser
    conflicts = []
    for file in sorted(path.glob('*.repo')):
        config = configparser.ConfigParser(interpolation=None, strict=True)
        try:
            config.read(file)
        except (OSError, configparser.Error) as exc:
            if sources:
                conflicts.append(f'Cannot audit RPM sources in {file}: {exc}')
            continue
        for source in sources:
            url = vendors[source]['url'].lower()
            hostname = url.split('/')[2]
            for section in config.sections():
                repo = config[section]
                location = ' '.join(repo.get(key, '') for key in ('baseurl', 'metalink', 'mirrorlist')).lower()
                # Google and Microsoft serve unrelated products on the same domains.
                product = {'vscode': 'vscode', 'google-chrome': 'chrome'}.get(source, '')
                same_location = any(candidate.hostname == hostname and product in candidate.path
                                    for candidate in map(urlsplit, location.split()))
                if source != section and not same_location:
                    continue
                known_ids = {source, 'code'} if source == 'vscode' else {source}
                if file.name == source + '.repo' and section in known_ids and len(config.sections()) == 1:
                    baseurl = repo.get('baseurl', '').strip().lower().rstrip('/')
                    if baseurl and baseurl.split('/')[-1] == '$basearch' and source == 'google-chrome':
                        baseurl = baseurl.removesuffix('$basearch') + 'x86_64'
                    if baseurl == url.rstrip('/') and not (repo.get('metalink') or repo.get('mirrorlist')):
                        continue
                conflicts.append(f'{source}: review existing repository [{section}] in {file} before applying')
    return conflicts


def build_report(entries, tags, skip, conditions, *, resolve=True, solve_deps=True,
                 query_fn=query, solve_fn=solve, conflicts_fn=vendor_conflicts,
                 desktop_guard=None, openh264_installed=False):
    vendors = read_json('vendors.json')
    active = [row for row in entries if scope(row, tags, skip, conditions)]
    gaps = [f"{row['id']}: {row['detail']}" for row in active if row['status'] == 'gap']
    report = {'gaps': gaps, 'packages': {}, 'snapper_packages': [], 'vendors': [],
              'active': [row['id'] for row in active], 'excludes': DESKTOP_GUARD}
    local = {row['local_rpm']: row for row in active if row['status'] == 'mapped' and row['provider'] == 'rpm:local'}
    local_database = local_rpms.metadata()
    report['local_rpms'] = sorted(local)
    active_rpms = [row for row in active if row['status'] == 'mapped' and row['provider'].startswith('rpm:')
                   and row['provider'] != 'rpm:local']
    for key, row in local.items():
        spec = local_database[key]
        absent = set(spec['local']) - set(local)
        if absent:
            gaps.append(f"{row['id']}: missing local RPM dependency in the selected scope: {', '.join(sorted(absent))}")
        active_rpms.append({'id': f"{row['id']} (Fedora prerequisites)", 'activation': 'always',
                            'provider': 'rpm:fedora', 'version': 'Fedora 45 current',
                            'packages': list(set(local_rpms.BUILD_PACKAGES) | set(spec['native'])
                                             | set(spec.get('build', ())))})
    for source in sorted({row['provider'].split(':')[1] for row in active_rpms}):
        rows = [row for row in active_rpms if row['provider'] == f'rpm:{source}']
        wanted = {name for row in rows for name in row['packages']}
        if source != 'fedora' and wanted != set(vendors[source]['packages']):
            raise ValueError(f'{source} does not exactly match its RPM allowlist')
        found, why = {}, ''
        if resolve:
            try:
                found = query_fn(source, wanted, vendors)
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                why = str(exc)
        specs = set()
        for row in rows:
            prefix = version_prefix(row)
            missing = [pkg for pkg in row['packages']
                       if resolve and not any(ver.startswith(prefix) for ver in found.get(pkg, ()))]
            if missing:
                suffix = f' ({why})' if why else ''
                gaps.append(f"{row['id']}: {source} has no usable {', '.join(missing)} for {row['version']}{suffix}")
                continue
            row_specs = {f'{pkg}-{prefix}*' if prefix else pkg for pkg in row['packages']}
            if source == 'fedora' and row['activation'] == 'snapper':
                report['snapper_packages'].extend(row_specs)
            else:
                specs.update(row_specs)
        if specs:
            report['packages'][source] = sorted(specs)
        if source != 'fedora':
            report['vendors'].append(source)
    report['snapper_packages'] = sorted(set(report['snapper_packages']))
    # Fedora Firefox requires mozilla-openh264 when the real openh264 RPM is
    # present. Keep the Fedora-supplied codec repo out of unrelated transactions.
    report['fedora_repos'] = list(FEDORA)
    if openh264_installed and 'firefox' in report['packages'].get('fedora', ()):
        report['fedora_repos'].append(FEDORA_CODEC)
    if resolve:
        gaps.extend(conflicts_fn(report['vendors'], vendors))
        if solve_deps:
            packages = {source: list(specs) for source, specs in report['packages'].items()}
            packages.setdefault('fedora', []).extend(report['snapper_packages'])
            try:
                if desktop_guard and (any(packages.values()) or 'appimagelauncher' in report['active']):
                    report['excludes'] = desktop_guard(vendors)
                solve_fn(packages, vendors, report['excludes'], fedora_repos=report['fedora_repos'])
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                gaps.append(f"DNF5 dependency transaction ({', '.join(sorted({s for specs in packages.values() for s in specs}))}): {exc}")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('bootstrap-packages')
    sub.add_parser('inventory')
    preflight = sub.add_parser('preflight')
    preflight.add_argument('--tags', default='all')
    preflight.add_argument('--skip-tags', default='')
    preflight.add_argument('--conditions', default='{}')
    args = parser.parse_args()
    entries = read_json('parity.json')['entries']
    if args.command == 'bootstrap-packages':
        print('\n'.join(sorted({pkg for row in entries if row['id'].startswith('bootstrap:')
                                for pkg in row['packages']})))
    elif args.command == 'inventory':
        for row in entries:
            note = f" — {row['detail']}" if 'detail' in row else ''
            print(f"{row['id']} [{row['activation']}, {row['status']}]: {row['provider']} {row['version']}{note}")
    else:
        try:
            conditions = json.loads(args.conditions)
            result = build_report(entries, set(args.tags.split(',')), set(args.skip_tags.split(',')),
                                  conditions, desktop_guard=desktop_excludes,
                                  openh264_installed=installed('openh264'))
            local_database = local_rpms.metadata()
            for key in result['local_rpms']:
                spec = local_database[key]
                if not local_rpms.installed(key, spec):
                    try:
                        local_rpms.probe_source(spec)
                    except (OSError, ValueError, subprocess.SubprocessError):
                        result['gaps'].append(f'{local_rpms.rpm_name(key)}: pinned source is unavailable from its declared HTTPS archive')
            print(json.dumps(result))
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            parser.exit(1, f'Parity: {exc}\n')


if __name__ == '__main__':
    main()
