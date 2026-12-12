#!/usr/bin/python3
"""Conservative Snapper, BLS recovery and hibernation helpers for Fedora."""
import argparse
import fcntl
import filecmp
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile

SNAPSHOTS = Path('/.snapshots')
BOOT = Path('/boot')
BLS = BOOT / 'loader/entries'
FSTAB = Path('/etc/fstab')
CMDLINE = Path('/etc/kernel/cmdline')
RESUME_CONF = Path('/etc/dracut.conf.d/60-fedora-workstation-resume.conf')
RESUME_CONTENT = 'add_dracutmodules+=" resume "\n'
SAFE = re.compile(r'[A-Za-z0-9._+-]+')
UUID = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')


def command(*args):
    return subprocess.run([str(a) for a in args], check=True, text=True,
                          capture_output=True, env={**os.environ, 'LC_ALL': 'C'}).stdout.strip()


def mount_at(path):
    return json.loads(command('findmnt', '--json', '--mountpoint', path,
                              '--output', 'FSTYPE,FSROOT,UUID,SOURCE,OPTIONS'))['filesystems'][0]


def block(mount):
    device = Path(mount['source'].split('[', 1)[0]).resolve()
    if not device.is_block_device():
        raise ValueError('Mount is not backed by a local block device.')
    return device


def root_status():
    root = mount_at('/')
    if root['fstype'] != 'btrfs':
        return {'ok': False, 'reason': f"root filesystem is {root['fstype']}, not Btrfs"}
    subvol = root['fsroot']
    if not re.fullmatch(r'/[A-Za-z0-9_.+-]+', subvol or '') or not UUID.fullmatch(root['uuid'] or ''):
        return {'ok': False, 'reason': 'root is not a supported named top-level Btrfs subvolume'}
    if 'rw' not in root['options'].split(','):
        return {'ok': False, 'reason': 'Btrfs root is read-only'}
    try:
        mount_at(SNAPSHOTS)
    except subprocess.CalledProcessError as exc:
        if exc.returncode != 1:
            raise
        independent = False
    else:
        independent = True
    if SNAPSHOTS.is_symlink() or independent:
        return {'ok': False, 'reason': 'an independent /.snapshots mount or symlink is already present'}
    config = Path('/etc/snapper/configs/root')
    if config.is_symlink():
        return {'ok': False, 'reason': 'Snapper root config is a symlink'}
    if SNAPSHOTS.exists() or config.exists():
        # Accept an existing Snapper root only when both halves agree.
        if (not config.is_file()
            or not re.search(r'^SUBVOLUME=(?:"/"|/)$', config.read_text(), re.M)
            or not SNAPSHOTS.is_dir()
            or SNAPSHOTS.stat().st_ino != 256):
            return {'ok': False, 'reason': 'existing Snapper root config and /.snapshots do not agree'}
    return {'ok': True, 'root': root, 'subvol': subvol.removeprefix('/')}


def same_disk(root, *mounts):
    def disk(mnt):
        devices = command('lsblk', '-snr', '-o', 'TYPE,PATH', block(mnt)).splitlines()
        disks = {s.split(maxsplit=1)[1] for s in devices if s.startswith('disk ')}
        if len(disks) != 1 or any(s.split()[0] not in {'disk', 'part', 'crypt'} for s in devices):
            raise ValueError('Only a single physical disk, with optional LUKS, is supported.')
        return disks.pop()
    if any(disk(mnt) != disk(root) for mnt in mounts):
        raise ValueError('Boot files and root must reside on the same physical disk.')


def read_bls(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'Not a regular BLS entry: {path}')
    result = {}
    for line in path.read_text().splitlines():
        key, _, value = line.partition(' ')
        if key and not key.startswith('#'):
            if key in result:
                raise ValueError(f'Duplicate {key} in {path}')
            result[key] = value.strip()
    return result


