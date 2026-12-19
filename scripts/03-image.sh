#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=../build.env
. "$REPO_DIR/build.env"

DISTRO="${1:-}"
DESKTOP="${2:-}"
TRANQUILOS_IMAGE="${TRANQUILOS_IMAGE:-}"

if [[ ( "$DISTRO" != "ubuntu" && "$DISTRO" != "debian" && "$DISTRO" != "fedora" && "$DISTRO" != "arch" ) || ( "$DESKTOP" != "gnome" && "$DESKTOP" != "kde" && "$DESKTOP" != "minimal" ) ]]; then
  echo "Supported targets: ubuntu|debian|fedora|arch with gnome|kde|minimal (got: '$DISTRO' '$DESKTOP')." >&2
  exit 2
fi

if [[ "$EUID" -ne 0 ]]; then
  echo "Please run as root: sudo ./build.sh image $DISTRO $DESKTOP" >&2
  exit 1
fi

if [[ "$(uname -s)" != "Linux" || "$(uname -m)" != "aarch64" ]]; then
  echo "Image assembly requires an ARM64 Linux host (detected: $(uname -s)/$(uname -m))." >&2
  exit 1
fi

if [[ -n "$TRANQUILOS_IMAGE" ]]; then
  [[ -f "$TRANQUILOS_IMAGE" ]] || { echo "TranquilOS image not found: $TRANQUILOS_IMAGE" >&2; exit 1; }
  TRANQUILOS_IMAGE="$(cd -- "$(dirname -- "$TRANQUILOS_IMAGE")" && pwd)/$(basename -- "$TRANQUILOS_IMAGE")"
fi

for cmd in parted losetup mkfs.vfat mkfs.ext4 blkid rsync sha256sum zstd chroot mount umount python3; do
  command -v "$cmd" >/dev/null 2>&1 || { echo "Missing required tool: $cmd" >&2; exit 1; }
done
if [[ -n "$TRANQUILOS_IMAGE" ]]; then
  for cmd in mcopy mdir minfo mmd mtype; do
    command -v "$cmd" >/dev/null 2>&1 || { echo "Missing required tool: $cmd (install mtools)" >&2; exit 1; }
  done
fi

WORKDIR="${WORKDIR:-$REPO_DIR/out}"
mkdir -p "$WORKDIR"
WORKDIR="$(cd -- "$WORKDIR" && pwd)"

ROOTFS_DIR="$WORKDIR/rootfs/${DISTRO}-${DESKTOP}"
ARTIFACTS_DIR="$WORKDIR/artifacts"

if [[ ! -d "$ROOTFS_DIR/etc" ]]; then
  echo "Rootfs not found. Run 'sudo ./build.sh rootfs $DISTRO $DESKTOP' first." >&2
  exit 1
fi

