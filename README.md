# Fedora system build

Post-install provisioning for a traditional Fedora 45 x86_64 workstation. Keep the desktop you installed. The provisioner neither selects a desktop or display manager nor changes the active firewall. Fedora Atomic, OS installation, and partitioning are out of scope.

**Full apply is blocked on Synology Drive Client.** [The acceptance inventory](inventory/parity.json) maps the explicit Pop!_OS `52ef6fc` inventory and records that gap. The desktop-independent approach follows EndeavourOS `0d40542`. See [verification and open work](docs/OPEN_WORK.md) before running this on a primary workstation.

The `riscv` scope preserves the bare-metal `riscv64-unknown-elf` toolchain, including RV32 support, instead of substituting Fedora's Linux-target toolchain. The `avr` scope builds GNU GDB with the AVR target alongside Fedora's general GDB. The [local RPM definitions](inventory/local-rpms.json) pin these inputs and the original Snapper GUI. Builds run without root or Debian maintainer scripts, then DNF5 installs only the results with remote repositories disabled. Local builds follow the checked-in pins and do not get replaced by routine DNF updates.

## Workflow

Run as your normal desktop user with sudo available, from the repo root.

```sh
./bootstrap.sh
export PATH="$HOME/.local/bin:$PATH"
mise run plan
mise run apply
mise run auth
mise run apply
```

`plan` queries the selected Fedora and vendor sources with DNF5, resolves dependencies without accepting the transaction, and previews configuration. `apply` stops before changing the selected scope if required items are unresolved. Bootstrap itself installs a prerequisite set so the plan can run.

- To work on an independent, resolved portion, use `mise run role -- TAG --check` and then `mise run role -- TAG`. For example, use `system`, `gcc`, `llvm`, `arm`, `podman`, `firefox`, `vscode`, `kicad`, `flatpak`, `arduino`, `antigravity` or `workstation`. Scoped runs do not establish full parity.
- `mise run inventory` lists the mappings and conditions. `mise run doctor` inspects the host. `mise run pins` checks upstream pins. Review the diff after changing pins. `mise run update` audits managed RPM sources, updates RPMs and user Flatpaks, and refreshes Developer Edition if installed.
- Copy [local.yml.example](ansible/group_vars/all/local.yml.example) to the gitignored `ansible/group_vars/all/local.yml` for machine overrides. Private Chezmoi dotfiles, Mise runtimes, credentials, agent data and generated transcripts stay outside the repo.
- Auth is interactive. It sets up GitHub and optional private dotfiles and Google Drive. A full Drive resync is confirmed in the terminal. Link Dropbox and AI CLIs independently. Use disposable accounts and data in rollout testing.

## Platform choices

- Chrome, VS Code and Claude Code use signed vendor repositories restricted to their package names. RPM transactions disable weak dependencies and exclude new desktop sessions, compositors and display managers. The existing firewall is kept instead of switching to UFW.
- On hosts that already have OpenH264, Firefox gets its required browser codec from Fedora's preconfigured, signed OpenH264 repository.
- The Firefox editions use the same enterprise policy JSON. Developer Edition uses Mozilla’s signed archive checksums and a versioned user install. FreeCAD and OrcaSlicer keep the original per-user Flathub IDs.
- KiCad uses Fedora's 10.0-series packages. The pinned Python IPC client uses Fedora's Python 3.14 in `~/.local/share/kicad-python-3.14`.
- Dropbox uses its vendor RPM if Nautilus is installed. On other desktops, it stages the signed Fedora CLI and icon, plus the checksummed official daemon. It does not install the RPM or extract the Nautilus extension.
- The PDF thumbnailer runs when COSMIC Files is already installed. `cosmic-swipe` defaults off and requires an exact tested build in the checked-in allowlist. AppImageLauncher and STM32 are opt-in. STM32 takes reviewed archives from the repo directory, `ST_DOWNLOAD_DIR`, or `~/Downloads`.

## Boot features

Snapper uses the mounted Btrfs root, not an assumed `@` layout. Unsupported and non-Btrfs roots stay usable without snapshots. `mise run role -- snapper` includes the original Snapper GUI. Use `snapper_core` for the CLI and DNF5 transaction hook without the GUI.

Use `sudo /usr/bin/python3 scripts/fedora_boot.py rollback NUMBER --kernel RELEASE --check` to inspect a read-only source and confirm its kernel is still in `/boot`. Without `--check`, the command stages a writable clone and an alternate GRUB/BLS entry. It does not replace the current root or select a new default. Select the alternate entry manually. Recovery only switches the root subvolume. Other mounts retain their current data and the snapshot must agree with their current mount configuration. The matching kernel and initramfs must still be in `/boot`. Recovery preflight requires a boot entry without resume arguments and a mount configuration without an `fstab` swap entry.

Hibernation defaults off. Opting in requires an existing root-owned, active and persistent swapfile in a dedicated Btrfs subvolume on the root disk, with free swap at least the size of RAM. Its preflight rejects unsupported Fedora boot layouts, Secure Boot/lockdown and conflicting resume options before writing configuration. The provisioner leaves zram alone, never creates swap or changes partitioning, and does not touch secondary disks. Disabling the opt-in does not undo boot changes already made. Verify boot actions in a disposable VM before using them on the target host.

## Tests

`mise run check` runs ShellCheck where installed, unit tests and Ansible syntax checks. From a host with Podman or Docker, run the isolated Fedora workflow as follows.

```sh
podman run --rm -v "$PWD:/work:ro" registry.fedoraproject.org/fedora:45 /work/tests/fedora_container.sh
```

The container checks bootstrap, the fail-closed full apply and idempotence of a scoped apply. On an SELinux host, bind-mount a disposable copy with `:ro,Z` so Podman does not relabel the working tree.

All 29 automated tests passed. On freshly installed GNOME, KDE Plasma and COSMIC VMs with SELinux enforcing, the resolved default scopes repeated with zero changes and preserved the desktop sessions, display managers and firewall. The VM checks covered both Firefox editions, both Flatpak apps, rootless Podman and the toolchains. Snapper recovery booted an older kernel and returned to the saved default in separate disposable boot tests.

The pinned Synology Drive Client opened on GNOME. Two-way sync on the rebuilt laptop is the remaining package gate. Suspend, hibernation and resume, touchpad gestures, physical USB probes and authenticated vendor workflows still need owner verification. The [rollout notes](docs/OPEN_WORK.md) record test results and the Synology test procedure.