def root_options(value, uuid, old, new=None):
    options = shlex.split(value)
    if any(re.search(r'\s|[\'"\\]', opt) for opt in options):
        raise ValueError('Complexly quoted boot arguments are not supported.')
    roots = [s for s in options if s.startswith('root=')]
    flags = [s for s in options if s.startswith('rootflags=')]
    if (set(roots) != {f'root=UUID={uuid}'} or any('$kernelopts' in s for s in options)
        or len(set(flags)) != 1):
        raise ValueError('BLS must use one unambiguous literal root UUID and rootflags value.')
    # Fedora's kernel-install can append an identical rootflags value to the
    # existing boot arguments. Distinct values are still rejected above.
    copied = set()
    normalized = []
    for opt in options:
        if opt == roots[0] or opt == flags[0]:
            if opt in copied:
                continue
            copied.add(opt)
        normalized.append(opt)
    options = normalized
    parts = flags[0].split('=', 1)[1].split(',')
    subvols = [v for v in parts if v.startswith(('subvol=', 'subvolid='))]
    if subvols not in ([f'subvol={old}'], [f'subvol=/{old}']):
        raise ValueError('BLS rootflags do not match the running Btrfs subvolume.')
    if new:
        options[options.index(flags[0])] = 'rootflags=' + ','.join(
            f'subvol={new}' if p == subvols[0] else p for p in parts)
    return options


def fstab_root(text, uuid, old, new=None):
    lines = text.splitlines()
    root_rows = [i for i, line in enumerate(lines)
                 if not line.lstrip().startswith('#') and len(line.split()) >= 4 and line.split()[1] == '/']
    if len(root_rows) != 1:
        raise ValueError('Expected exactly one fstab root entry.')
    i = root_rows[0]
    fields = lines[i].split()
    if fields[:3] != [f'UUID={uuid}', '/', 'btrfs']:
        raise ValueError('fstab root is not the mounted Btrfs UUID.')
    flags = fields[3].split(',')
    subvols = [flag for flag in flags if flag.startswith(('subvol=', 'subvolid='))]
    if subvols not in ([f'subvol={old}'], [f'subvol=/{old}']):
        raise ValueError('fstab root subvolume does not match the mounted root.')
    if new:
        flags[flags.index(subvols[0])] = f'subvol={new}'
        fields[3] = ','.join(flags)
        lines[i] = '\t'.join(fields)
    return '\n'.join(lines) + '\n'


def recovery_fstab(snapshot, current, uuid, old, new):
    def other_mounts(text):
        return sorted(tuple(row.split('#', 1)[0].split()) for row in text.splitlines()
                      if len(row.split('#', 1)[0].split()) >= 4 and row.split()[1] != '/')

    if other_mounts(snapshot) != other_mounts(current):
        raise ValueError('The snapshot’s non-root fstab entries differ from the current mount configuration.')
    return fstab_root(snapshot, uuid, old, new)


def boot_layout():
    status = root_status()
    if not status['ok']:
        raise ValueError(status['reason'])
    root = status['root']
    boot = mount_at(BOOT)
    if boot['fstype'] == 'ext4':
        status['boot_path_prefix'] = ''
    elif (boot['fstype'] == 'btrfs' and boot['uuid'] == root['uuid']
          and boot['fsroot'] == '/boot' and boot['fsroot'] != root['fsroot']):
        # Fedora Cloud keeps /boot on a separate, mounted subvolume on the
        # root filesystem and names kernels as /boot/vmlinuz-* in BLS.
        status['boot_path_prefix'] = '/boot'
    else:
        raise ValueError('Expected separate ext4 /boot or Fedora Cloud’s same-device Btrfs boot subvolume.')
    if not BLS.is_dir() or BLS.is_symlink():
        raise ValueError('Expected a local GRUB BLS entries directory.')
    mounts = [boot]
    if Path('/sys/firmware/efi').exists():
        efi = mount_at(BOOT / 'efi')
        if efi['fstype'] != 'vfat':
            raise ValueError('EFI system partition must be mounted at /boot/efi.')
        mounts.append(efi)
    same_disk(root, *mounts)
    # Device-mapper/RAID/multidevice layouts are not guessed.
    if shutil.which('btrfs') is None:
        raise ValueError('Boot layout inspection requires the btrfs-progs utilities.')
    info = command('btrfs', 'filesystem', 'show', '--raw', '/')
    if not re.search(r'Total devices\s+1\b', info):
        raise ValueError('Only a single-device Btrfs root is supported.')
    fstab_root(FSTAB.read_text(), root['uuid'], status['subvol'])
    grub_cfg = BOOT / 'grub2/grub.cfg'
    if not grub_cfg.is_file() or not re.search(r'^\s*blscfg\s*$', grub_cfg.read_text(), re.M):
        raise ValueError('Could not verify an active GRUB BLS configuration.')
    return status