# Resolve the single kernel actually installed by the package manager.
markers=("$ROOTFS_DIR"/usr/lib/modules/*/gaokun3-kernel)
[[ ${#markers[@]} == 1 && -f "${markers[0]}" ]] || { echo "Expected one packaged kernel" >&2; exit 1; }
KREL="$(basename "$(dirname "${markers[0]}")")"
[[ "$KREL" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-rc[0-9]+)?-gaokun3-[0-9]+$ ]]
test -s "$ROOTFS_DIR/usr/lib/systemd/system/hexagonrpcd.service.d/gaokun3.conf"
test -s "$ROOTFS_DIR/usr/lib/udev/rules.d/99-gaokun3-sensors.rules"
# The empty registry marker is deliberately shipped as a zero-byte file.
test -f "$ROOTFS_DIR/usr/share/gaokun3/hexagonrpcd-root/sensors/registry/registry"
test ! -e "$ROOTFS_DIR/usr/lib/modules/$KREL/build"
FW_VERSION="$(cat "$ROOTFS_DIR/usr/share/gaokun3/firmware-version")"
SUPPORT_VERSION="$(cat "$ROOTFS_DIR/usr/share/gaokun3/support-version")"

# Read literal values without executing a target file on the build host.
BOOT_ENV="$ROOTFS_DIR/usr/share/gaokun3/boot.env"
if [[ ! -s "$BOOT_ENV" ]]; then
  echo "Missing or empty $BOOT_ENV. Rebuild with 'sudo ./build.sh rootfs $DISTRO $DESKTOP'." >&2
  exit 1
fi
KERNEL_DTB="$(sed -n 's/^KERNEL_DTB="\([^"]*\)"$/\1/p' "$BOOT_ENV")"
KERNEL_CMDLINE_DEFAULT="$(sed -n 's/^KERNEL_CMDLINE_DEFAULT="\([^"]*\)"$/\1/p' "$BOOT_ENV")"
[[ "$KERNEL_DTB" =~ ^[a-zA-Z0-9_-]+/[a-zA-Z0-9._-]+\.dtb$ && -n "$KERNEL_CMDLINE_DEFAULT" && "$KERNEL_CMDLINE_DEFAULT" != *$'\n'* ]] || {
  echo "Invalid board boot defaults in $BOOT_ENV" >&2
  exit 1
}

mkdir -p "$ARTIFACTS_DIR"

case "$DISTRO" in
  ubuntu) DISTRO_VERSION="$UBUNTU_VERSION" ;;
  debian) DISTRO_VERSION="$DEBIAN_VERSION" ;;
  fedora) DISTRO_VERSION="$FEDORA_VERSION" ;;
  arch)   DISTRO_VERSION="$ARCH_VERSION" ;;
esac

IMAGE_VARIANT=""
PARTITION_TABLE="gpt"
TRANQUILOS_SHA256=""
if [[ -n "$TRANQUILOS_IMAGE" ]]; then
  IMAGE_VARIANT="-tranquilos"
  PARTITION_TABLE="gpt+hybrid-mbr"
  TRANQUILOS_SHA256="$(sha256sum "$TRANQUILOS_IMAGE" | cut -d' ' -f1)"
fi
IMAGE_NAME="${DISTRO}-${DISTRO_VERSION}-${DESKTOP}-gaokun3-${KREL}${IMAGE_VARIANT}"
IMAGE_RAW="$ARTIFACTS_DIR/${IMAGE_NAME}.img"
IMAGE_ZST="${IMAGE_RAW}.zst"
MANIFEST_FILE="$ARTIFACTS_DIR/${IMAGE_NAME}.manifest.txt"
SHA256_FILE="$ARTIFACTS_DIR/${IMAGE_NAME}.sha256"

# Partition layout: 1 MiB GPT header + 1 GiB FAT32 ESP + 11 GiB ext4 root + 1 MiB backup GPT.
EFI_END_MIB=$((1 + EFI_PART_SIZE_MIB))
ROOT_END_MIB=$((EFI_END_MIB + ROOT_PART_SIZE_MIB))
IMAGE_SIZE_MIB=$((ROOT_END_MIB + 1))

echo "==> Creating GPT disk image ($IMAGE_RAW, ${IMAGE_SIZE_MIB} MiB)"
rm -f "$IMAGE_RAW" "$IMAGE_ZST"
truncate -s "${IMAGE_SIZE_MIB}M" "$IMAGE_RAW"
parted -s "$IMAGE_RAW" mklabel gpt
parted -s "$IMAGE_RAW" mkpart EFI fat32 1MiB "${EFI_END_MIB}MiB"
parted -s "$IMAGE_RAW" set 1 esp on
parted -s "$IMAGE_RAW" mkpart rootfs ext4 "${EFI_END_MIB}MiB" "${ROOT_END_MIB}MiB"

LOOP=""
MNT="$(mktemp -d "$WORKDIR/mnt.XXXXXX")"
cleanup() {
  set +e
  umount "$MNT/dev/pts" 2>/dev/null || true
  umount "$MNT/dev" 2>/dev/null || true
  umount "$MNT/proc" 2>/dev/null || true
  umount "$MNT/sys" 2>/dev/null || true
  umount "$MNT/run" 2>/dev/null || true
  umount "$MNT/boot/efi" 2>/dev/null || true
  umount "$MNT" 2>/dev/null || true
  [[ -n "$LOOP" ]] && losetup -d "$LOOP" 2>/dev/null || true
  rmdir "$MNT" 2>/dev/null || true
}
trap cleanup EXIT

LOOP="$(losetup --show -fP "$IMAGE_RAW")"
partprobe "$LOOP" 2>/dev/null || true
udevadm settle 2>/dev/null || true
for _ in $(seq 1 20); do
  [[ -b "${LOOP}p1" && -b "${LOOP}p2" ]] && break
  sleep 0.2
done
mkfs.vfat -F 32 -n EFI "${LOOP}p1"
mkfs.ext4 -F -L rootfs "${LOOP}p2"

EFI_UUID="$(blkid -s UUID -o value "${LOOP}p1")"
ROOT_UUID="$(blkid -s UUID -o value "${LOOP}p2")"

mount "${LOOP}p2" "$MNT"
mkdir -p "$MNT/boot/efi"
mount "${LOOP}p1" "$MNT/boot/efi"

echo "==> Copying rootfs into image"
rsync -aHAX --numeric-ids \
  --exclude='/etc/pacman.d/gnupg' --exclude='/var/cache/pacman/pkg/*' --exclude='/proc/*' --exclude='/sys/*' --exclude='/dev/*' --exclude='/run/*' \
  "$ROOTFS_DIR/" "$MNT/"
chown root:root "$MNT"
chmod 0755 "$MNT"

mount --bind /dev "$MNT/dev"
mount --make-private "$MNT/dev"
mount --bind /dev/pts "$MNT/dev/pts"
mount --make-private "$MNT/dev/pts"
mount -t proc proc "$MNT/proc"
mount -t sysfs sys "$MNT/sys"
mount -t tmpfs tmpfs "$MNT/run"

# The support package registers per-card UCM aliases at device discovery.
# Do not overwrite the distribution-owned shared SC8280XP dispatcher.
test -x "$MNT/usr/libexec/gaokun3/ucm-alias"
test -s "$MNT/usr/lib/udev/rules.d/90-gaokun3-ucm.rules"
test -s "$MNT/usr/lib/modules/$KREL/vmlinuz"
test -d "$MNT/usr/lib/modules/$KREL/kernel"
test -s "$MNT/usr/lib/modules/$KREL/dtb/$KERNEL_DTB"
# The build keyring was excluded from rsync. Seed a fresh identity on the device.
if [[ "$DISTRO" == arch ]]; then
  install -d -m0700 "$MNT/etc/pacman.d/gnupg"
  mkdir -p "$MNT/etc/systemd/system"
  cat > "$MNT/etc/systemd/system/gaokun3-pacman-init.service" <<EOF
[Unit]
Description=Initialize per-device Pacman trust for Gaokun3
ConditionPathExists=!/etc/pacman.d/gnupg/gaokun3-ready
After=systemd-random-seed.service
Before=display-manager.service getty.target

[Service]
Type=oneshot
ExecStart=/usr/lib/gaokun3/pacman-init $UPDATE_REPO_FINGERPRINT

[Install]
WantedBy=multi-user.target
EOF
fi

# Fedora SELinux: allow fprintd to use the gaokun3 fingerprint device and GPIO reset.
if [[ "$DISTRO" == "fedora" ]]; then
  install -d "$MNT/usr/share/gaokun3/selinux"
  install -m 0644 "$REPO_DIR/board/selinux/gaokun3_fprint.te" \
    "$REPO_DIR/board/selinux/gaokun3_fprint.fc" \
    "$MNT/usr/share/gaokun3/selinux/"
fi

# Ubuntu/Debian KDE: ensure SDDM runs on Wayland (for DRM panel orientation).
if [[ "$DESKTOP" == "kde" && ( "$DISTRO" == "ubuntu" || "$DISTRO" == "debian" ) ]]; then
  if [[ ! -f "$MNT/etc/sddm.conf.d/10-wayland.conf" ]]; then
    install -Dm0644 "$REPO_DIR/board/sddm/10-wayland.conf" \
      "$MNT/etc/sddm.conf.d/10-wayland.conf"
  fi
fi

# KDE targets without plasma-setup (Ubuntu, Debian, Arch): prompt for first user on tty1.
if [[ "$DESKTOP" == "kde" && "$DISTRO" != "fedora" ]]; then
  install -Dm0755 "$REPO_DIR/board/firstboot/gaokun3-firstboot-user" \
    "$MNT/usr/local/sbin/gaokun3-firstboot-user"
  install -Dm0644 "$REPO_DIR/board/firstboot/gaokun3-firstboot-user.service" \
    "$MNT/etc/systemd/system/gaokun3-firstboot-user.service"
fi

# Keep the generic Fedora kernel out of future transactions.
if [[ "$DISTRO" == "fedora" ]]; then
  printf '\nexcludepkgs=kernel,kernel-core,kernel-modules,kernel-modules-core\n' >> "$MNT/etc/dnf/dnf.conf"
  install -d "$MNT/etc/kernel/install.d"
  ln -sf /dev/null "$MNT/etc/kernel/install.d/51-dracut-rescue.install"
  printf 'LANG=en_US.UTF-8\n' > "$MNT/etc/locale.conf"
  printf 'KEYMAP=us\n' > "$MNT/etc/vconsole.conf"
  ln -sf ../usr/share/zoneinfo/UTC "$MNT/etc/localtime"
fi

# Arch Linux ARM: enable wheel sudoers (with password), and seed basic locale/keymap/tz.
if [[ "$DISTRO" == "arch" ]]; then
  install -d -m 0750 "$MNT/etc/sudoers.d"
  printf '%%wheel ALL=(ALL:ALL) ALL\n' > "$MNT/etc/sudoers.d/10-wheel"
  chmod 0440 "$MNT/etc/sudoers.d/10-wheel"
  printf 'LANG=en_US.UTF-8\n' > "$MNT/etc/locale.conf"
  printf 'KEYMAP=us\n' > "$MNT/etc/vconsole.conf"
  ln -sf ../usr/share/zoneinfo/UTC "$MNT/etc/localtime"
fi

if [[ "$DISTRO:$DESKTOP" == ubuntu:kde ]]; then
  install -Dm644 "$REPO_DIR/board/network/ubuntu-ethernet.conf" "$MNT/etc/NetworkManager/conf.d/99-gaokun3-ethernet.conf"
fi

cat > "$MNT/etc/fstab" <<EOF
UUID=${ROOT_UUID}  /          ext4  errors=remount-ro,noatime                       0  1
UUID=${EFI_UUID}   /boot/efi  vfat  defaults,nofail,x-systemd.device-timeout=60s    0  2
EOF

printf '%s\n' "$DISTRO" > "$MNT/etc/hostname"

install -d "$MNT/etc/kernel"
printf '%s\n' "$DISTRO" > "$MNT/etc/kernel/entry-token"
printf '%s\n' "$KERNEL_DTB" > "$MNT/etc/kernel/devicetree"
cat > "$MNT/etc/kernel/install.conf" <<'EOF'
layout=uki
initrd_generator=dracut
uki_generator=ukify
EOF

CMDLINE="root=UUID=${ROOT_UUID} rw ${KERNEL_CMDLINE_DEFAULT}"
if [[ "$DISTRO" == "fedora" ]]; then
  CMDLINE="${CMDLINE} lsm=landlock,lockdown,yama,loadpin,safesetid,selinux,integrity,bpf"
fi
printf '%s\n' "$CMDLINE" > "$MNT/etc/kernel/cmdline"

echo "==> Generating initramfs with dracut ($KREL)"


chroot "$MNT" /usr/bin/env LC_ALL=C KREL="$KREL" DISTRO="$DISTRO" DESKTOP="$DESKTOP" /bin/bash -euo pipefail <<'CHROOT_EOF'

if [[ "$DISTRO" == "fedora" ]]; then
  rpm --rebuilddb
  rpm -q --whatprovides pd-mapper
  rpm --import /etc/pki/rpm-gpg/RPM-GPG-KEY-gaokun3
  (
    cd /usr/share/gaokun3/selinux
    checkmodule -M -m -o /tmp/gaokun3_fprint.mod gaokun3_fprint.te
    semodule_package -o /tmp/gaokun3_fprint.pp -m /tmp/gaokun3_fprint.mod -f gaokun3_fprint.fc
    semodule -i /tmp/gaokun3_fprint.pp
    rm -f /tmp/gaokun3_fprint.mod /tmp/gaokun3_fprint.pp
  )
fi

case "${DISTRO}:${DESKTOP}" in
  ubuntu:gnome|debian:gnome)
    systemctl enable gdm3.service
    ;;
  ubuntu:kde|debian:kde)
    systemctl enable sddm.service gaokun3-firstboot-user.service
    ;;
  fedora:gnome|arch:gnome)
    systemctl enable gdm.service
    ;;
  fedora:kde)
    systemctl enable plasmalogin.service plasma-setup.service
    ;;
  arch:kde)
    systemctl enable plasmalogin.service gaokun3-firstboot-user.service
    ;;
  *:minimal)
    ;;
esac

if [[ "$DISTRO" == arch ]]; then
  test -z "$(find /etc/pacman.d/gnupg -mindepth 1 -print -quit)"
  systemctl enable gaokun3-pacman-init.service
fi
systemctl enable patch-nvm-bdaddr.service
for unit in NetworkManager.service ssh.service sshd.service bluetooth.service firewalld.service tuned.service systemd-resolved.service qrtr-ns.service pd-mapper.service hexagonrpcd.service; do
  if [[ ( -f "/usr/lib/systemd/system/$unit" && ! -L "/usr/lib/systemd/system/$unit" ) || ( -f "/etc/systemd/system/$unit" && ! -L "/etc/systemd/system/$unit" ) ]]; then
    systemctl enable "$unit"
  fi
done
# Desktop images use NetworkManager; mask wait-online / chrony-wait so
# first-boot systemd preset-all cannot re-enable them and stall boot.
for unit in systemd-networkd-wait-online.service chrony-wait.service; do
  if [[ -f "/usr/lib/systemd/system/$unit" || -f "/etc/systemd/system/$unit" ]]; then
    systemctl mask "$unit" || true
  fi
done
# SC8280XP has no discrete TPM2; avoid noisy pcrlock failures on boot.
for unit in systemd-pcrlock-firmware-code.service systemd-pcrlock-firmware-config.service systemd-pcrlock-make-policy.service; do
  if [[ -f "/usr/lib/systemd/system/$unit" ]]; then
    systemctl mask "$unit" || true
  fi
done
if [[ "$DESKTOP" == "minimal" ]]; then
  systemctl set-default multi-user.target
else
  systemctl set-default graphical.target
fi

# Discard image-build SSH identities; distro keygen services generate per-device keys.
rm -f /etc/ssh/ssh_host_*_key /etc/ssh/ssh_host_*_key.pub /etc/ssh/ssh_host_*_key-cert.pub
if compgen -G '/etc/ssh/ssh_host_*_key' >/dev/null; then
  echo "Refusing to ship SSH host private keys" >&2; exit 1
fi

# Use the same installed UKI hook as normal package upgrades.
MACHINE_ID="$(systemd-id128 new)" /usr/bin/gaokun3-uki sync
test -s "/boot/efi/EFI/Linux/$DISTRO-$KREL.efi"

# Leave machine-id and random seed generation to first boot on each device.
rm -f /var/lib/systemd/random-seed /var/lib/systemd/credential.secret /var/lib/dbus/machine-id
printf 'uninitialized\n' > /etc/machine-id

if [[ "$DISTRO" == "fedora" && -f /etc/selinux/targeted/contexts/files/file_contexts ]]; then
  if [[ -f /etc/selinux/config ]]; then
    sed -i 's/^SELINUX=.*/SELINUX=enforcing/' /etc/selinux/config
  fi
  setfiles -m -e /dev -e /proc -e /sys -e /run -e /boot/efi -F \
    /etc/selinux/targeted/contexts/files/file_contexts /
fi
CHROOT_EOF

if [[ -n "$TRANQUILOS_IMAGE" && "$DISTRO" == ubuntu && "$DESKTOP" == gnome ]]; then
  echo "==> Installing the Reboot to TranquilOS power menu"
  python3 "$REPO_DIR/scripts/tranquilos-image.py" power-menu "$MNT"
fi

echo "==> Installing systemd-boot"
SD_BOOT_EFI="$MNT/usr/lib/systemd/boot/efi/systemd-bootaa64.efi"
[[ -s "$SD_BOOT_EFI" ]] || { echo "Missing systemd-boot EFI binary: $SD_BOOT_EFI" >&2; exit 1; }

UKI_FILENAME="${DISTRO}-${KREL}.efi"
UKI_PATH="$MNT/boot/efi/EFI/Linux/$UKI_FILENAME"

install -d \
  "$MNT/boot/efi/EFI/systemd" \
  "$MNT/boot/efi/EFI/BOOT" \
  "$MNT/boot/efi/EFI/Linux" \
  "$MNT/boot/efi/loader"

install -m 0644 "$SD_BOOT_EFI" "$MNT/boot/efi/EFI/systemd/systemd-bootaa64.efi"
install -m 0644 "$SD_BOOT_EFI" "$MNT/boot/efi/EFI/BOOT/BOOTAA64.EFI"

test -s "$UKI_PATH"

# Record the native package database, including exact distro versions.
INVENTORY="$ARTIFACTS_DIR/$IMAGE_NAME.packages.txt"
case "$DISTRO" in
  ubuntu|debian) chroot "$MNT" dpkg-query -W -f='${Package} ${Version}\n' ;;
  fedora) chroot "$MNT" rpm -qa --qf '%{NAME} %{EPOCHNUM}:%{VERSION}-%{RELEASE}\n' ;;
  # The device keyring is initialized at first boot. Query only local metadata.
  arch) chroot "$MNT" pacman --config /dev/null -Q ;;
