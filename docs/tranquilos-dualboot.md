# Ubuntu / TranquilOS 双系统

Gaokun3（Huawei MateBook E Go，SC8280XP）上的 Ubuntu 与 TranquilOS 双启动。TranquilOS
的 gaokun3 平台镜像由 TranquilOS 仓库的 `platform/Gaokun3/scripts/make_esp_img.sh` 生成，
产物是 `out-gaokun3/gaokun3-esp.img`：MBR 磁盘，p1 是 128 MiB FAT32 ESP（loader、`boot.img`、
DTB），p2/p3/p4 是 ext2 的 vendor/system/user。

## 约束

- TranquilOS 的块设备服务（`sys/uapps/core/devmgr/service/block.c`）只解析 MBR 前四个主分区：
  `usb0p2`→`/vendor`、`usb0p3`→`/system`、`usb0p4`→`/user`，分区号写死在
  `platform/Gaokun3/ramdisk/etc/init.rc`。
- 它的 gaokun3 存储驱动只有 `gaokun-usb.drv`，设备名固定 `usb0`，没有 NVMe 驱动。
- Ubuntu 镜像（`scripts/03-image.sh`）用 GPT：p1 ESP（1 GiB FAT32）、p2 rootfs（11 GiB ext4）。
  内核从 UKI 里的 cmdline 用 `root=UUID=` 找根分区，fstab 也用 UUID。
- 两侧的 `systemd-boot` 都是同一份 `EFI/BOOT/BOOTAA64.EFI`；Ubuntu 的 UKI 放在
  `EFI/Linux/ubuntu-<krel>.efi`，menu 由 `loader/loader.conf` 与 `loader/entries/*.conf` 决定。

## 单盘布局

合并镜像为 GPT，分区如下（MiB 对齐）：

| GPT 分区 | 大小 | 内容 |
| --- | --- | --- |
| p1 EFI | `EFI_PART_SIZE_MIB`（1 GiB） | Ubuntu ESP + `/EFI/TranquilOS/BOOTAA64.EFI` + `/boot/boot.img` + DTB + `loader/entries/tranquilos.conf` |
| p2 vendor | 源镜像 p2（48 MiB） | TranquilOS vendor（ext2） |
| p3 system | 源镜像 p3（128 MiB） | TranquilOS system（ext2） |
| p4 user | 源镜像 p4（4352 MiB） | TranquilOS user（ext2） |
| p5 rootfs | `ROOT_PART_SIZE_MIB`（11 GiB） | Ubuntu rootfs（ext4） |

同时写一份 hybrid MBR：

- MBR 第 1 项：0xEE 保护项（起始 LBA 1，长度 `min(total_sectors - 1, 0xFFFFFFFF)`）。
- MBR 第 2/3/4 项：类型 0x83，起点/长度分别等于 GPT p2/p3/p4。
- p5 只在 GPT 中；TranquilOS 不需要它。

Linux 的 GPT 解析（`block/partitions/efi.c` 的 `is_pmbr_valid()`）明确接受“0xEE 保护项 +
最多三个其它主分区项”的 hybrid MBR，随后仍按 GPT 枚举分区；EDK2 的 GPT 驱动同样只要求存在
起始 LBA 为 1 的 0xEE 项。TranquilOS 的 `block_parse_partition()` 只读 MBR 的第 2–4 项，
正好得到 p2–p4。这样两种解析器看到的是同一组扇区。

## 启动流程

1. 固件从 GPT p1 ESP 的 `\EFI\BOOT\BOOTAA64.EFI` 启动 systemd-boot。
2. systemd-boot 自动枚举 `\EFI\Linux\*.efi`（Ubuntu UKI），并读取
   `\loader\entries\tranquilos.conf`：
   ```
   title      TranquilOS
   version    gaokun3
   architecture aa64
   efi        /EFI/TranquilOS/BOOTAA64.EFI
   ```
3. 选 `TranquilOS`：systemd-boot 用 `LoadImage`/`StartImage` 链加载该 EFI 程序。TranquilOS
   loader 用自己 LoadedImage 的设备句柄打开同一 ESP 的 `\boot\boot.img`（`efi_config.h` 的
   `EFI_IMAGE_PATH`），把它拷到 `0x8F000000` 后跳入 Boot 阶段。
4. TranquilOS 内核初始化 `gaokun-usb.drv`，把整块 USB 盘暴露为 `usb0`，再按 hybrid MBR 的
   第 2–4 项挂载 vendor/system/user。