def bls_kernels(status):
    prefix = status['boot_path_prefix']
    kernels = []
    for path in sorted(BLS.glob('*.conf')):
        if path.name.startswith('fedora-workstation-'):
            continue
        data = read_bls(path)
        version = data.get('version', '')
        if version.startswith('0-rescue-') or ('-0-rescue-' in path.stem and not version):
            continue
        # A Fedora Cloud image can use a build-time entry token, even after
        # cloud-init gives the installed system a different machine ID.
        token = path.stem.removesuffix('-' + version)
        if (not SAFE.fullmatch(version) or not SAFE.fullmatch(token)
            or path.stem != f'{token}-{version}'
            or data.get('linux') != f'{prefix}/vmlinuz-{version}'
            or data.get('initrd') != f'{prefix}/initramfs-{version}.img'):
            raise ValueError(f'Unexpected Fedora BLS layout in {path}.')
        if not (BOOT / f'vmlinuz-{version}').is_file() or not (BOOT / f'initramfs-{version}.img').is_file():
            raise ValueError(f'Missing kernel or initramfs for {path}.')
        root_options(data.get('options', ''), status['root']['uuid'], status['subvol'])
        kernels.append((path, data))
    if not kernels:
        raise ValueError('No standard Fedora BLS kernel entries found.')
    return kernels


