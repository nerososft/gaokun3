# gaokun3/build

[English](README.md) · **简体中文**

为华为 MateBook E Go（Gaokun3 / SC8280XP）构建 ARM64 Linux 桌面镜像。支持 Ubuntu 26.04.1、Debian 14（forky）、Fedora 45 和 Arch Linux ARM，每个发行版都可选 GNOME 或 KDE Plasma。镜像使用 GPT、systemd-boot、统一内核镜像（UKI）和 dracut。

内核源码由 [gaokun3/linux](https://github.com/gaokun3/linux) 维护。[gaokun3/firmware](https://github.com/gaokun3/firmware/blob/main/README.zh-CN.md) 维护固件快照，已发布清单保留原来源提交。[gaokun3/packages](https://github.com/gaokun3/packages/blob/main/README.zh-CN.md) 提供内核、固件、板级支持、传感器配置与定制用户态软件包。

## 构建环境

使用 ARM64 Linux 主机或虚拟机。在 Ubuntu / Debian 上安装构建依赖。

```bash
sudo apt-get update
sudo apt-get install -y curl git rsync parted dosfstools e2fsprogs zstd \
  debootstrap debian-archive-keyring python3 mtools
```

构建 Fedora 根文件系统还需要 Docker 或 Podman。Arch 经 HTTPS 获取上游最新版 ARM64 引导归档，信任该镜像站。此归档没有单独固定哈希或验证分离签名。发行版软件包仍按正常策略验证签名。

## 本地构建

以下命令生成 Ubuntu GNOME 镜像。

```bash
sudo ./build.sh rootfs ubuntu gnome
sudo ./build.sh image ubuntu gnome
```

每次指定一个发行版（`ubuntu`、`debian`、`fedora`、`arch`）和一个桌面（`gnome`、`kde`），两个阶段使用同一组合。`WORKDIR` 默认为 `./out`，Fedora 可设置 `CONTAINER_RUNTIME` 选择 Docker 或 Podman。

1. `rootfs` 校验公钥哈希，配置[签名软件源](https://github.com/gaokun3/repo/blob/main/README.zh-CN.md)，用 APT、DNF5 或 Pacman 安装清单中的软件包，暂缓生成 UKI。
2. `image` 把根文件系统复制到新磁盘镜像，配置首次启动、目标 EFI 分区与内核参数，调用已安装的 UKI 钩子。检查内核、传感器数据、软件包清单和 UKI。整个过程不改动宿主机磁盘分区和 EFI NVRAM。

## Ubuntu / TranquilOS 双系统

分区布局、hybrid MBR 的原因与启动流程见 [docs/tranquilos-dualboot.md](docs/tranquilos-dualboot.md)。

把 TranquilOS 仓库 `platform/Gaokun3/scripts/make_esp_img.sh` 生成的 `out-gaokun3/gaokun3-esp.img` 作为输入，Ubuntu 的 `image` 阶段可把它合并成一块可启动 USB 盘上的双系统镜像：

```bash
sudo ./build.sh rootfs ubuntu gnome
sudo TRANQUILOS_IMAGE=/path/to/gaokun3-esp.img ./build.sh image ubuntu gnome
```

产物为 `ubuntu-…-gaokun3-<krel>-tranquilos.img` 及其 `.zst`。systemd-boot 菜单会增加 `TranquilOS` 项：它加载 ESP 中的 `/EFI/TranquilOS/BOOTAA64.EFI`，该 loader 从同一 ESP 的 `/boot/boot.img` 启动 TranquilOS 内核，内核再通过 MBR 挂载 p2–p4。

也可以跳过重新构建，直接合并已有的 Ubuntu 原始镜像（例如 release 的 `.img.zst` 解压后的 `.img`）：`python3 scripts/tranquilos-image.py merge ubuntu.img gaokun3-esp.img dual.img`。

| 分区 | 大小 | 内容 |
| --- | --- | --- |
| p1 EFI | `EFI_PART_SIZE_MIB` | Ubuntu ESP（systemd-boot、UKI）加 TranquilOS loader、`boot.img`、DTB 和 systemd-boot 菜单项 |
| p2 vendor | 取源镜像 p2 | TranquilOS vendor |
| p3 system | 取源镜像 p3 | TranquilOS system |
| p4 user | 取源镜像 p4 | TranquilOS user |
| p5 rootfs | `ROOT_PART_SIZE_MIB` | Ubuntu rootfs |

TranquilOS gaokun3 的块设备代码只识别 MBR 的前四个主分区，而 Ubuntu 需要 GPT。合并镜像因此写 GPT，同时写 hybrid MBR：第 1 项是 0xEE 保护项，第 2–4 项分别指向 GPT 的 p2–p4；p5 只存在于 GPT。Linux 内核原生支持这种 hybrid MBR。合并镜像也可以刷到内置 NVMe：Ubuntu 从 p5 正常启动，但 TranquilOS 只认 USB 的 `usb0`，启动它时必须插着 TranquilOS USB 盘（NVMe 上的 p2–p4 约 4.5 GiB 不会被使用）。若想让 NVMe 上只有 Ubuntu，用不带 `TRANQUILOS_IMAGE` 的普通 Ubuntu 镜像，再在 Ubuntu 里运行 `install` 添加 TranquilOS 启动项和电源菜单扩展。刷写步骤见 [docs/tranquilos-dualboot.md](docs/tranquilos-dualboot.md)。

合并需要额外磁盘空间存放 Ubuntu 单系统镜像与合并结果（完成后中间文件会被替换掉），并依赖 `mtools`。构建末尾会运行 `scripts/tranquilos-image.py verify` 校验 GPT/hybrid MBR、ext 超级块、ESP 内的 systemd-boot 与 TranquilOS 文件。`loader.conf` 保持上游的 `default @saved`：首次启动默认项是排序靠前的 Ubuntu，之后记住上次选择。

如果 Ubuntu 已经安装在内置 NVMe，只想让现有 systemd-boot 能启动插在 USB 上的 TranquilOS（TranquilOS 源镜像照常刷到 USB 盘），在 Ubuntu 上运行：

```bash
sudo python3 scripts/tranquilos-image.py install /path/to/gaokun3-esp.img
```

它只把 loader、`boot.img`、DTB 复制到当前 `/boot/efi`，并写入 `loader/entries/tranquilos.conf`，不修改分区表。启动 TranquilOS 时 USB 盘要插着。

合并镜像的 Ubuntu GNOME 还会安装一个 GNOME Shell 扩展，在电源菜单（顶栏快速设置 → 电源下拉）中增加 `Reboot to TranquilOS…`：确认后执行 `systemctl reboot --boot-loader-entry=tranquilos.conf`，通过 systemd-boot 的 one-shot 项在下次启动进入 TranquilOS，再下一次回到 Ubuntu；不需要 root 密码。装好后注销重登或重启一次生效。细节见 [docs/tranquilos-dualboot.md](docs/tranquilos-dualboot.md)。

在 Ubuntu 里调试时可用 `sudo python3 scripts/tranquilos-image.py update <new-gaokun3-esp.img>` 直接替换 ESP 里的 TranquilOS loader/`boot.img`/DTB；加 `--data-disk /dev/sdX` 则同时重写 vendor/system/user 三个分区（会校验大小且拒绝已挂载的分区）。不要对正在启动的盘 `dd` 整个镜像。细节见 [docs/tranquilos-dualboot.md](docs/tranquilos-dualboot.md)。

合并与安装逻辑的合成镜像测试：`python3 tests/test_tranquilos_image.py`。

## 修改预装软件

构建脚本依次合并下列文件，重复包名保留第一次出现的位置。每行写一个原生包名，支持空行与 `#` 注释。

| 文件 | 适用范围 |
| --- | --- |
| `packages/<distro>/common.txt` | 该发行版的两个桌面。内核跟踪包和 `gaokun3-userspace` 写在 `# Gaokun3 packages` 下，空一行后再列 `fprintd` 等发行版软件。 |
| `packages/<distro>/<desktop>.txt` | 特定桌面的软件，如 Plasma 的网络管理工具 |

[packages](packages) 下各发行版独立维护清单。要给全部镜像添加软件，请修改四份 `common.txt`。内核跟踪包（Ubuntu、Debian、Arch 用 `linux-gaokun3`，Fedora 用 `kernel-gaokun3`）会带入运行时、固件和板级支持，头文件按需安装。Fedora 还显式指定 `pd-mapper` 以安装映射服务。[用户态元包](https://github.com/gaokun3/packages/blob/main/userspace.json) 会带入对应的驱动、库和 `gaokun3-sensors-config`。硬件依赖变化时修改元包配方。常规软件包更新只需部署新版签名源。要让新镜像包含更新，从 `rootfs` 重新构建即可。

组装新镜像时，`image` 从 `/usr/share/gaokun3/boot.env` 读取 DTB 路径和板级启动参数。`gaokun3-support` 从 1.0.0-4 起提供此文件。如果旧构建目录中缺少该文件，请先运行 `sudo ./build.sh rootfs <发行版> <桌面>` 重建根文件系统，再运行 `image`。构建器补充根分区 UUID 和 `rw`，Fedora 还会追加 `lsm=` 参数。已安装系统通过 `/etc/kernel/cmdline` 自定义启动参数。按需安装可选包 `gaokun3-el2` 后会新增并存的 `[EL2/KVM]` UKI 启动项，并在生成 EL2 UKI 时仅剥离 `arm64.nopauth` 以启用硬件 PAC，同时原样保留默认 EL1 启动项。按需安装可选包 `gaokun3-visor` 后可切换到支持触控与 Logo 过渡的 Visor 图形引导器，同时保留 `systemd-boot` 以便卸载时自动还原。

[build.env](build.env) 管理发行版引导源、分区大小、软件源地址、公钥指纹与哈希。镜像专用策略放在 `board/`。Ubuntu 和 Debian 共用基础索引，各自只启用匹配的用户态索引。Fedora 校验仓库元数据和包签名。Arch 使用临时构建密钥环，首次启动在设备上独立初始化。首次启动不联网升级。用户在设备上创建账户，镜像不预设密码或 SSH 主机密钥。

## GitHub Actions 与验收

[Build Gaokun3 Image](https://github.com/gaokun3/build/actions/workflows/build-image.yml) 默认选择 Ubuntu GNOME，关闭 `publish_release`。发行版或桌面可以单独选 `all`，两项都选 `all` 生成八个镜像。main 匹配路径的推送自动构建八个镜像，单独改文档不会触发。

每个任务校验 SHA256 并测试压缩流。每份制品包括 `*.img.zst`、`*.sha256`、`*.manifest.txt` 和 `*.packages.txt`。清单记录构建提交、内核、软件源和包列表哈希。发行版与项目软件源均会更新，实际安装版本以包列表为准。下载后用 `zstd -dk` 解压并保留压缩文件，再用 `sha256sum -c` 检查校验文件。本地产物位于 `out/artifacts/`。

已安装的系统请参考[软件源使用说明](https://github.com/gaokun3/repo/blob/main/README.zh-CN.md)。升级前挂载 `/boot/efi`，保留可启动的旧内核、模块和 UKI。发布前在真机上验证启动、回退、休眠恢复、网络、音频、USB-C、相机、触控、笔、指纹、传感器和 VA-API。手动发布会重新构建并逐项上传，使用新标签避免覆盖，完整发布需核对 32 个文件。