5. 选 Ubuntu：systemd-boot 直接启动 UKI（内嵌内核、dracut initramfs、gaokun3 DTB、cmdline）。

`loader.conf` 保持上游的 `default @saved`。UKI 有 `sort-key`（来自 os-release），
TranquilOS 项故意不写 `sort-key`，所以首次启动按 systemd-boot 的排序规则 Ubuntu 在前；
此后 `LoaderEntryLastBooted` 记住上次选择的项。菜单超时仍是 5 秒。

## 构建

```bash
sudo ./build.sh rootfs ubuntu gnome
sudo TRANQUILOS_IMAGE=/path/to/gaokun3-esp.img ./build.sh image ubuntu gnome
```

`image` 先按原流程生成单系统 Ubuntu 镜像，然后调用
`scripts/tranquilos-image.py merge <ubuntu.img> <gaokun3-esp.img> <merged.img>`，替换原镜像，
再运行 `verify`。镜像名带 `-tranquilos`，manifest 增加 `dual_boot=tranquilos`、
`partition_table=gpt+hybrid-mbr` 和源镜像 SHA256。合并期间同时存在单系统镜像与合并结果，
需要额外空间；合并完单系统镜像被替换。

也可以对已有的 Ubuntu 原始镜像直接运行：

```bash
python3 scripts/tranquilos-image.py merge ubuntu.img gaokun3-esp.img dual.img
python3 scripts/tranquilos-image.py verify dual.img
```

`merge` 只使用 Python 标准库与 mtools：用 mtools 的 `image@@offset` 语法读写 ESP 里的文件，
用 `read`/`write` 分块复制分区（全零块跳过，输出是稀疏文件）。

## 已安装的 Ubuntu（内置 NVMe）

TranquilOS 只能从 USB 盘运行，所以内置 NVMe 上的 Ubuntu 可以保持原样，把 TranquilOS 的
`gaokun3-esp.img` 照常刷到 USB 盘，然后在 Ubuntu 里安装引导项：

```bash
sudo python3 scripts/tranquilos-image.py install /path/to/gaokun3-esp.img
```

它检查当前 `/boot/efi` 有 systemd-boot 与 UKI，然后把 TranquilOS ESP 里的 loader、
`boot.img`、DTB 复制到 `/boot/efi` 的 `EFI/TranquilOS/` 与 `boot/`，写
`loader/entries/tranquilos.conf`，不碰分区表。启动 TranquilOS 时 USB 盘必须插着。
这一步同样适用于已经安装了 `gaokun3-visor` 的系统：Visor 解析 BLS Type #1 的 `efi` 项。

## 电源菜单里的「重启到 TranquilOS」

Ubuntu GNOME 镜像带一个 GNOME Shell 扩展 `reboot-tranquilos@gaokun3.local`：它在顶栏快速
设置的电源下拉菜单里、Power Off 与分隔线之间加入 `Reboot to TranquilOS (NVMe)…` 与
`Reboot to TranquilOS (USB)…` 两项。点击后
`/usr/local/bin/gaokun3-reboot-tranquilos-gui` 带 `--entry tranquilos.conf` 或
`--entry tranquilos-usb.conf` 弹出确认框，确认后执行：

```bash
systemctl reboot --boot-loader-entry=tranquilos.conf
systemctl reboot --boot-loader-entry=tranquilos-usb.conf
```

logind 的 `SetRebootToBootLoaderEntry` 把 `LoaderEntryOneShot` EFI 变量写成
`tranquilos.conf` 并重启。systemd-boot 读取这个变量后立即清除它，本次启动选 TranquilOS
项；one-shot 启动不会更新 `LoaderEntryLastBooted`，所以下一次重启回到 `@saved` 记住的
Ubuntu 项。这个 logind 动作的 polkit 默认值是 `allow_active=yes`，活跃本地会话不需要
密码，因此不需要 pkexec helper。若之前曾在 systemd-boot 菜单里手动选过 TranquilOS，
`@saved` 记住的项可能不是 Ubuntu，这是 `@saved` 的既有行为。

扩展通过 `/usr/share/gnome-shell/modes/ubuntu.json` 的 `enabledExtensions` 系统级启用
（GNOME 50 / Ubuntu 26.04 的 session mode，`disable-user-extensions` 不影响它）。安装的
文件：