def write_atomic(path, value, mode=0o644):
    fd, temporary = tempfile.mkstemp(prefix=f'.{path.name}.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as f:
            os.fchmod(f.fileno(), mode)
            f.write(value)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def stage_rollback(number, kernel, *, check):
    status = boot_layout()
    options_uuid = status['root']['uuid']
    src = SNAPSHOTS / str(number) / 'snapshot'
    if src.resolve() != src or not src.is_dir() or src.stat().st_ino != 256:
        raise ValueError('Not a local Snapper root snapshot.')
    if command('btrfs', 'property', 'get', '-ts', src, 'ro') != 'ro=true':
        raise ValueError('Expected a read-only Snapper source snapshot.')
    saved = command('grub2-editenv', '-', 'list').splitlines()
    all_kernels = bls_kernels(status)
    if not any(f'saved_entry={path.stem}' in saved for path, _ in all_kernels):
        raise ValueError('A saved standard Fedora boot entry must already be configured.')
    entry = next((data for _, data in all_kernels if data['version'] == kernel), None)
    snapshot_kernel = src / 'usr/lib/modules' / kernel / 'vmlinuz'
    if not entry or not snapshot_kernel.is_file() or not filecmp.cmp(
        snapshot_kernel, BOOT / f'vmlinuz-{kernel}', shallow=False
    ):
        raise ValueError('The requested /boot kernel must match the kernel inside the snapshot.')
    if (src / 'etc/fstab').resolve() != src / 'etc/fstab':
        raise ValueError('The snapshot fstab is not a local regular file.')
    new = f'fedora-workstation-rollback-{number}'
    target_entry = BLS / f'fedora-workstation-{number}-{kernel}.conf'
    if target_entry.exists() or target_entry.is_symlink():
        raise ValueError(f'{target_entry} already exists.')
    options = root_options(entry['options'], options_uuid, status['subvol'], new)
    if any(arg.startswith(('resume=', 'resume_offset=')) for arg in options):
        raise ValueError('Do not stage rollback with active resume boot arguments.')
    fstab = recovery_fstab((src / 'etc/fstab').read_text(), FSTAB.read_text(),
                           options_uuid, status['subvol'], new)
    if any(len(row.split()) >= 3 and row.split()[2] == 'swap' for row in fstab.splitlines()
           if not row.lstrip().startswith('#')):
        raise ValueError('Do not stage rollback from a root with an fstab swap device.')
    if check:
        print(f'Preflight passed for snapshot {number} and boot kernel {kernel}.')
        return
    # Never use recursive TemporaryDirectory cleanup for a live mount.
    # If unmount fails, leave its mountpoint intact and report the failure.
    temp = Path(tempfile.mkdtemp(prefix='fedora-rollback-', dir='/run'))
    mounted = False
    try:
        command('mount', '-t', 'btrfs', '-o', 'subvolid=5,nosuid,nodev,noexec',
                block(status['root']), temp)
        mounted = True
        dest = Path(temp) / new
        cloned = history = entry_written = False
        try:
            if dest.exists() or dest.is_symlink():
                raise ValueError(f'Rollback subvolume {new} already exists.')
            command('btrfs', 'subvolume', 'snapshot', src, dest)
            cloned = True
            write_atomic(dest / 'etc/fstab', fstab)
            # Nested .snapshots is not part of a Btrfs snapshot. Keep retained
            # history on the original root and initialize an empty store here.
            snapshots = dest / '.snapshots'
            if snapshots.is_dir() and not snapshots.is_symlink():
                snapshots.rmdir()
            command('btrfs', 'subvolume', 'create', snapshots)
            history = True
            snapshots.chmod(0o750)
            # Atomic replacement doesn't inherit the old fstab SELinux label.
            # Run setfiles with the clone as the path prefix.
            enforcing = Path('/sys/fs/selinux/enforce').is_file()
            if enforcing:
                command('setfiles', '-r', dest, '/etc/selinux/targeted/contexts/files/file_contexts',
                        dest / 'etc/fstab', snapshots)
            entry['title'] = f'Fedora workstation recovery snapshot {number} ({kernel})'
            entry['options'] = shlex.join(options)
            entry['sort-key'] = 'zzz-fedora-workstation-recovery'
            write_atomic(target_entry, ''.join(f'{key} {val}\n' for key, val in entry.items()))
            entry_written = True
            if enforcing:
                command('restorecon', target_entry)
        except BaseException:
            if entry_written:
                target_entry.unlink()
            if history:
                command('btrfs', 'subvolume', 'delete', dest / '.snapshots')
            if cloned:
                command('btrfs', 'subvolume', 'delete', dest)
            raise
    finally:
        if mounted:
            command('umount', temp)
        temp.rmdir()
    print(f'Staged {target_entry.name}. Select its entry manually in GRUB. The default is unchanged.')


def resume_args(args, expected):
    existing = [arg for arg in args if arg.startswith(('resume=', 'resume_offset='))]
    if not existing:
        return False
    if sorted(existing) != sorted(expected):
        raise ValueError('Existing boot resume arguments point elsewhere or are incomplete.')
    return True


def check_secure_boot(efi):
    if not efi.is_dir():
        return
    secure_boot = efi / 'efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c'
    try:
        # efivarfs prefixes the one-byte UEFI value with four attribute bytes.
        state = secure_boot.read_bytes()[4:]
    except OSError as exc:
        raise ValueError('Could not verify Secure Boot state through efivarfs.') from exc
    if state == b'\x01':
        raise ValueError('Secure Boot must already be disabled for this Fedora hibernation path.')
    if state != b'\x00':
        raise ValueError('Could not verify Secure Boot state through efivarfs.')


def hibernate(swapfile, *, check):
    status = boot_layout()
    entries = bls_kernels(status)
    check_secure_boot(Path('/sys/firmware/efi'))
    lockdown = Path('/sys/kernel/security/lockdown')
    if lockdown.exists() and '[none]' not in lockdown.read_text():
        raise ValueError('Kernel lockdown is active.')
    swap = Path(swapfile)
    if not swapfile or not swap.is_absolute() or swap.resolve() != swap or not swap.is_file():
        raise ValueError('Set hibernate_swapfile to an existing regular Btrfs swapfile.')
    mnt = json.loads(command('findmnt', '-J', '-T', swap, '-o', 'FSTYPE,UUID,FSROOT'))['filesystems'][0]
    if mnt['fstype'] != 'btrfs' or mnt['uuid'] != status['root']['uuid'] or mnt['fsroot'] == status['root']['fsroot']:
        raise ValueError('Swapfile must be in a separate Btrfs subvolume on the root disk.')
    mode = swap.stat()
    if mode.st_uid != 0 or stat.S_IMODE(mode.st_mode) != 0o600:
        raise ValueError('Swapfile must be root-owned and mode 0600.')
    swaps = {row.split()[0]: row.split() for row in Path('/proc/swaps').read_text().splitlines()[1:]}
    line = swaps.get(str(swap), [])
    memory_kib = int(re.search(r'^MemTotal:\s+(\d+)', Path('/proc/meminfo').read_text(), re.M)[1])
    if not line or line[1] != 'file' or int(line[2]) - int(line[3]) < memory_kib:
        raise ValueError('Activate the dedicated swapfile first, with free swap at least RAM size.')
    if not any(row.split()[:3] == [str(swap), 'none', 'swap'] for row in FSTAB.read_text().splitlines()):
        raise ValueError('The active swapfile must already have a persistent fstab entry.')
    offset = command('btrfs', 'inspect-internal', 'map-swapfile', '-r', swap)
    if not re.fullmatch(r'[1-9][0-9]*', offset):
        raise ValueError('Btrfs did not report one usable resume offset.')
    if RESUME_CONF.is_symlink() or (RESUME_CONF.exists() and RESUME_CONF.read_text() != RESUME_CONTENT):
        raise ValueError('Refusing to overwrite a custom dracut resume drop-in.')
    if CMDLINE.is_symlink():
        raise ValueError('Kernel cmdline file is a symlink.')
    args = [f"resume=UUID={mnt['uuid']}", 'resume_offset=' + offset]
    status_args = [resume_args(root_options(e['options'], mnt['uuid'], status['subvol']), args)
                   for _, e in entries]
    if CMDLINE.exists():
        cmdline = root_options(CMDLINE.read_text(), mnt['uuid'], status['subvol'])
    else:
        cmdline = root_options(Path('/proc/cmdline').read_text(), mnt['uuid'], status['subvol'])
        cmdline = [arg for arg in cmdline if not arg.startswith('BOOT_IMAGE=')]
    persistent = resume_args(cmdline, args) and CMDLINE.exists()
    if check:
        print('Fedora hibernation layout preflight passed.')
        print('GRUB rollback requires a system without resume arguments or an fstab swap entry.')
        return
    # A rebuilt initramfs can lack resume even when the boot arguments are set.
    missing_resume = []
    for _, entry in entries:
        version = entry['version']
        if 'resume' not in command('lsinitrd', '-m', BOOT / f'initramfs-{version}.img').splitlines():
            missing_resume.append(version)
    if not missing_resume and all(status_args) and persistent and RESUME_CONF.exists():
        print('Hibernation unchanged.')
        return
    if not RESUME_CONF.exists():
        write_atomic(RESUME_CONF, RESUME_CONTENT)
    # Regenerate normal kernels only. Preserve the original rescue entry.
    for version in missing_resume:
        command('dracut', '--force', '--kver', version)
    for (_, e), present in zip(entries, status_args):
        if not present:
            command('grubby', f"--update-kernel={BOOT}/vmlinuz-{e['version']}", '--args=' + ' '.join(args))
    if not persistent:
        final = [arg for arg in cmdline if not arg.startswith(('resume=', 'resume_offset='))] + args
        write_atomic(CMDLINE, shlex.join(final) + '\n')
    print('Hibernation changed. Reboot and verify resume on hardware.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    actions.add_parser('snapshots')
    recovery = actions.add_parser('rollback')
    recovery.add_argument('number', type=int)
    recovery.add_argument('--kernel', required=True)
    recovery.add_argument('--check', action='store_true')
    sleep = actions.add_parser('hibernate')
    sleep.add_argument('--swapfile', required=True)
    sleep.add_argument('--check', action='store_true')
    args = parser.parse_args()
    try:
        if args.action == 'snapshots':
            print(json.dumps(root_status()))
            return
        if os.geteuid() != 0:
            raise ValueError('The boot action requires root.')
        os_info = platform.freedesktop_os_release()
        if (os_info.get('ID') != 'fedora' or os_info.get('VERSION_ID') != '45'
            or platform.machine() != 'x86_64' or Path('/run/ostree-booted').exists()):
            raise ValueError('Boot actions require traditional Fedora 45 x86_64.')
        if args.action == 'rollback' and (args.number <= 0 or not SAFE.fullmatch(args.kernel)):
            raise ValueError('Specify a positive snapshot number and exact kernel release.')
        def action():
            if args.action == 'rollback':
                stage_rollback(args.number, args.kernel, check=args.check)
            else:
                hibernate(args.swapfile, check=args.check)
        if args.check:
            action()
        else:
            # /run is root-owned. Do not create a privileged lock below a
            # potentially world-writable /run/lock directory.
            fd = os.open('/run/fedora-workstation-boot.lock', os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'w') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                action()
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError, IndexError) as exc:
        print(f"Fedora boot preflight/action: {exc}", file=sys.stderr)
        if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
            print(exc.stderr, file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    main()