esac | LC_ALL=C sort > "$INVENTORY"
for pkg in gaokun3-support gaokun3-userspace gaokun3-sensors-config libcamera-gaokun qcom-va-driver; do
  grep -E "^$pkg " "$INVENTORY"
done


cat > "$MNT/boot/efi/loader/loader.conf" <<'EOF'
default @saved
timeout 5
console-mode keep
editor yes
EOF

sync
cleanup
trap - EXIT

if [[ -n "$TRANQUILOS_IMAGE" ]]; then
  echo "==> Merging TranquilOS dual boot"
  MERGED_RAW="${IMAGE_RAW%.img}.merged.img"
  rm -f "$MERGED_RAW"
  python3 "$REPO_DIR/scripts/tranquilos-image.py" merge "$IMAGE_RAW" "$TRANQUILOS_IMAGE" "$MERGED_RAW"
  mv -f "$MERGED_RAW" "$IMAGE_RAW"
  python3 "$REPO_DIR/scripts/tranquilos-image.py" verify "$IMAGE_RAW"
fi

if [[ "${SKIP_COMPRESS:-0}" == "1" ]]; then
  echo "==> Skipping zstd compression (SKIP_COMPRESS=1) and writing checksum"
  (
    cd "$ARTIFACTS_DIR"
    sha256sum "$(basename "$INVENTORY")" "$(basename "$IMAGE_RAW")" > "$SHA256_FILE"
  )
  ZST_SIZE=0