- `/usr/share/gnome-shell/extensions/reboot-tranquilos@gaokun3.local/extension.js`
- `/usr/share/gnome-shell/extensions/reboot-tranquilos@gaokun3.local/metadata.json`
- `/usr/local/bin/gaokun3-reboot-tranquilos-gui`
- `/usr/share/applications/gaokun3-reboot-tranquilos.desktop`（应用菜单里也有一项）

`03-image.sh` 在 `TRANQUILOS_IMAGE` 且 `DISTRO=ubuntu`、`DESKTOP=gnome` 时调用
`tranquilos-image.py power-menu "$MNT"` 安装；`tranquilos-image.py install` 在正在运行的
Ubuntu 上也会调用同一个函数（找不到 `/usr/share/gnome-shell/modes/ubuntu.json` 时跳过）。
装好后要注销重登或重启一次，GNOME Shell 才会加载新扩展（Wayland 下不能热重载）。

回滚：删除上面的扩展目录、GUI 和 desktop 文件，并从 `ubuntu.json` 的
`enabledExtensions` 数组移除 `reboot-tranquilos@gaokun3.local`。

## 调试时在 Ubuntu 里更新 TranquilOS

不用拔盘重刷，在运行中的 Ubuntu 里就能替换 TranquilOS 的启动文件和系统分区：

```bash
sudo python3 scripts/tranquilos-image.py update /path/to/new-gaokun3-esp.img
```

默认只更新 ESP 里的 `EFI/TranquilOS/BOOTAA64.EFI`、`boot/boot.img`、
`boot/huawei-gaokun3.dtb`（loader entry 保持原样）。内核、Boot、SystemDaemon、ramdisk
都在 `boot.img` 里，所以只调内核/驱动时这一步就够了。

如果 vendor/system/user 也重新生成了（p2–p4）：

```bash
lsblk -o NAME,SIZE,FSTYPE,PARTLABEL,MOUNTPOINT
sudo python3 scripts/tranquilos-image.py update /path/to/new-gaokun3-esp.img \
  --data-disk /dev/sda --yes
```

`--data-disk` 只接受块设备。脚本会核对 p2/p3/p4 的字节数与源镜像一致、确认它们没有挂载，
再把源镜像对应的扇区写到这三个分区；GPT 和 Ubuntu 的 p5 不动。合并镜像里 Ubuntu 根分区
是 p5，p2–p4 平时没有挂载，所以可以直接 `--data-disk` 指向这张盘。若是内置 NVMe 的
Ubuntu + USB 盘上的 TranquilOS，`--data-disk` 要指向 USB 盘（例如 `/dev/sdb`），ESP 仍然
是内置盘的 `/boot/efi`。若源镜像的分区尺寸变了，脚本会拒绝写入，此时要重新合并并刷盘。

不要对正在从它启动的盘 `dd` 整个合并镜像，那会覆盖正在运行的 Ubuntu；`update` 只写
ESP 的 TranquilOS 文件和 p2–p4。更新后无需改 systemd-boot 菜单，下一次从菜单或电源菜单
选 TranquilOS 就使用新文件。`install` / `update` 需要 Ubuntu 上装有 `mtools`
（`sudo apt install mtools`）。

## 刷到内置 NVMe

### 直接刷合并镜像

可以。Ubuntu 内核有 NVMe 驱动，会从 GPT p5 启动。TranquilOS 仍只认 `usb0`，所以启动
TranquilOS 时必须把原来刷好的 TranquilOS USB 盘插着（它的 p2–p4 是 TranquilOS 数据盘）；
NVMe 上的 p2–p4 不会被 TranquilOS 使用（闲置约 4.5 GiB）。systemd-boot 菜单、电源菜单
扩展都在镜像里。不插 USB 盘时 Ubuntu 仍正常，只是不要选 TranquilOS 项。

### 更干净的：纯 Ubuntu + TranquilOS USB

用不带 `TRANQUILOS_IMAGE` 的普通 Ubuntu 镜像刷 NVMe（`sudo ./build.sh image ubuntu gnome`
或 release 的 Ubuntu 镜像），进 Ubuntu 后运行 `install <gaokun3-esp.img>` 添加 TranquilOS
引导项和电源菜单扩展；TranquilOS 的 `gaokun3-esp.img` 照常刷到 USB 盘。这样 NVMe 上没有
闲置的 4.5 GiB 分区。

### 刷写步骤

不能在正在运行的 Ubuntu 上写自己所在的 NVMe。要另找一个 Linux 环境（例如 live USB），
或把 NVMe 拆下用 USB-NVMe 盒接到 Linux / macOS：

