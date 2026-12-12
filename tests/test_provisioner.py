from contextlib import redirect_stdout
import hashlib
import inspect
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import yaml

from firefox_policies import installed_extension_ids

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import dropbox_standalone as dropbox
import fedora_boot as boot
import local_rpms
import parity
import st_assets
import vendor_assets as assets

UUID = '11111111-2222-3333-4444-555555555555'


def result(stdout='', stderr='', code=0):
    return subprocess.CompletedProcess([], code, stdout, stderr)


class FirefoxPolicyTests(unittest.TestCase):
    def test_only_named_policy_installed_extensions_are_expected_to_activate(self):
        self.assertEqual(installed_extension_ids({}), [])
        self.assertEqual(installed_extension_ids({'ExtensionSettings': {
            '*': {'installation_mode': 'blocked'},
            'allowed@example.test': {'installation_mode': 'allowed'},
            'normal@example.test': {'installation_mode': 'normal_installed'},
            'force@example.test': {'installation_mode': 'force_installed'},
        }}), ['force@example.test', 'normal@example.test'])


class DropboxTests(unittest.TestCase):
    def test_check_reports_a_missing_cli_on_a_managed_install(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            daemon = home / dropbox.DAEMON
            icon = home / dropbox.ICON
            marker = home / '.local/state/fedora-workstation/dropbox-fedora-cli.sha256'
            for path in (daemon, icon, marker):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            daemon.chmod(0o755)
            rpm_sha = 'a' * 64
            marker.write_text(rpm_sha + '\n')
            output = io.StringIO()
            with redirect_stdout(output), patch.object(dropbox, 'download') as download:
                dropbox.stage(home, '', rpm_sha, '', '', '', '', check=True)
                download.assert_not_called()
            self.assertEqual(output.getvalue().strip(), 'Would change Dropbox')
            self.assertFalse((home / dropbox.CLI).exists())


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.rows = parity.read_json('parity.json')['entries']
        self.vendors = parity.read_json('vendors.json')

    def test_explicit_baseline_packages_and_inline_providers(self):
        data = (ROOT / 'tests/pop-package-baseline.txt').read_text().splitlines()
        self.assertEqual({row['id'] for row in self.rows if row['pop'].split('#')[-1].startswith(('apt_', 'llvm_packages'))},
                         {line for line in data if line and not line.startswith('#')})
        ids = {row['id'] for row in self.rows}
        self.assertTrue(set('gh firefox firefox-developer-edition chrome vscode kicad kicad-python claude-code '
                            'nautilus-dropbox dropbox antigravity_cli synology hyper_backup_explorer saleae '
                            'arduino_ide font appimagelauncher cosmic_swipe stlink-rules cubeide cubemx '
                            'cubeprog sw4stm32 org.freecad.FreeCAD com.orcaslicer.OrcaSlicer '
                            'snapper snapper-gui hibernation podman-search herdr tpm pynvim'.split()) <= ids)
        self.assertEqual(len(ids), len(self.rows))
        local = local_rpms.metadata()
        for key, spec in local.items():
            self.assertTrue(set(spec['local']) <= set(local) - {key}, key)
        for row in self.rows:
            for key in ('pop', 'category', 'provider', 'version', 'activation', 'check', 'tags'):
                self.assertTrue(row[key], (key, row['id']))
            if row['status'] == 'gap':
                self.assertTrue(row['detail'])
            if row['provider'] == 'rpm:local':
                self.assertEqual(row['status'], 'mapped')
                self.assertIn(row['local_rpm'], local)

    def test_port_preserves_all_live_download_pins(self):
        pins = yaml.safe_load((ROOT / 'ansible/group_vars/all/downloads.yml').read_text())['pinned_downloads']
        mapped = {row['pin']: row['version'] for row in self.rows if 'pin' in row}
        for name, version in mapped.items():
            self.assertEqual(version, pins[name]['version'])
            self.assertRegex(pins[name]['sha256'], r'^[0-9a-f]{64}$')
            self.assertTrue(pins[name]['url'].startswith('https://'))

    def test_scope_cannot_silently_drop_required_gap(self):
        report = parity.build_report(self.rows, {'all'}, set(), {}, resolve=False)
        self.assertTrue(any(g.startswith('synology:') for g in report['gaps']))
        self.assertEqual(set(report['local_rpms']) & {
            'riscv64-binutils', 'riscv64-gcc', 'riscv64-picolibc'},
            {'riscv64-binutils', 'riscv64-gcc', 'riscv64-picolibc'})
        self.assertNotIn('stm32-runtime', report['active'])
        self.assertNotIn('appimagelauncher', report['active'])
        self.assertNotIn('snapper', report['active'])
        targeted = parity.build_report(self.rows, {'snapper_core'}, set(), {'snapper': True}, resolve=False)
        self.assertIn('snapper', targeted['snapper_packages'])
        self.assertNotIn('snapper-gui', targeted['active'])
        with_gui = parity.build_report(self.rows, {'snapper'}, set(), {'snapper': True}, resolve=False)
        self.assertIn('snapper-gui', with_gui['local_rpms'])
        unsupported = parity.build_report(self.rows, {'snapper'}, set(), {'snapper': False}, resolve=False)
        self.assertEqual(unsupported['local_rpms'], [])
        self.assertEqual(unsupported['snapper_packages'], [])
        no_dropbox = parity.build_report(self.rows, {'dropbox'}, set(), {'dropbox_standalone': True}, resolve=False)
        self.assertNotIn('nautilus-dropbox', no_dropbox['active'])
        self.assertIn('dropbox_fedora', no_dropbox['active'])

    def test_llvm_and_kicad_match_only_baseline_series(self):
        def query(source, names, vendors):
            return {n: {'23.1.6' if n != 'clang' else '24.0.0'} for n in names}
        report = parity.build_report(self.rows, {'llvm'}, set(), {}, query_fn=query, solve_deps=False,
                                     conflicts_fn=lambda *args: [])
        self.assertTrue(any('clang' in gap and '23.x' in gap for gap in report['gaps']))
        self.assertIn('llvm-23.*', report['packages']['fedora'])
        self.assertNotIn('clang-24.*', report['packages']['fedora'])

    def test_kicad_only_scope_has_the_interpreter_for_the_pinned_client(self):
        report = parity.build_report(self.rows, {'kicad'}, set(), {}, resolve=False)
        self.assertTrue({'kicad-10.0.*', 'kicad-packages3d-10.0.*', 'python3.14'}
                        <= set(report['packages']['fedora']))
        self.assertIn('kicad-python', report['active'])

    def test_hyper_backup_only_scope_has_the_pinned_binary_abis(self):
        report = parity.build_report(self.rows, {'hyper_backup'}, set(), {}, resolve=False)
        self.assertTrue({'libxcrypt-compat', 'libxml2_2.13'} <= set(report['packages']['fedora']))

    def test_restrictions_record_sources_and_detect_duplicates(self):
        self.assertEqual({name: cfg['packages'] for name, cfg in self.vendors.items()},
                         {'google-chrome': ['google-chrome-stable'], 'vscode': ['code'],
                          'claude-code': ['claude-code'], 'dropbox': ['nautilus-dropbox']})
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / 'google-chrome.repo').write_text(
                '[google-chrome]\nbaseurl=https://dl.google.com/linux/chrome/rpm/stable/$basearch\n')
            (directory / 'google-earth-pro.repo').write_text(
                '[google-earth-pro]\nbaseurl=https://dl.google.com/linux/earth/rpm/stable/x86_64\n')
            self.assertEqual([], parity.vendor_conflicts(['google-chrome'], self.vendors, directory))
            (directory / 'duplicate.repo').write_text(
                '[anything]\nbaseurl=https://dl.google.com/linux/chrome/rpm/stable/x86_64\n')
            self.assertIn('duplicate.repo', parity.vendor_conflicts(['google-chrome'], self.vendors, directory)[0])
        cfg = (ROOT / 'ansible/tasks/vendor_repo.yml').read_text()
        self.assertIn('gpgcheck=1', cfg)
        self.assertIn('includepkgs={{ vendor.packages', cfg)

    def test_desktop_excludes_allow_installed_names_without_allowing_new_variants(self):
        with patch.object(parity, 'run', return_value=result('kwin\nkwin-libs\ngdm\n')), \
             patch.object(parity, 'query', return_value={'kwin': {'6'}, 'kwin-x11': {'6'}}) as query:
            excluded = parity.desktop_excludes(self.vendors)
        query.assert_called_once_with('fedora', ['kwin*'], self.vendors)
        self.assertIn('kwin-x11', excluded)
        self.assertIn('gnome-session*', excluded)
        self.assertIn('nautilus', excluded)
        self.assertIn('plasma-login-manager', excluded)
        self.assertNotIn('kwin*', excluded)
        self.assertNotIn('kwin', excluded)
        self.assertNotIn('kwin-libs', excluded)
        self.assertNotIn('gdm', excluded)

        with patch.object(parity, 'run', return_value=result('plasma-login-manager\n')):
            excluded = parity.desktop_excludes(self.vendors)
        self.assertNotIn('plasma-login-manager', excluded)
        self.assertIn('sddm*', excluded)

    def test_dnf_query_and_solver_treat_errors_as_blockers(self):
        def fail(argv):
            self.assertIn('--repo=fedora-parity-preview-vscode', argv)
            self.assertIn('--setopt=fedora-parity-preview-vscode.includepkgs=code', argv)
            return result(stderr='bad metadata', code=1)
        with self.assertRaisesRegex(ValueError, 'bad metadata'):
            parity.query('vscode', {'code'}, self.vendors, runner=fail)
        packages = {'vscode': ['code']}
        parity.solve(packages, self.vendors, ['gdm'],
                     runner=lambda argv: result('Transaction Summary:\nOperation aborted by the user.', code=1))
        with self.assertRaisesRegex(ValueError, 'dependency'):
            parity.solve(packages, self.vendors, ['gdm'],
                         runner=lambda argv: result(stderr='Problem: dependency conflict', code=1))

    def test_fedora_codec_repo_is_only_for_firefox_on_installed_openh264(self):
        for tags, codec_installed, expected in [
            ({'firefox'}, True, ['fedora', 'updates', 'fedora-cisco-openh264']),
            ({'firefox'}, False, ['fedora', 'updates']),
            ({'podman'}, True, ['fedora', 'updates']),
        ]:
            with self.subTest(tags=tags, codec_installed=codec_installed):
                def runner(argv):
                    self.assertIn('--repo=' + ','.join(expected), argv)
                    return result()

                def solve(packages, vendors, excludes, *, fedora_repos):
                    self.assertEqual(fedora_repos, expected)
                    parity.solve(packages, vendors, excludes, runner, fedora_repos=fedora_repos)

                report = parity.build_report(self.rows, tags, set(), {},
                                             query_fn=lambda _s, names, _v: {n: {'1.0'} for n in names},
                                             solve_fn=solve, conflicts_fn=lambda *args: [],
                                             openh264_installed=codec_installed)
                self.assertEqual(report['fedora_repos'], expected)
                self.assertFalse(report['gaps'])

    def test_normal_tags_do_not_enable_lab_or_opt_ins(self):
        report = parity.build_report(self.rows, {'all'}, set(), {'stm32': True, 'synology_lab': True}, resolve=False)
        self.assertNotIn('cubeide', report['active'])
        self.assertNotIn('synology-runtime', report['active'])
        self.assertNotIn('cosmic_swipe', report['active'])
        self.assertIn('synology-runtime', parity.build_report(
            self.rows, {'synology_lab'}, set(), {'synology_lab': True}, resolve=False)['active'])

    def test_desktop_capabilities_only_switch_their_own_routes(self):
        for desktop, nautilus, cosmic_files in [('GNOME', True, False), ('KDE', False, False),
                                                ('COSMIC', False, True)]:
            with self.subTest(desktop=desktop):
                report = parity.build_report(self.rows, {'all'}, set(), {
                    'dropbox_nautilus': nautilus, 'dropbox_standalone': not nautilus,
                    'cosmic_files': cosmic_files, 'cosmic_swipe': False,
                }, resolve=False)
                self.assertEqual('nautilus-dropbox' in report['active'], nautilus)
                self.assertEqual('dropbox_fedora' in report['active'], not nautilus)
                self.assertEqual('cosmic-pdf' in report['active'], cosmic_files)
                self.assertNotIn('cosmic_swipe', report['active'])
                self.assertIn('synology', report['active'])
                self.assertTrue({'gnome-shell', 'plasma-workspace*', 'cosmic-comp', 'gdm', 'sddm*'}
                                <= set(report['excludes']))

    def test_local_rpm_dependencies_must_be_active_and_fedora_solved(self):
        entry = {'id': 'test-gcc', 'provider': 'rpm:local', 'local_rpm': 'riscv64-gcc',
                 'tags': ['riscv'], 'activation': 'always', 'status': 'mapped'}
        report = parity.build_report([entry], {'riscv'}, set(), {}, resolve=False)
        self.assertEqual(report['local_rpms'], ['riscv64-gcc'])
        self.assertIn('riscv64-binutils', report['gaps'][0])
        requirements = report['packages']['fedora']
        self.assertTrue({'rpm-build', 'binutils', 'patchelf', 'gmp'} <= set(requirements))
        binutils = {**entry, 'id': 'test-binutils', 'local_rpm': 'riscv64-binutils'}
        self.assertEqual(parity.build_report([entry, binutils], {'riscv'}, set(), {},
                                             resolve=False)['gaps'], [])


