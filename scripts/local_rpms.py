#!/usr/bin/python3
"""Build Fedora-local RPMs from pinned upstream sources or Pop package data."""
import argparse
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import tempfile

from st_assets import extract_tar
from vendor_assets import download, run, verify_file

INVENTORY = Path(__file__).resolve().parents[1] / 'inventory/local-rpms.json'
SNAPPER_PATCH = INVENTORY.parents[1] / 'resources/snapper-gui-fedora.patch'
UBUNTU_ARCHIVE = 'https://archive.ubuntu.com/ubuntu/'
BUILD_PACKAGES = ('rpm-build', 'binutils', 'python3')
FIELD = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.+-]*')
PATH_FIELD = re.compile(r'[A-Za-z0-9_.+/@,-]+')
DATA_MEMBER = re.compile(r'data\.tar(?:\.(?:gz|xz|bz2|zst))?')


def metadata():
    return json.loads(INVENTORY.read_text())


def rpm_name(key):
    return 'fedora-workstation-' + key


def url_for(entry):
    path = entry['archive']
    if entry.get('origin') == 'gnu':
        if not re.fullmatch(r'gdb/gdb-\d+\.\d+(?:\.\d+)?\.tar\.xz', path):
            raise ValueError(f'Unexpected GNU source path: {path}')
        return 'https://ftp.gnu.org/gnu/' + path
    if not re.fullmatch(r'pool/(?:main|universe)/[A-Za-z0-9_.+/~-]+\.deb', path) or '..' in PurePosixPath(path).parts:
        raise ValueError(f'Unexpected Ubuntu archive path: {path}')
    return UBUNTU_ARCHIVE + path