else
  echo "==> Compressing image and writing checksums"
  zstd -T0 -19 -f "$IMAGE_RAW" -o "$IMAGE_ZST"

  (
    cd "$ARTIFACTS_DIR"
    sha256sum "$(basename "$INVENTORY")" "$(basename "$IMAGE_RAW")" "$(basename "$IMAGE_ZST")" > "$SHA256_FILE"
  )
  ZST_SIZE="$(stat -c '%s' "$IMAGE_ZST")"
fi

BUILD_COMMIT="$(git -C "$REPO_DIR" rev-parse --short HEAD 2>/dev/null || echo unknown)"
RAW_SIZE="$(stat -c '%s' "$IMAGE_RAW")"

cat > "$MANIFEST_FILE" <<EOF
image_name=${IMAGE_NAME}
distro=${DISTRO}
distro_version=${DISTRO_VERSION}
desktop=${DESKTOP}
build_time_utc=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
build_repo_commit=${BUILD_COMMIT}
kernel_release=$KREL
kernel_dtb=$KERNEL_DTB
packages_file=$(basename "$INVENTORY")
packages_sha256=$(sha256sum "$INVENTORY" | cut -d' ' -f1)
firmware_package_version=$FW_VERSION
support_package_version=$SUPPORT_VERSION
update_repo_url=$UPDATE_REPO_URL
update_repo_fingerprint=$UPDATE_REPO_FINGERPRINT
update_repo_key_sha256=$UPDATE_REPO_KEY_SHA256
bootloader=systemd-boot
boot_format=uki
uki_entry=EFI/Linux/${UKI_FILENAME}
partition_table=${PARTITION_TABLE}
efi_size_mib=${EFI_PART_SIZE_MIB}
efi_uuid=${EFI_UUID}
root_size_mib=${ROOT_PART_SIZE_MIB}
root_uuid=${ROOT_UUID}
raw_image=$(basename "$IMAGE_RAW")
raw_size_bytes=${RAW_SIZE}
compressed_image=$(basename "$IMAGE_ZST")
compressed_size_bytes=${ZST_SIZE}
EOF

