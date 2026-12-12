# Fedora rollout and open work

Branch `main`, with the Fedora implementation at `8bac0c8`. Pop!_OS baseline `52ef6fc` and EndeavourOS model `0d40542`. All recorded provisioning and disk changes ran in disposable guests or containers.

## Required mappings still open

| Item | Evidence and next check |
| --- | --- |
| Synology Drive Client `4.2.1-20062` | The pinned `.deb` matched the Pop hash. In a native GNOME Wayland session on an SELinux-enforcing Fedora 45 VM, its launcher started the bundled UI via XWayland and opened the Synology Drive sign-in window. The verified data was staged at its expected `/opt` and per-user paths. No Debian maintainer scripts ran, and the launch interval had no matching SELinux denials. The owner will run the two-way sync test on the rebuilt laptop after independent validation. Keep full apply blocked until both directions pass on the test share. |

Earlier Xvfb container tests crashed before opening a window. Both a retry at the expected install path and an updater-disabled test adapted from the [community RPM recipe](https://github.com/EmixamPP/synology-drive/blob/main/synology-drive.spec) reproduced that crash. The successful native GNOME run used the original pinned binary and did not use the updater modification or install the community RPM.

For the two-way test, use the fresh Fedora 45 laptop install or a disposable Fedora 45 desktop VM. Use SELinux enforcing, a fresh local test user and a test-only Synology Drive share. From the checkout, run `./bootstrap.sh` as that user, then run `mise run role -- synology_lab` to install the Fedora runtime dependencies and stage the checksum-verified data. The layout below matches the successful launch and requires an empty system installation path and unused profile paths.

```bash
(
set -euo pipefail
staged="$HOME/Applications/.synology-drive-lab-4.2.1-20062"
test -x "$staged/run-fedora-lab" || exit 1
for path in /opt/Synology/SynologyDrive "$HOME/.SynologyDrive" "$HOME/.CloudStation"; do
  if [[ -e $path || -L $path ]]; then
    printf 'The test requires an unused path: %s\n' "$path" >&2
    exit 1
  fi
done
sudo install -d -m 0755 /opt/Synology
sudo cp -a -- "$staged" /opt/Synology/SynologyDrive
sudo chown -R root:root /opt/Synology/SynologyDrive
sudo restorecon -RF /opt/Synology/SynologyDrive
install -d -m 0700 "$HOME/.SynologyDrive/data" "$HOME/.CloudStation"
cp -a -- /opt/Synology/SynologyDrive/package/cloudstation "$HOME/.SynologyDrive/SynologyDrive.app"
/opt/Synology/SynologyDrive/run-fedora-lab
)
```

Enter test credentials in the client window. Create one uniquely named file in the local sync folder and check that its contents arrive on the NAS. Create a second file on the NAS and verify it arrives with the same contents in the local folder. Report the client and server versions, both directions, and any SELinux denials. Do not record passwords, server identifiers, or private files in this repo. Passing both directions provides the evidence needed to port the staged client into the managed install and remove the apply gate.

`mise run plan` reports which conditions are active, plus current RPM and dependency issues on the selected target.

## Verification recorded

- `mise run check` passed all 29 tests, ShellCheck and Ansible syntax checks. The tests exercise baseline inventory, inline apps, pins, tag scoping, repository allowlists, checksum rejection, missing artifacts, archive traversal, standalone Dropbox launcher drift, desktop package exclusions, and rejection of unsupported boot layouts without writes.
- The Fedora 45 container exercised DNF5 queries and dependency resolution, pinned bootstrap tools, full plan and fail-closed full apply. Scoped `system` check/apply and the credential-free Chezmoi auth path ran. The second scoped apply reported zero changes. ARM/AArch64 GDB architecture selection and the installed Fedora AVRDUDE PDF were checked directly. DNF5 resolved the official AppImageLauncher RPM and its SHA-256 matched GitHub release metadata. Its desktop integration was not run.
- In the Fedora container, Chrome, VS Code and Claude Code installed successfully from the signed vendor sources. Source restrictions passed the audit after installation. The verified standalone Dropbox CLI started the pinned `282.4.9012` daemon, and the CLI and running process both confirmed startup. Package queries confirmed that Nautilus and `nautilus-dropbox` were absent. Dropbox sign-in and sync remain open.
- Mozilla Developer Edition `163.0b3` staged with detached signature and SHA-512 verification. A second staging was unchanged. In disposable headless profiles, both Fedora Firefox and Developer Edition reported all 12 active enterprise policies, a locked-on GPC preference, and telemetry upload off. Both browsers also activated the policy-installed uBlock Origin extension on a fresh profile. The pinned Synology build was extracted and probed without signing in.
- The Fedora GNOME guest already had `openh264`, which made Firefox require `mozilla-openh264` during package resolution. The provisioner now includes Fedora's signed codec source when resolving Firefox on a host with OpenH264 installed. The scoped GNOME apply installed Fedora Firefox, `mozilla-openh264`, and the signed Nautilus Dropbox package. Both Firefox editions then activated all 12 policies and uBlock Origin in fresh graphical profiles. The second apply reported zero changes, and the desktop session, display manager, firewall and SELinux checks matched the baseline. [Fedora 45 repository definitions](https://packages.fedoraproject.org/pkgs/fedora-repos/fedora-repos/fedora-45.html)
- A scoped container run installed the checksummed Nerd Font, Arduino IDE, Saleae Logic, Hyper Backup Explorer and Antigravity CLI. Their second run reported zero changes. The pinned Arduino IDE's bundled CLI `1.6.0` compiled a fresh Uno sketch with Arduino AVR platform `1.8.6` and produced AVR ELF and HEX firmware. Saleae Logic opened its `Logic 2` window in Xvfb using AppImage's extraction mode. USB capture still needs the test probe.
- Hyper Backup Explorer `3.0.1-0156` opened its window in Xvfb after the role installed Fedora's `libxml2_2.13` and `libxcrypt-compat` for the older ABIs. The role checks the linked libraries of the launcher and both helper binaries. Opening a real test archive is still unverified.
- The combined KiCad and Hyper Backup scope installed Fedora KiCad and its 3D models at `10.0.8` and the pinned `kicad-python 0.9.3` into `~/.local/share/kicad-python-3.14`. That client uses Fedora's parallel Python 3.14 package, which has published wheels for `pynng` and `zstandard`. A second apply reported zero changes. With the PCB editor running in Xvfb and its API enabled in the test profile, that client received the KiCad version and read the only outline shape from a synthetic board through the local IPC socket.
- The Flatpak scope installed `org.freecad.FreeCAD` and `com.orcaslicer.OrcaSlicer` from the per-user Flathub remote in the disposable Fedora container. Both IDs appeared in the user's installed application list, and the second apply reported zero changes.
- GCC and G++ built and ran native test programs, Clang 23.1.6 linked with LLD, and the ARM and AArch64 compilers produced the expected ELF targets. The opt-in STM32 scope named missing archives and refused apply before installing any ST-LINK rule.
- The exact Pop!_OS RISC-V bare-metal GCC, Binutils and Picolibc payloads passed SHA-256 verification and were built unprivileged into three Fedora-local RPMs. They installed together in an offline DNF5 transaction in the disposable Fedora 45 container with no package scripts. `tests/riscv_toolchain.sh` compiled C++ and linked C with LTO and Picolibc for both RV32 and RV64. The compiler's matching ISL runtime is private to the compiler programs and does not replace Fedora's ISL. The regular `riscv` role left the RPMs uninstalled in check mode, installed them on apply, and reported zero changes on the second apply.
- The AVR GDB local RPM built unprivileged from the checksummed GNU GDB 15.1 source and installed offline in Fedora 45 without replacing Fedora's general GDB. The regular `avr` role left it uninstalled in check mode, installed it on apply, and reported zero changes on the second apply. As a non-root user, `tests/avr_gdb.sh` used Fedora's AVR GCC to compile test firmware, then loaded it in the packaged AVR simulator, hit `main`, and verified the selected frame through the debugger's Python API.
- The Fedora 45 container plan listed only the Synology Drive Client gap, including after the review fixes. Normal full apply failed at preflight with zero changes. A separate, lab-only Ansible run omitted the Synology tag and exercised the other default scopes together. The first run completed with nine changes, and the second completed with zero. Two more runs after the review fixes also completed with zero changes.
- The container ran `mise run doctor`, a Firefox-only update, the credential-free Chezmoi auth step, and the read-only pins report. The update reported zero changes. The pins report found newer upstream releases for some components. The provisioner retains the approved Pop!_OS pins.
- A booted Fedora 45 Cloud guest with SELinux enforcing verified the Btrfs `root` subvolume, Snapper setup and DNF5 pre/post pairs around `tree` and the kernel update from `7.2.11` to `7.3.8`. A second Snapper run reported zero changes. With the same-disk Btrfs `/boot`, the alternate root booted on the retained kernel without a marker written after the source snapshot. A second reboot returned to the unchanged default on the new kernel, with the marker intact.
- A separate disposable clone verified the UEFI path with Btrfs root and ext4 `/boot` on the same virtual disk. The rollback preview left `fstab`, BLS entries and the GRUB environment byte-for-byte identical. The recovery entry booted kernel `7.2.11` with SELinux enforcing and without the marker written after snapshot creation. Rebooting returned to the original root and saved entry on kernel `7.3.8` with the marker intact. The ext4 layout was built for this test in scratch space on the clone.
- The normal Snapper scope detected the Fedora container's non-Btrfs root, skipped the snapshot configuration, and reported zero changes. A package query confirmed that Snapper remained uninstalled.
- The original Snapper GUI was built into a local RPM and tested in Xvfb on that SELinux-enforcing guest. The non-root smoke test opened the GTK window, created and deleted its own snapshot through Snapper D-Bus, and observed both signals update the GTK view. Audit logs contained no recent AVCs. The regular `snapper` role left the package uninstalled in check mode, installed it on apply, and reported zero changes on the second apply. The Fedora patch limits GUI cleanup to mounts opened by that GUI instance. Live Snapper config creation uses D-Bus so the running daemon can see a new config immediately.
- An opt-in hibernation preflight with a missing swapfile was rejected against the booted guest. The boot-entry checksums before and after were identical. No hibernation or resume was attempted.
- The `podman` scope passed in the restored SELinux-enforcing guest. Podman reported `Rootless=true` and successfully ran a disposable Fedora 45 minimal container.
- Fedora's udev verifier rejected the original Saleae and ST-LINK rules because the `plugdev` group was missing. All five revised active-seat rules passed. A scoped Saleae run migrated the earlier provisioner rule and reapplied with zero changes. Fedora's `fuse` RPM supplied `/usr/bin/fusermount`. In the installed Plasma VM, the pinned Logic AppImage mounted through FUSE and opened its welcome window with the test-only flags `--ozone-platform=x11 --disable-gpu`. The XWayland run with GPU acceleration reported that the virtual graphics device lacked WebGL support. Normal startup on the target laptop and physical USB capture remain open. [systemd uaccess rule ordering](https://github.com/systemd/systemd/issues/4288)
- In the Fedora container with Nautilus installed, the Dropbox role replaced a deliberately invalid test key with the checksum- and fingerprint-verified official key, installed the signed RPM, and reapplied with zero changes.
- In the Fedora container, the STM32 role rejected an unknown tool name and previewed each verified synthetic archive without executing it. The credential-free Chezmoi path worked with a different Python earlier on `PATH`. AppImageLauncher remained absent during preview, installed the expected RPM, and reapplied with zero changes. The COSMIC Swipe scope removed its simulated managed service, enablement link, launcher and udev rule without a user systemd instance. Its second run reported zero changes.
- The Fedora 45 KDE Plasma Workspaces installer selected `plasma-login-manager` 6.8.4. The desktop guard now includes that display manager. DNF5 rejected an attempt to resolve it on a disposable Fedora host where it was absent. The guard regression also verifies that hosts already using it can retain it. [Fedora Plasma Login Manager package record](https://packages.fedoraproject.org/pkgs/plasma-login-manager/plasma-login-manager/fedora-45-updates.html)

## Disposable VM acceptance

Use separate Fedora 45 GNOME, KDE Plasma and COSMIC guests with SELinux enforcing. Begin from VM snapshots, run as a fresh non-root user, and do not use real credentials. Compare `tests/desktop_state.sh` and `getenforce` before and after each run.

The GNOME Synology probe used Fedora 45 GNOME packages on a copy of the Cloud guest. The stock Fedora 45-1.4 Workstation, Plasma and COSMIC images were signature- and checksum-verified. Workstation completed a standard install from its stock live image on a blank KVM disk. Its snapshot booted to GNOME Initial Setup with Btrfs root, ext4 `/boot`, UEFI and SELinux enforcing.

Plasma and COSMIC completed normal network installation on separate blank disks using KVM. Both booted from writable snapshots over the installed disks with Btrfs root, ext4 `/boot`, UEFI and SELinux enforcing. The COSMIC guest uses the base desktop environment with all supplementary application groups unchecked. On all three installed desktops, bootstrap and plan completed, full apply refused at the sole Synology gate with zero changes, and credential-free Chezmoi auth skipped the unset repository. The desktop session, display manager, firewall and SELinux checks matched their baselines after preflight.

The COSMIC PDF scope passed preview, apply and a zero-change repeat in the live guest after moving caches off its small overlay. On the installed COSMIC guest, the same role applied under Enforcing and repeated with zero changes. The wrapper rendered a `128×93` PNG. COSMIC Files `1.12.0-2.fc45`, already included in the guest's base desktop, generated a `512×371` cached preview and displayed the synthetic PDF thumbnail in its file list.

Both Firefox editions activated all 12 policies and uBlock Origin in native GNOME, Plasma and COSMIC Wayland sessions. GPC was locked on, telemetry upload was off, and the launch intervals had no matching SELinux denials. The COSMIC retry passed after automatic suspend interrupted the first graphical check. Plasma's app launcher started the standalone Dropbox `282.4.9012` daemon on a host without Nautilus, and the CLI reported that account linking was required. All three desktops ran a disposable Fedora container with rootless Podman and verified the exact per-user `org.freecad.FreeCAD` and `com.orcaslicer.OrcaSlicer` Flathub IDs. The individual scoped repeats on Plasma and COSMIC reported zero changes, and COSMIC's installed `cosmic-*` package names matched the baseline.

Workstation installed the signed `nautilus-dropbox` RPM. In native GNOME, Nautilus opened a disposable folder and loaded `libnautilus-dropbox.so` into its process. Dropbox sign-in and sync remain owner checks on both integration paths.

All three installed snapshots passed both aggregate runs of the resolved default scopes. These lab runs omitted the blocked Synology scope. The desktop sessions, display managers, firewall and SELinux matched their baselines, and the COSMIC RPM names still matched. Desktop launcher validation and installed GCC, Clang 23, ARM, AArch64, RV32, RV64 and AVR smoke tests passed on each. The Workstation AVR simulator reported a memory-map warning and still stopped at `main` with the expected Python-enabled GDB.

| Desktop | Changes on first apply | Changes on repeat | DNF5 snapshot pairs |
| --- | ---: | ---: | ---: |
| GNOME Workstation | 87 | 0 | 6 |
| KDE Plasma | 72 | 0 | 5 |
| COSMIC | 73 | 0 | 5 |

1. Run bootstrap, plan, apply, auth and second apply after required gaps are resolved. Save the Ansible recaps and note precisely which scoped tests ran if full apply remains blocked.
2. Verify launchers and the exact IDs in `flatpak list --user --app`. Run `tests/firefox_policies.py --graphical /usr/bin/firefox "$HOME/Applications/.firefox-developer-edition/current/firefox/firefox"` from the desktop session. The test asserts effective GPC lock and uBlock Origin activation in both in separate disposable profiles. Test Dropbox with a disposable account on both a Nautilus and a no-Nautilus guest.
3. Verify `podman info --format '{{.Host.Security.Rootless}}'` and run a public test image. Compile test programs with GCC, Clang 23 and the cross-toolchains. Test KiCad 10 IPC, Arduino compilation, a test Hyper Backup archive, and Saleae startup. Check for new SELinux denials.
4. On Btrfs, use a throwaway RPM transaction and a kernel transaction to confirm paired pre/post snapshots with `sudo snapper -c root list`. Stage recovery with a retained kernel, boot the alternate root, then boot the unchanged default. Confirm non-Btrfs skips snapshots without failing.
5. On COSMIC, close and reopen COSMIC Files after installing the thumbnailer, then check that a new PDF shows a thumbnail. A running Files instance may keep its old list of thumbnailers. Record an exact compositor build in the allowlist only after observing each four-finger gesture fire once. [COSMIC Files thumbnailer reload issue](https://github.com/pop-os/cosmic-files/issues/1051)

## Owner hardware checks

On the target laptop, verify suspend, hibernate and resume, touchpad gestures, USB/Saleae/ST-LINK probes, and authenticated vendor workflows with test data. Record which machines, layouts and workflows passed. Do not claim hardware coverage or full parity before these and the required mappings are complete.

Antigravity completed the read-only review and follow-up in a second Herdr pane using `gemini-4-neon` at high effort while the desktop VM checks continued. It validated the USB and FUSE changes, desktop package guards, hibernation checks, vendor source checks, and scoped role fixes. A further review validated the Plasma Login Manager guard added after the Fedora 45 installer identified that package. Both follow-ups reported zero remaining actionable defects in the changes they reviewed. Previous Developer Edition releases and the syntax-only lint entry point were retained.
