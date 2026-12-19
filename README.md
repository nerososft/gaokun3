# gaokun3/build

**English** · [简体中文](README.zh-CN.md)

ARM64 Linux desktop image builder for Huawei MateBook E Go (Gaokun3 / SC8280XP). Kernel, firmware, board support, sensors and other patched userspace are supplied by [gaokun3/packages](https://github.com/gaokun3/packages); [gaokun3/linux](https://github.com/gaokun3/linux) maintains the kernel source. [gaokun3/firmware](https://github.com/gaokun3/firmware) maintains firmware snapshots. Published manifests retain their original source commits. Ubuntu 26.04.1, Debian 14 (forky), Fedora 45, and Arch Linux ARM are supported with GNOME or KDE Plasma. Images use GPT, systemd-boot, UKI and dracut.

## Requirements

Use an ARM64 Linux host or VM. Install the normal host tools:

```bash
sudo apt-get update
sudo apt-get install -y curl git rsync parted dosfstools e2fsprogs zstd \
  debootstrap debian-archive-keyring python3 mtools
```

Fedora rootfs additionally needs Docker or Podman. Arch uses the latest upstream ARM64 bootstrap archive over HTTPS without a separate pinned hash or detached-signature check. This follows the rolling release and trusts the HTTPS mirror; distribution package signature checks remain unchanged.

## Build

```bash
sudo ./build.sh rootfs ubuntu gnome
sudo ./build.sh image ubuntu gnome
```

Choose one distribution (`ubuntu`, `debian`, `fedora` or `arch`) and desktop (`gnome` or `kde`) per invocation. Use the same pair for both stages. `WORKDIR` defaults to `./out`. `CONTAINER_RUNTIME` selects Docker or Podman for Fedora.

1. `rootfs` checks the public key hash, configures the [signed repository](https://github.com/gaokun3/repo#readme) and installs the selected packages through APT, DNF5 or Pacman. It defers UKI creation.
2. `image` copies the root filesystem into a new disk image, configures first boot and the target ESP, sets the device kernel arguments and calls the installed UKI hook. It checks the kernel, sensor data, package inventory and UKI. Host disks and EFI NVRAM stay untouched.

## Ubuntu / TranquilOS dual boot

See [docs/tranquilos-dualboot.md](docs/tranquilos-dualboot.md) for the partition layout, the hybrid MBR rationale and the boot flow.

Pass the `out-gaokun3/gaokun3-esp.img` produced by `platform/Gaokun3/scripts/make_esp_img.sh` in the TranquilOS repository to merge it with the Ubuntu image:

```bash
sudo ./build.sh rootfs ubuntu gnome
sudo TRANQUILOS_IMAGE=/path/to/gaokun3-esp.img ./build.sh image ubuntu gnome
```

The result is `ubuntu-…-gaokun3-<krel>-tranquilos.img` (plus `.zst`). systemd-boot gains a `TranquilOS` entry that loads `/EFI/TranquilOS/BOOTAA64.EFI`; the loader starts the TranquilOS kernel from `/boot/boot.img` on the same ESP, and the kernel mounts p2–p4 through the MBR.

An existing Ubuntu raw image (for example the `.img` decompressed from a release `.img.zst`) can be merged directly without rebuilding: `python3 scripts/tranquilos-image.py merge ubuntu.img gaokun3-esp.img dual.img`.

| Partition | Size | Contents |
| --- | --- | --- |
| p1 EFI | `EFI_PART_SIZE_MIB` | Ubuntu ESP (systemd-boot, UKI) plus the TranquilOS loader, `boot.img`, DTB and systemd-boot entry |
| p2 vendor | source p2 | TranquilOS vendor |
| p3 system | source p3 | TranquilOS system |
| p4 user | source p4 | TranquilOS user |
| p5 rootfs | `ROOT_PART_SIZE_MIB` | Ubuntu rootfs |

The Gaokun3 TranquilOS block code only reads the first four MBR primary partitions, while Ubuntu needs GPT. The merged image therefore writes GPT plus a hybrid MBR: entry 1 is the 0xEE protective entry and entries 2–4 point at GPT p2–p4; p5 exists only in GPT. The Linux kernel supports this hybrid MBR natively. The merged image can also be flashed to the internal NVMe: Ubuntu boots normally from p5, but TranquilOS still uses only `usb0`, so its USB disk must be attached when booting it (the 4.5 GiB p2–p4 on the NVMe stay unused). For an NVMe-only Ubuntu, use a normal Ubuntu image without `TRANQUILOS_IMAGE` and run `install` in Ubuntu to add the TranquilOS entry and power menu. See [docs/tranquilos-dualboot.md](docs/tranquilos-dualboot.md) for the flashing steps.

Merging needs extra disk space for the Ubuntu-only image and the merged result (the intermediate image is replaced when done) and depends on `mtools`. The build finishes with `scripts/tranquilos-image.py verify`, which checks the GPT and hybrid MBR, ext superblocks, systemd-boot and the TranquilOS files on the ESP. `loader.conf` keeps the upstream `default @saved`: Ubuntu sorts first on the first boot and the last selection is remembered afterwards.

If Ubuntu is already installed on the internal NVMe and only needs to boot TranquilOS from its USB disk (flash the TranquilOS image to that disk as usual), run this on Ubuntu:

```bash
sudo python3 scripts/tranquilos-image.py install /path/to/gaokun3-esp.img
```

It only copies the loader, `boot.img` and DTB into the current `/boot/efi` and writes `loader/entries/tranquilos.conf`; it does not touch the partition table. Keep the USB disk attached when booting TranquilOS.

The Ubuntu GNOME image also installs a GNOME Shell extension that adds `Reboot to TranquilOS…` to the power dropdown in quick settings. Confirming it runs `systemctl reboot --boot-loader-entry=tranquilos.conf`: systemd-boot's one-shot entry boots TranquilOS next time and the following boot returns to Ubuntu; no root password is needed. Log out and back in (or reboot once) to load the extension. See [docs/tranquilos-dualboot.md](docs/tranquilos-dualboot.md) for details.

While debugging in Ubuntu, `sudo python3 scripts/tranquilos-image.py update <new-gaokun3-esp.img>` replaces the TranquilOS loader, `boot.img` and DTB on the ESP; adding `--data-disk /dev/sdX` also rewrites the vendor/system/user partitions after checking their sizes and that they are unmounted. Do not `dd` a whole image onto the disk you booted from. See [docs/tranquilos-dualboot.md](docs/tranquilos-dualboot.md) for details.

Run the synthetic-image tests for the merge and install logic with `python3 tests/test_tranquilos_image.py`.

## Choosing packages

The builder merges the following files in order and keeps the first occurrence of each name. Use one native package name per line. Blank lines and `#` comments are allowed.

| File | What belongs here |
| --- | --- |
| `packages/<distro>/common.txt` | Both desktops of this distribution. Group the kernel tracking package and `gaokun3-userspace` under `# Gaokun3 packages`, followed by a blank line and distribution packages such as `fprintd`. |
| `packages/<distro>/<desktop>.txt` | Desktop-specific packages, such as Plasma networking tools |

Each distribution has its own list under [packages](packages). To add an application everywhere, edit all four `common.txt` files. The kernel tracking package (`linux-gaokun3` on Ubuntu, Debian and Arch, `kernel-gaokun3` on Fedora) pulls in the runtime, firmware and board support. Headers are optional. Fedora also requests `pd-mapper` explicitly so the desktop includes the service. The [userspace metapackage](https://github.com/gaokun3/packages/blob/main/userspace.json) pulls in the matching drivers, libraries and `gaokun3-sensors-config`. Change hardware dependencies there. Regular package updates require only a signed repository update. Rebuild from `rootfs` to include them in a new image.

For new images, `image` reads the DTB path and board arguments from `/usr/share/gaokun3/boot.env`, provided by `gaokun3-support` since 1.0.0-4. If an older build directory lacks this file, rerun `sudo ./build.sh rootfs <distro> <desktop>` before `image`. The builder adds the root UUID, `rw` and Fedora’s `lsm=` argument where applicable. On an installed system, edit `/etc/kernel/cmdline` to customize boot arguments. Installing the optional `gaokun3-el2` package adds a side-by-side `[EL2/KVM]` UKI that strips only `arm64.nopauth` for hardware PAC while keeping the default EL1 entry verbatim. Installing the optional `gaokun3-visor` package switches `\EFI\BOOT\BOOTAA64.EFI` to the touch-enabled Visor graphical boot manager while preserving `systemd-boot` for clean restoration on removal.

[build.env](build.env) contains the bootstrap sources, partition sizes, repository URL, fingerprint and key hash. `board/` holds image-specific policy. Ubuntu and Debian each use one userspace index alongside the shared APT index. Fedora verifies metadata and packages. Arch uses a temporary build keyring and initializes its own keyring on first boot. No network upgrade runs at first boot. Create the user account on the device. Images contain no preset password or SSH host keys.

## GitHub Actions and verification

[Build Gaokun3 Image](https://github.com/gaokun3/build/actions/workflows/build-image.yml) defaults to Ubuntu GNOME with `publish_release` off. Choose `all` for either dimension to expand it, or both for eight images. Matching input changes on main build all eight. Documentation alone does not trigger builds.

Each job verifies SHA256 and tests the compressed stream. Each artifact includes `*.img.zst`, `*.sha256`, `*.manifest.txt` and `*.packages.txt`. The manifest records the builder commit, kernel, source and inventory hash. The inventory records installed versions because both upstream and project repositories change over time. Run `sha256sum -c` against the checksum file after decompressing with `zstd -dk` and retaining the compressed image. Local outputs are in `out/artifacts/`.

For updates on an existing system, follow the [repository guide](https://github.com/gaokun3/repo#readme). Mount `/boot/efi` and keep a working kernel, modules and UKI. Before releasing, test boot, fallback, suspend, networking, audio, USB-C, cameras, touch, pen, fingerprint, sensors and VA-API on hardware. Manual publication rebuilds and uploads each result independently. Use a fresh tag to avoid replacing assets and verify all 32 files for a full release.