if [[ -n "$TRANQUILOS_IMAGE" ]]; then
  cat >> "$MANIFEST_FILE" <<EOF
dual_boot=tranquilos
tranquilos_image_sha256=${TRANQUILOS_SHA256}
tranquilos_partitions=2:vendor,3:system,4:user
tranquilos_loader=EFI/TranquilOS/BOOTAA64.EFI
root_partition=5
EOF
fi

if [[ -n "${SUDO_UID:-}" && -n "${SUDO_GID:-}" ]]; then
  chown "$SUDO_UID:$SUDO_GID" "$INVENTORY"
  if [[ "${SKIP_COMPRESS:-0}" == "1" ]]; then
    chown "$SUDO_UID:$SUDO_GID" "$IMAGE_RAW" "$SHA256_FILE" "$MANIFEST_FILE"
  else
    chown "$SUDO_UID:$SUDO_GID" "$IMAGE_RAW" "$IMAGE_ZST" "$SHA256_FILE" "$MANIFEST_FILE"
  fi
fi

echo "Image build complete:"
echo "  raw:        $IMAGE_RAW"
if [[ "${SKIP_COMPRESS:-0}" != "1" ]]; then
  echo "  compressed: $IMAGE_ZST"
fi
echo "  checksums:  $SHA256_FILE"
echo "  manifest:   $MANIFEST_FILE"