def probe_source(entry):
    for source in (entry, *([entry['isl']] if 'isl' in entry else [])):
        subprocess.run(['/usr/bin/curl', '--head', '--fail', '--silent', '--show-error', '--location',
                        '--proto', '=https', '--proto-redir', '=https', '--connect-timeout', '8',
                        '--max-time', '15', '--output', '/dev/null', '--', url_for(source)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=20)


def package_tuple(key, entry):
    return (rpm_name(key), entry['version'], entry['release'], entry['arch'])


def installed(key, entry):
    proc = subprocess.run(['/usr/bin/rpm', '-q', '--qf', '%{NAME}\t%{VERSION}\t%{RELEASE}\t%{ARCH}\n', rpm_name(key)],
                          capture_output=True, text=True, check=False)
    return proc.returncode == 0 and [line.split('\t') for line in proc.stdout.splitlines()] == [list(package_tuple(key, entry))]


def allowed_payload_path(path, entry):
    return path in entry['exact'] or any(path.startswith(prefix) for prefix in entry['prefixes'])


def extract_payload(deb, entry, directory, extracted):
    verify_file(deb, entry['sha256'])
    members = [name for name in run('/usr/bin/ar', 't', deb).splitlines() if DATA_MEMBER.fullmatch(name)]
    if len(members) != 1:
        raise ValueError(f'{deb.name} does not have exactly one Debian data archive')
    data = directory / members[0]
    with data.open('wb') as stream:
        # The control archive is never extracted, and no Debian installer is used.
        run('/usr/bin/ar', 'p', deb, members[0], stdout=stream)
    with tarfile.open(data, 'r:*') as archive:
        def allowed_members():
            for member in archive:
                path = PurePosixPath(member.name)
                if path.is_absolute() or '..' in path.parts or (path.parts and path.parts[0] != 'usr'):
                    raise ValueError(f'Out-of-scope archive path: {member.name}')
                # Directory entries are not required by tarfile for extraction.
                if (member.isdir() or str(path).startswith('usr/share/lintian/overrides/')
                        or str(path) in entry.get('ignore', ())):
                    continue
                if not PATH_FIELD.fullmatch(str(path)) or not allowed_payload_path(str(path), entry):
                    raise ValueError(f'Unexpected package content: {member.name}')
                if not (member.isfile() or member.issym() or member.islnk()):
                    raise ValueError(f'Unsupported package entry: {member.name}')
                if member.islnk():
                    target = PurePosixPath(member.linkname)
                    if target.is_absolute() or '..' in target.parts or not allowed_payload_path(str(target), entry):
                        raise ValueError(f'Out-of-scope archive hardlink: {member.name}')
                yield member

        # Use the existing safety checks for tar links and modes in the private build tree.
        extract_tar(archive, extracted, members=allowed_members())
    for item in extracted.rglob('*'):
        if item.is_symlink() and (not item.exists() or not item.resolve().is_relative_to(extracted.resolve())):
            raise ValueError(f'Unresolved package symlink: {item.relative_to(extracted)}')


def snapper_python_layout(payload, purelib):
    purelib = PurePosixPath(purelib)
    if not re.fullmatch(r'/usr/lib/python3\.\d+/site-packages', str(purelib)):
        raise ValueError(f'Unexpected Fedora system Python site directory: {purelib}')
    original = payload / 'usr/lib/python3/dist-packages'
    run('/usr/bin/patch', '--batch', '--forward', '--fuzz=0', '-p1', '-d', original, '-i', SNAPPER_PATCH)
    target = payload / str(purelib).lstrip('/')
    target.parent.mkdir(parents=True, exist_ok=True)
    original.rename(target)
    original.parent.rmdir()
    run('/usr/bin/desktop-file-validate', payload / 'usr/share/applications/snapper-gui.desktop')


def python_purelib():
    return sysconfig.get_path('purelib', vars={'base': '/usr', 'platbase': '/usr'})


def source_file(entry, work, sources):
    path = work / PurePosixPath(entry['archive']).name
    if sources is None:
        download(url_for(entry), path)
    else:
        shutil.copyfile(sources / path.name, path)
    return path


def add_private_isl(entry, work, payload, sources):
    # Fedora's ISL has a different SONAME. Keep the matching baseline library
    # private to the three compiler programs which actually link against it.
    companion = work / 'isl'
    companion.mkdir()
    source = source_file(entry['isl'], companion, sources)
    tree = companion / 'payload'
    extract_payload(source, entry['isl'], companion, tree)
    gcc = payload / 'usr/lib/gcc/riscv64-unknown-elf' / entry['version']
    (tree / 'usr/lib/x86_64-linux-gnu').rename(gcc / 'workstation-libs')
    (tree / 'usr/share/doc/libisl23').rename(payload / 'usr/share/doc/gcc-riscv64-unknown-elf/isl')
    for executable in ('cc1', 'cc1plus', 'lto1'):
        path = gcc / executable
        if ('libisl.so.23' not in run('/usr/bin/patchelf', '--print-needed', path).splitlines()
                or run('/usr/bin/patchelf', '--print-rpath', path).strip()):
            raise ValueError(f'Unexpected loader metadata in {executable}')
        run('/usr/bin/patchelf', '--set-rpath', '$ORIGIN/workstation-libs', path)


def build_avr_gdb(source, entry, work, payload):
    verify_file(source, entry['sha256'])
    sources = work / 'source'
    with tarfile.open(source) as archive:
        extract_tar(archive, sources)
    upstream = sources / f"gdb-{entry['version']}"
    obj = work / 'objects'
    install = work / 'install'
    obj.mkdir()

    def execute(argv, **env):
        subprocess.run(argv, cwd=obj, stdout=sys.stderr, check=True, env={**os.environ, **env})

    # GDB 15.1's bundled readline uses pre-C23 function declarations.
    execute([str(upstream / 'configure'), '--target=avr', '--prefix=/usr',
             '--with-gdb-datadir=/usr/share/avr-gdb', '--with-python=/usr/bin/python3.14',
             '--disable-werror', '--disable-gdbserver', '--disable-gprof', '--disable-gas',
             '--disable-gold', '--disable-ld', '--disable-binutils', '--disable-nls',
             '--disable-source-highlight', '--without-babeltrace', '--without-guile',
             '--without-debuginfod'], CFLAGS='-std=gnu17 -O2 -g0', CXXFLAGS='-O2 -g0')
    jobs = f'-j{max(1, min(4, len(os.sched_getaffinity(0))))}'
    execute(['/usr/bin/make', jobs, 'all-gdb', 'all-sim'])
    execute(['/usr/bin/make', jobs, f'DESTDIR={install}', 'install-gdb', 'install-sim'])
    for relative in ('usr/bin/avr-gdb', 'usr/bin/avr-gdb-add-index', 'usr/bin/avr-run', 'usr/share/avr-gdb'):
        dest = payload / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        (install / relative).rename(dest)
    for path in (install / 'usr/share/man/man1').glob('avr-*.1'):
        dest = payload / path.relative_to(install)
        dest.parent.mkdir(parents=True, exist_ok=True)
        path.rename(dest)
    license_dir = payload / 'usr/share/licenses/fedora-workstation-avr-gdb'
    license_dir.mkdir(parents=True)
    shutil.copy2(upstream / 'COPYING3', license_dir)
    execute([str(payload / 'usr/bin/avr-gdb'), '-batch', '-nx',
             '--data-directory=' + str(payload / 'usr/share/avr-gdb'),
             '-ex', 'set architecture avr:5',
             '-ex', 'python import gdb; assert gdb.VERSION == "15.1"'], PYTHONDONTWRITEBYTECODE='1')


def build_spec(key, entry, payload):
    name, version, release, arch = package_tuple(key, entry)
    if not all(FIELD.fullmatch(field) for field in (name, version, release)) or arch not in {'noarch', 'x86_64'}:
        raise ValueError(f'Invalid RPM metadata for {key}')
    if any(re.search(r'[%\r\n]', entry[field]) for field in ('summary', 'license')):
        raise ValueError(f'Invalid RPM text for {key}')
    if not all(FIELD.fullmatch(dep) for dep in (*entry['native'], *entry['local'])):
        raise ValueError(f'Invalid RPM dependency for {key}')
    files = []
    for path in sorted(payload.rglob('*')):
        relative = str(path.relative_to(payload))
        if not PATH_FIELD.fullmatch(relative):
            raise ValueError(f'Invalid RPM file-list entry: {relative}')
        if path.is_dir() and not path.is_symlink():
            if relative not in entry.get('dirs', ()) and not any(
                    relative.startswith(directory + '/') for directory in entry.get('dirs', ())):
                continue
            marker = '%dir '
        else:
            marker = '%license ' if path.name in {'COPYING3', 'copyright'} else ''
        files.append(f'{marker}/{relative}')
    if not files:
        raise ValueError(f'No RPM payload for {key}')
    requires = [f'Requires: {dep}' for dep in entry['native']]
    requires += [f'Requires: {rpm_name(dep)}' for dep in entry['local']]
    if key == 'snapper-gui':
        requires.append('Requires: python(abi) = ' + f'{sys.version_info.major}.{sys.version_info.minor}')
    return f'''%global _build_id_links none
%global __spec_install_post %{{nil}}
%global _binary_payload w6.zstdio
Name: {name}
Version: {version}
Release: {release}
Summary: {entry['summary']}
License: {entry['license']}
URL: {url_for(entry)}
AutoReqProv: no
{f'BuildArch: {arch}' if arch == 'noarch' else ''}
{chr(10).join(requires)}

%description
Local Fedora workstation RPM built from the SHA-256-pinned upstream release or
Pop!_OS baseline package data. This is not a Fedora Project package.

%install
mkdir -p "%{{buildroot}}"
cp -a "$WORKSTATION_RPM_PAYLOAD/usr" "%{{buildroot}}/"

%files
{chr(10).join(files)}
'''


def build(key, entry, output, sources=None):
    with tempfile.TemporaryDirectory(prefix=f'{key}-', dir=output) as directory:
        work = Path(directory)
        source = source_file(entry, work, sources)
        payload = work / 'payload'
        if key == 'avr-gdb':
            build_avr_gdb(source, entry, work, payload)
        else:
            extract_payload(source, entry, work, payload)
        if 'isl' in entry:
            add_private_isl(entry, work, payload, sources)
        if key == 'snapper-gui':
            purelib = python_purelib()
            snapper_python_layout(payload, purelib)
            entry = {**entry, 'dirs': [*entry['dirs'],
                                      *(purelib.lstrip('/') + '/' + name for name in
                                        ('snappergui', 'snappergui-0.1.egg-info'))]}
        spec = work / 'local.spec'
        spec.write_text(build_spec(key, entry, payload))
        # RPM-build macros and helpers come from Fedora packages. This fixed
        # spec copies the staged data. It never executes the files it packages.
        subprocess.run(['/usr/bin/rpmbuild', '-bb', '--define', f'_topdir {work}/top',
                        '--define', f'_builddir {work}',
                        '--define', f'_rpmdir {work}/rpm',
                        '--target', 'x86_64', str(spec)], cwd=work, stdout=sys.stderr, check=True,
                       env={**os.environ, 'WORKSTATION_RPM_PAYLOAD': str(payload)})
        packages = list((work / 'rpm').glob('*/*.rpm'))
        if len(packages) != 1:
            raise ValueError(f'Expected one local RPM for {key}')
        identity = run('/usr/bin/rpm', '-qp', '--qf', '%{NAME}\t%{VERSION}\t%{RELEASE}\t%{ARCH}', packages[0])
        if identity.split('\t') != list(package_tuple(key, entry)):
            raise ValueError(f'Unexpected RPM identity: {identity}')
        result = output / packages[0].name
        packages[0].replace(result)
        return result


def main():
    database = metadata()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['installed', 'build'])
    parser.add_argument('packages', nargs='+', choices=database)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--sources', type=Path, help='use cached archives with the same required checksums')
    args = parser.parse_args()
    try:
        keys = list(dict.fromkeys(args.packages))
        if args.action == 'installed':
            print(json.dumps([key for key in keys if not installed(key, database[key])]))
            return
        if os.geteuid() == 0:
            raise ValueError('Build local RPMs as an unprivileged user')
        if args.output is None or not args.output.is_dir() or args.output.is_symlink():
            raise ValueError('Expected an existing private RPM output directory')
        output = args.output.resolve()
        mode = output.stat()
        if mode.st_uid != os.geteuid() or mode.st_mode & 0o077:
            raise ValueError('Expected RPM output directory owned and accessible only by the caller')
        print(json.dumps([str(build(key, database[key], output, args.sources)) for key in keys]))
    except (OSError, subprocess.CalledProcessError, ValueError, tarfile.TarError) as exc:
        parser.exit(1, f'Local RPMs: {exc}\n')


if __name__ == '__main__':
    main()