class ArchiveTests(unittest.TestCase):
    def test_bad_checksum_and_missing_input_before_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sample = root / 'bad.deb'
            sample.write_bytes(b'synthetic input')
            with self.assertRaisesRegex(ValueError, 'Checksum mismatch'):
                assets.extract_synology(sample, '0' * 64, root / 'staged')
            with self.assertRaises(FileNotFoundError):
                assets.extract_synology(root / 'missing.deb', '0' * 64, root / 'staged')
            self.assertFalse((root / 'staged').exists())

    def test_only_debian_data_archive_is_extracted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def tar_member(name, spec):
                with tarfile.open(root / name, 'w:gz') as t:
                    for dest, text in spec.items():
                        data = text.encode()
                        i = tarfile.TarInfo(dest)
                        i.mode = 0o755
                        i.size = len(data)
                        t.addfile(i, io.BytesIO(data))
            tar_member('data.tar.gz', {
                'opt/Synology/SynologyDrive/bin/launcher': '#!/bin/sh\nexit 0',
                'usr/share/applications/synology-drive.desktop': '[Desktop Entry]\nExec=synology-drive start\n',
            })
            tar_member('control.tar.gz', {'postinst': f'touch {root}/postinst-ran'})
            subprocess.run(['ar', 'rc', 'fixture.deb', 'control.tar.gz', 'data.tar.gz'], cwd=root, check=True)
            deb = root / 'fixture.deb'
            assets.extract_synology(deb, hashlib.sha256(deb.read_bytes()).hexdigest(), root / 'staged')
            self.assertTrue((root / 'staged/run-fedora-lab').is_file())
            self.assertFalse((root / 'staged/postinst').exists())
            self.assertFalse((root / 'postinst-ran').exists())

    def test_archive_path_escape_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            stream = io.BytesIO()
            with tarfile.open(fileobj=stream, mode='w') as tar:
                item = tarfile.TarInfo('../escape')
                tar.addfile(item)
            stream.seek(0)
            with tarfile.open(fileobj=stream, mode='r') as tar, self.assertRaisesRegex(ValueError, 'Unsafe'):
                st_assets.extract_tar(tar, Path(tmp) / 'tree')
            self.assertFalse((Path(tmp) / 'escape').exists())

    def test_firefox_check_mode_is_offline_and_no_write(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(assets, 'latest_developer') as latest:
            dest = Path(tmp) / 'missing'
            assets.developer(dest, check=True)
            latest.assert_not_called()
            self.assertFalse(dest.exists())
        with self.assertRaisesRegex(ValueError, 'missing or duplicated'):
            assets.mozilla_checksum('not a checksum', 'firefox.tar.xz')


class LocalRpmTests(unittest.TestCase):
    def fixture(self, root, members):
        with tarfile.open(root / 'data.tar.gz', 'w:gz') as archive:
            for name, kind, link in members:
                item = tarfile.TarInfo(name)
                item.mode = 0o4755
                item.type, item.linkname = kind, link
                data = b'fixture' if item.isfile() else b''
                item.size = len(data)
                archive.addfile(item, io.BytesIO(data))
        with tarfile.open(root / 'control.tar.gz', 'w:gz') as control:
            item = tarfile.TarInfo('postinst')
            contents = f'touch {root}/ran-script'.encode()
            item.size = len(contents)
            control.addfile(item, io.BytesIO(contents))
        subprocess.run(['ar', 'rc', 'fixture.deb', 'control.tar.gz', 'data.tar.gz'], cwd=root, check=True)
        deb = root / 'fixture.deb'
        return deb, {'sha256': hashlib.sha256(deb.read_bytes()).hexdigest(),
                     'prefixes': ['usr/bin/fixture-'], 'exact': []}

    def test_pinned_allowlisted_payload_only_no_debian_control_or_privileged_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            deb, spec = self.fixture(root, [('usr/bin/fixture-tool', tarfile.REGTYPE, '')])
            dest = root / 'payload'
            with self.assertRaisesRegex(ValueError, 'Checksum mismatch'):
                local_rpms.extract_payload(deb, {**spec, 'sha256': '0' * 64}, root, dest)
            self.assertFalse(dest.exists())
            local_rpms.extract_payload(deb, spec, root, dest)
            self.assertEqual((dest / 'usr/bin/fixture-tool').stat().st_mode & 0o7777, 0o755)
            self.assertFalse((dest / 'postinst').exists())
            self.assertFalse((root / 'ran-script').exists())

    def test_unknown_entries_and_unsafe_links_fail_closed(self):
        for entry, message in [
            (('usr/bin/native-command', tarfile.REGTYPE, ''), 'Unexpected package content'),
            (('usr/bin/../fixture-escape', tarfile.REGTYPE, ''), 'Out-of-scope archive path'),
            (('usr/bin/fixture-tool', tarfile.LNKTYPE, 'usr/bin/native-command'), 'Out-of-scope archive hardlink'),
            (('usr/bin/fixture-tool', tarfile.SYMTYPE, '/etc/passwd'), 'Unsafe archive link'),
        ]:
            with self.subTest(entry=entry), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                deb, spec = self.fixture(root, [entry])
                with self.assertRaisesRegex(ValueError, message):
                    local_rpms.extract_payload(deb, spec, root, root / 'payload')

    def test_package_definitions_only_reference_pinned_sources(self):
        for key, entry in local_rpms.metadata().items():
            for spec in (entry, *([entry['isl']] if 'isl' in entry else [])):
                with self.subTest(key=key, spec=spec['archive']):
                    self.assertRegex(spec['sha256'], r'^[0-9a-f]{64}$')
                    self.assertTrue(local_rpms.url_for(spec).startswith('https://'))
        for path in ('pool/main/i/../evil.deb', 'https://example.com/evil.deb'):
            with self.assertRaises(ValueError):
                local_rpms.url_for({'archive': path})


class BootTests(unittest.TestCase):
    def test_secure_boot_fails_closed_without_a_valid_firmware_value(self):
        with tempfile.TemporaryDirectory() as directory:
            efi = Path(directory) / 'efi'
            boot.check_secure_boot(efi)
            variable = efi / 'efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c'
            variable.parent.mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, 'Could not verify Secure Boot state'):
                boot.check_secure_boot(efi)
            variable.write_bytes(b'\x06\x00\x00\x00\x00')
            boot.check_secure_boot(efi)
            variable.write_bytes(b'\x06\x00\x00\x00\x01')
            with self.assertRaisesRegex(ValueError, 'Secure Boot must already be disabled'):
                boot.check_secure_boot(efi)
            variable.write_bytes(b'\x06\x00\x00\x00')
            with self.assertRaisesRegex(ValueError, 'Could not verify Secure Boot state'):
                boot.check_secure_boot(efi)

    def test_non_btrfs_path_is_supported_without_snapshots(self):
        with patch.object(boot, 'mount_at', return_value={'fstype': 'ext4'}):
            self.assertEqual(boot.root_status()['ok'], False)

    def test_white_listed_bls_and_fstab_rewritten_only_for_clone(self):
        opts = f'root=UUID={UUID} ro rootflags=subvol=root,compress=zstd:1 quiet'
        self.assertIn('rootflags=subvol=recovery,compress=zstd:1', boot.root_options(opts, UUID, 'root', 'recovery'))
        duplicated = opts + ' rootflags=subvol=root,compress=zstd:1'
        rewritten_args = boot.root_options(duplicated, UUID, 'root', 'recovery')
        self.assertEqual([arg for arg in rewritten_args if arg.startswith('rootflags=')],
                         ['rootflags=subvol=recovery,compress=zstd:1'])
        text = f'UUID={UUID} / btrfs subvol=root,compress=zstd 0 0\nUUID={UUID} /home btrfs subvol=home 0 0\n'
        rewritten = boot.fstab_root(text, UUID, 'root', 'recovery')
        self.assertIn('subvol=recovery,compress=zstd', rewritten)
        self.assertIn(f'UUID={UUID} /home btrfs subvol=home 0 0', rewritten)
        for value in ('$kernelopts', opts.replace('subvol=root', 'subvolid=256'),
                      opts.replace(UUID, 'other'), opts + ' rootflags=subvol=foreign'):
            with self.assertRaises(ValueError):
                boot.root_options(value, UUID, 'root', 'recovery')
        self.assertEqual(boot.recovery_fstab(text, text, UUID, 'root', 'recovery'), rewritten)
        with self.assertRaisesRegex(ValueError, 'non-root'):
            boot.recovery_fstab(text, text.replace('subvol=home', 'subvol=other'), UUID, 'root', 'recovery')

    def test_accepts_valid_fedora_cloud_bls_format_with_build_time_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            boot_dir = Path(tmp)
            entries = boot_dir / 'entries'
            entries.mkdir()
            release = '7.2.11-300.fc45.x86_64'
            for file in (f'vmlinuz-{release}', f'initramfs-{release}.img'):
                (boot_dir / file).touch()
            entry = entries / f'build-time-token-{release}.conf'
            entry.write_text(f'version {release}\nlinux /boot/vmlinuz-{release}\n'
                             f'initrd /boot/initramfs-{release}.img\n'
                             f'options root=UUID={UUID} rootflags=subvol=root\n')
            with patch.object(boot, 'BOOT', boot_dir), patch.object(boot, 'BLS', entries):
                info = {'boot_path_prefix': '/boot', 'subvol': 'root', 'root': {'uuid': UUID}}
                self.assertEqual(boot.bls_kernels(info)[0][0], entry)
                with self.assertRaisesRegex(ValueError, 'BLS layout'):
                    boot.bls_kernels({**info, 'boot_path_prefix': ''})

    def test_unsupported_boot_path_fails_without_writes(self):
        with patch.object(boot, 'root_status', return_value={'ok': False, 'reason': 'not Btrfs'}), \
             patch.object(boot, 'write_atomic') as write, patch.object(boot, 'command') as command:
            for action in (lambda: boot.hibernate('/swap/a', check=False),
                           lambda: boot.stage_rollback(1, 'kernel', check=False)):
                with self.assertRaisesRegex(ValueError, 'not Btrfs'):
                    action()
            write.assert_not_called()
            command.assert_not_called()

    def test_resume_ignores_no_existing_tokens_but_rejects_conflicts(self):
        expected = [f'resume=UUID={UUID}', 'resume_offset=5']
        self.assertFalse(boot.resume_args(['ro'], expected))
        self.assertTrue(boot.resume_args(expected, expected))
        with self.assertRaises(ValueError):
            boot.resume_args(['resume_offset=3'], expected)

    def test_a_failed_unmount_cannot_trigger_recursive_mountpoint_cleanup(self):
        source = inspect.getsource(boot.stage_rollback)
        self.assertNotIn('tempfile.TemporaryDirectory(', source)
        self.assertNotIn('rmtree(', source)
        self.assertLess(source.index("command('umount', temp)"), source.index('temp.rmdir()'))


if __name__ == '__main__':
    unittest.main()