```bash
lsblk -o NAME,SIZE,MODEL,TRAN
sudo dd if=ubuntu-...-tranquilos.img of=/dev/nvme0n1 bs=4M iflag=fullblock \
  status=progress conv=fsync
sync
```

确认 `/dev/nvme0n1` 是内置盘而不是 USB 盘。NVMe 在 USB 盒里、接到 macOS 时：

```bash
diskutil list
diskutil unmountDisk /dev/diskN
sudo dd if=ubuntu-...-tranquilos.img of=/dev/rdiskN bs=4m
diskutil eject /dev/diskN
```

刷写会清空整块 NVMe。之后从 NVMe 的 systemd-boot 菜单进 Ubuntu；TranquilOS USB 盘也插着
时，固件可能优先从 USB 的 ESP 启动，必要时在固件启动菜单或启动顺序里选 NVMe。

## 验证

主机侧（不需要设备）：

```bash
python3 tests/test_tranquilos_image.py
```

合成镜像测试覆盖：GPT 生成、hybrid MBR 与 GPT 的对应、TranquilOS ESP 文件注入、loader
entry、覆盖保护、`install` 子命令与 `power-menu` 子命令。

用 release 的 Ubuntu 26.04.1 GNOME 镜像（`v2026.12.12`）和本地 `out-gaokun3/gaokun3-esp.img`
合并出的 16.8 GiB 镜像在 QEMU + EDK2（`edk2-aarch64-code.fd`）下验证过：systemd-boot 菜单
显示 `Ubuntu 26.04.1 LTS` 与 `TranquilOS`，Ubuntu 是首项（默认高亮）；把测试副本的
`loader.conf` 默认项改为 `tranquilos.conf` 后，systemd-boot 链加载真实的 TranquilOS
loader，loader 读取真实 `boot.img` 并跳入 Boot 阶段，随后因 QEMU 没有 gaokun3 硬件停在
EDK2 异常处理（符合预期）。

![QEMU 中的 systemd-boot 菜单](tranquilos-dualboot-menu.png)

真机检查清单：

1. 把 `*.img` 刷到 USB SSD（整盘写入，会清空该盘）。
2. 固件启动后应出现 systemd-boot 菜单：Ubuntu 与 TranquilOS 两项。
3. 默认进 Ubuntu，确认桌面、触控、键盘、网络、音频等正常（与上游镜像一致）。
4. 重启在菜单里选 TranquilOS，确认 Boot logo、桌面、触控与按键；再重启应回到菜单。
5. 在 TranquilOS 内确认 `/vendor`、`/system`、`/user` 有内容（即 `usb0p2`–`p4` 被正确解析）。
6. 在 Ubuntu 里 `bootctl list` 应能看到 `tranquilos` 项与 Ubuntu UKI。
7. 注销重登 Ubuntu 后打开顶栏快速设置 → 电源下拉，应看到 `Reboot to TranquilOS (NVMe)…`
   和 `Reboot to TranquilOS (USB)…` 两项；确认后重启进入 TranquilOS，再重启回到 Ubuntu。

电源菜单的镜像侧验证（macOS 上用 debugfs 检查已写入的 11 GiB rootfs）：扩展文件、GUI 和
desktop 文件存在且 uid/gid 为 0，`ubuntu.json` 的 `enabledExtensions` 含
`reboot-tranquilos@gaokun3.local`，e2fsck 通过。GNOME Shell 扩展本身未在真机 GNOME 会话里
加载验证；它沿用 tw220 在 GNOME 50 上使用过的 quickSettings `_system` / ShutdownItem 菜单
接入方式。

## 限制

- 合并镜像刷到内置 NVMe 时，TranquilOS 不能使用 NVMe 上的 p2–p4（只认 `usb0`）；要启动
  TranquilOS 需插着 TranquilOS USB 数据盘。纯 Ubuntu 的方案见「刷到内置 NVMe」一节。
- TranquilOS 的 `gaokun-usb.drv` 只暴露一个 `usb0`；不要把其它 USB 存储盘插在一起。
- 这里没有修改 TranquilOS 的块设备解析（仍只认 MBR 1–4），也没有修改 Ubuntu 的构建产物
  布局（单系统镜像不变）。不要用分区工具重写这个 hybrid MBR 盘的 GPT，否则 MBR 的第 2–4 项
  会丢失，TranquilOS 将找不到 vendor/system/user。
- 本仓库的改动尚未在 gaokun3 真机上验证；QEMU 验证只覆盖到链加载和跳转。
