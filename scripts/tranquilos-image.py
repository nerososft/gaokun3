#!/usr/bin/env python3
import argparse
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import uuid
import zlib
from pathlib import Path

SECTOR_SIZE = 512
ALIGN_SECTORS = 2048
ESP_TYPE = uuid.UUID("c12a7328-f81f-11d2-ba4b-00a0c93ec93b")
LINUX_TYPE = uuid.UUID("0fc63daf-8483-4772-8e79-3d69d8477de4")

TRANQUILOS_LOADER = "EFI/TranquilOS/BOOTAA64.EFI"
TRANQUILOS_BOOT = "boot/boot.img"
TRANQUILOS_DTB = "boot/huawei-gaokun3.dtb"
TRANQUILOS_ENTRY = "loader/entries/tranquilos.conf"
TRANQUILOS_ENTRY_TEXT = """title      TranquilOS
version    gaokun3
architecture aa64
efi        /EFI/TranquilOS/BOOTAA64.EFI
"""
POWER_MENU_UUID = "reboot-tranquilos@gaokun3.local"
POWER_MENU_SOURCE = Path(__file__).resolve().parent.parent / "board" / "tranquilos"


def fail(message):
  raise SystemExit(f"error: {message}")


def align_up(value, unit=ALIGN_SECTORS):
  return (value + unit - 1) // unit * unit


def parse_gpt(path):
  size = os.path.getsize(path)
  with open(path, "rb") as f:
    f.seek(SECTOR_SIZE)
    header = f.read(SECTOR_SIZE)
    if header[:8] != b"EFI PART":
      fail(f"{path}: primary GPT header not found")
    (revision, header_size, header_crc, _reserved, current_lba, backup_lba,
     first_usable, last_usable, disk_guid_raw, entries_lba, num_entries,
     entry_size, entries_crc) = struct.unpack_from("<IIIIQQQQ16sQIII", header, 8)
    if revision != 0x00010000 or header_size < 92 or header_size > SECTOR_SIZE:
      fail(f"{path}: unsupported GPT header")
    check = bytearray(header[:header_size])
    struct.pack_into("<I", check, 16, 0)
    if zlib.crc32(check) & 0xFFFFFFFF != header_crc:
      fail(f"{path}: primary GPT header CRC mismatch")
    if entry_size < 128 or num_entries == 0 or num_entries > 4096:
      fail(f"{path}: unsupported GPT entry table")
    f.seek(entries_lba * SECTOR_SIZE)
    entries_raw = f.read(num_entries * entry_size)
    if len(entries_raw) != num_entries * entry_size:
      fail(f"{path}: truncated GPT entry table")
    if zlib.crc32(entries_raw) & 0xFFFFFFFF != entries_crc:
      fail(f"{path}: GPT entry table CRC mismatch")
  partitions = []
  for index in range(num_entries):
    entry = entries_raw[index * entry_size:(index + 1) * entry_size]
    if entry[:16] == b"\x00" * 16:
      continue
    first_lba, last_lba, attributes = struct.unpack_from("<QQQ", entry, 32)
    name = entry[56:128].decode("utf-16le", "replace").rstrip("\x00")
    partitions.append({
      "number": index + 1,
      "type": uuid.UUID(bytes_le=entry[:16]),
      "guid": uuid.UUID(bytes_le=entry[16:32]),
      "first_lba": first_lba,
      "last_lba": last_lba,
      "sectors": last_lba - first_lba + 1,
      "attributes": attributes,
      "name": name,
    })
  return {
    "total_sectors": size // SECTOR_SIZE,
    "current_lba": current_lba,
    "backup_lba": backup_lba,
    "first_usable": first_usable,
    "last_usable": last_usable,
    "disk_guid": uuid.UUID(bytes_le=disk_guid_raw),
    "entries_lba": entries_lba,
    "num_entries": num_entries,
    "entry_size": entry_size,
    "entries_raw": entries_raw,
    "partitions": partitions,
  }


def read_mbr(path):
  with open(path, "rb") as f:
    mbr = f.read(SECTOR_SIZE)
  if len(mbr) != SECTOR_SIZE or mbr[510:512] != b"\x55\xaa":
    fail(f"{path}: MBR signature not found")
  entries = []
  for index in range(4):
    raw = mbr[446 + index * 16:462 + index * 16]
    entries.append({
      "number": index + 1,
      "status": raw[0],
      "type": raw[4],
      "first_lba": struct.unpack_from("<I", raw, 8)[0],
      "sectors": struct.unpack_from("<I", raw, 12)[0],
    })
  return entries


def validate_tranquilos_mbr(path):
  entries = read_mbr(path)
  if entries[0]["type"] not in (0x0B, 0x0C):
    fail(f"{path}: first partition is not FAT32")
  for entry in entries[1:]:
    if entry["type"] != 0x83:
      fail(f"{path}: partition {entry['number']} is not a Linux filesystem")
  for entry in entries:
    if entry["sectors"] == 0:
      fail(f"{path}: partition {entry['number']} is empty")
    end = (entry["first_lba"] + entry["sectors"]) * SECTOR_SIZE
    if end > os.path.getsize(path):
      fail(f"{path}: partition {entry['number']} exceeds the image")
  return entries


def validate_ubuntu_gpt(path):
  gpt = parse_gpt(path)
  esps = [p for p in gpt["partitions"] if p["type"] == ESP_TYPE]
  roots = [p for p in gpt["partitions"] if p["type"] == LINUX_TYPE]
  if len(esps) != 1 or len(roots) != 1:
    fail(f"{path}: expected one ESP and one Linux rootfs partition")
  return gpt, esps[0], roots[0]


def build_gpt_header(current_lba, backup_lba, first_usable, last_usable,
                     disk_guid, entries_lba, num_entries, entry_size,
                     entries_crc):
  header = bytearray(SECTOR_SIZE)
  header[0:8] = b"EFI PART"
  struct.pack_into("<IIII", header, 8, 0x00010000, 92, 0, 0)
  struct.pack_into("<QQQQ", header, 24, current_lba, backup_lba,
                   first_usable, last_usable)
  header[56:72] = disk_guid.bytes_le
  struct.pack_into("<Q", header, 72, entries_lba)
  struct.pack_into("<III", header, 80, num_entries, entry_size, entries_crc)
  struct.pack_into("<I", header, 16, zlib.crc32(header[:92]) & 0xFFFFFFFF)
  return bytes(header)


def write_gpt(path, total_sectors, partitions):
  num_entries = 128
  entry_size = 128
  entries = bytearray(num_entries * entry_size)
  for index, part in enumerate(partitions):
    entry = bytearray(entry_size)
    entry[0:16] = part["type"].bytes_le
    entry[16:32] = part["guid"].bytes_le
    struct.pack_into("<QQQ", entry, 32, part["first_lba"], part["last_lba"], 0)
    name = part["name"].encode("utf-16le")
    entry[56:56 + len(name)] = name
    entries[index * entry_size:(index + 1) * entry_size] = entry
  entries_crc = zlib.crc32(entries) & 0xFFFFFFFF
  disk_guid = uuid.uuid4()
  primary_entries_lba = 2
  backup_entries_lba = total_sectors - 33
  first_usable = 34
  last_usable = total_sectors - 34
  with open(path, "r+b") as f:
    f.seek(primary_entries_lba * SECTOR_SIZE)
    f.write(entries)
    f.seek(backup_entries_lba * SECTOR_SIZE)
    f.write(entries)
    f.seek(SECTOR_SIZE)
    f.write(build_gpt_header(1, total_sectors - 1, first_usable, last_usable,
                             disk_guid, primary_entries_lba, num_entries,
                             entry_size, entries_crc))
    f.seek((total_sectors - 1) * SECTOR_SIZE)
    f.write(build_gpt_header(total_sectors - 1, 1, first_usable, last_usable,
                             disk_guid, backup_entries_lba, num_entries,
                             entry_size, entries_crc))


def write_hybrid_mbr(path, gpt):
  total_sectors = os.path.getsize(path) // SECTOR_SIZE
  with open(path, "r+b") as f:
    f.seek(0)
    mbr = bytearray(f.read(SECTOR_SIZE))
    mbr[446:510] = b"\x00" * 64

    def add(index, part_type, first_lba, sectors):
      entry = bytearray(16)
      entry[0] = 0
      entry[1:4] = b"\xff\xff\xff"
      entry[4] = part_type
      entry[5:8] = b"\xff\xff\xff"
      struct.pack_into("<II", entry, 8, first_lba, sectors)
      mbr[446 + index * 16:446 + (index + 1) * 16] = entry

    add(0, 0xEE, 1, min(total_sectors - 1, 0xFFFFFFFF))
    for index, number in enumerate((2, 3, 4), start=1):
      part = gpt["partitions"][number - 1]
      add(index, 0x83, part["first_lba"], part["sectors"])
    mbr[510:512] = b"\x55\xaa"
    f.seek(0)
    f.write(mbr)


def copy_range(source, source_offset, target, target_offset, length):
  chunk_size = 8 * 1024 * 1024
  source.seek(source_offset)
  target.seek(target_offset)
  remaining = length
  while remaining:
    data = source.read(min(chunk_size, remaining))
    if not data:
      fail("unexpected end of input image")
    if data.count(0) != len(data):
      target.write(data)
    else:
      target.seek(len(data), os.SEEK_CUR)
    remaining -= len(data)


def mtools_spec(image, first_lba):
  return f"{image}@@{first_lba * SECTOR_SIZE}"


def mtools(*args, check=True):
  result = subprocess.run(["m" + args[0], *args[1:]], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True)
  if check and result.returncode != 0:
    detail = result.stderr.strip() or result.stdout.strip() or "mtools failed"
    fail(detail)
  return result


def mdir_listing(spec, path):
  result = mtools("dir", "-b", "-i", spec, "::/" + path.lstrip("/"), check=False)
  if result.returncode != 0:
    return None
  return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def esp_free_bytes(spec):
  info = mtools("info", "-i", spec, "::").stdout
  cluster = re.search(r"cluster size:\s+(\d+)\s+sectors", info)
  free = re.search(r"free clusters=(\d+)", info)
  if not cluster or not free:
    fail("cannot determine free space on the EFI system partition")
  return int(cluster.group(1)) * SECTOR_SIZE * int(free.group(1))


def extract_tranquilos_boot(image, first_lba, directory):
  spec = mtools_spec(image, first_lba)
  paths = {
    "BOOTAA64.EFI": "EFI/BOOT/BOOTAA64.EFI",
    "boot.img": "boot/boot.img",
    "huawei-gaokun3.dtb": "boot/huawei-gaokun3.dtb",
  }
  files = {}
  for name, path in paths.items():
    if mdir_listing(spec, path) is None:
      fail(f"{image}: missing /{path} on the TranquilOS ESP")
    destination = os.path.join(directory, name)
    mtools("copy", "-i", spec, "::/" + path, destination)
    files[name] = destination
  return files


def inject_tranquilos_esp(image, esp_first_lba, tranquilos_image,
                          tranquilos_esp_first_lba):
  spec = mtools_spec(image, esp_first_lba)
  for path in ("loader/loader.conf", "EFI/BOOT/BOOTAA64.EFI"):
    if mdir_listing(spec, path) is None:
      fail(f"{image}: /{path} is missing; is this a systemd-boot Ubuntu image?")
  linux_dir = mdir_listing(spec, "EFI/Linux")
  if not linux_dir or not any(line.lower().endswith(".efi") for line in linux_dir):
    fail(f"{image}: no UKI found under /EFI/Linux")

  with tempfile.TemporaryDirectory(prefix="tranquilos-") as temp:
    files = extract_tranquilos_boot(tranquilos_image,
                                    tranquilos_esp_first_lba, temp)
    entry_path = os.path.join(temp, "tranquilos.conf")
    with open(entry_path, "w", encoding="utf-8") as f:
      f.write(TRANQUILOS_ENTRY_TEXT)

    needed = sum(os.path.getsize(path) for path in files.values()) + os.path.getsize(entry_path)
    if esp_free_bytes(spec) < needed:
      fail(f"{image}: not enough free space on the ESP for TranquilOS; increase EFI_PART_SIZE_MIB")

    for directory in ("EFI/TranquilOS", "boot", "loader/entries"):
      if mdir_listing(spec, directory) is None:
        mtools("md", "-i", spec, "::/" + directory)
    for name, path in files.items():
      if name == "BOOTAA64.EFI":
        target = TRANQUILOS_LOADER
      elif name == "boot.img":
        target = TRANQUILOS_BOOT
      else:
        target = TRANQUILOS_DTB
      mtools("copy", "-o", "-i", spec, path, "::/" + target)
    mtools("copy", "-o", "-i", spec, entry_path, "::/" + TRANQUILOS_ENTRY)


def cmd_merge(args):
  ubuntu = Path(args.ubuntu)
  tranquilos = Path(args.tranquilos)
  output = Path(args.output)
  if output.resolve() in (ubuntu.resolve(), tranquilos.resolve()):
    fail("the output image must differ from both input images")
  if output.exists() and not args.force:
    fail(f"{output} exists; pass --force to replace it")
  for tool in ("mcopy", "mdir", "minfo", "mmd", "mtype"):
    if shutil.which(tool) is None:
      fail(f"{tool} is required (install mtools)")
  gpt, esp, root = validate_ubuntu_gpt(str(ubuntu))
  tq_mbr = validate_tranquilos_mbr(str(tranquilos))
  if not (esp["first_lba"] < gpt["last_usable"] and root["first_lba"] > esp["last_lba"]):
    fail(f"{ubuntu}: unexpected Ubuntu partition order")

  parts = []
  cursor = ALIGN_SECTORS

  def place(name, sectors, part_type):
    nonlocal cursor
    first = cursor
    last = first + sectors - 1
    cursor = align_up(last + 1)
    parts.append({
      "name": name,
      "type": part_type,
      "guid": uuid.uuid4(),
      "first_lba": first,
      "last_lba": last,
      "sectors": sectors,
    })
    return parts[-1]

  place("EFI", esp["sectors"], ESP_TYPE)
  for name, entry in zip(("vendor", "system", "user"), tq_mbr[1:]):
    place(name, entry["sectors"], LINUX_TYPE)
  place("rootfs", root["sectors"], LINUX_TYPE)
  total_sectors = cursor + ALIGN_SECTORS
  total_bytes = total_sectors * SECTOR_SIZE

  print(f"==> Writing dual-boot image: {output} ({total_bytes // (1024 * 1024)} MiB)")
  output.parent.mkdir(parents=True, exist_ok=True)
  if output.exists():
    output.unlink()
  with open(output, "wb") as dst:
    dst.truncate(total_bytes)
  with open(ubuntu, "rb") as ubuntu_file, open(tranquilos, "rb") as tq_file, \
       open(output, "r+b") as dst:
    print("==> Copying Ubuntu ESP")
    copy_range(ubuntu_file, esp["first_lba"] * SECTOR_SIZE, dst,
               parts[0]["first_lba"] * SECTOR_SIZE, esp["sectors"] * SECTOR_SIZE)
    for index, entry in enumerate(tq_mbr[1:], start=1):
      print(f"==> Copying TranquilOS partition {index + 1} ({entry['sectors'] // 2048} MiB)")
      copy_range(tq_file, entry["first_lba"] * SECTOR_SIZE, dst,
                 parts[index]["first_lba"] * SECTOR_SIZE,
                 entry["sectors"] * SECTOR_SIZE)
    print("==> Copying Ubuntu root filesystem")
    copy_range(ubuntu_file, root["first_lba"] * SECTOR_SIZE, dst,
               parts[4]["first_lba"] * SECTOR_SIZE, root["sectors"] * SECTOR_SIZE)
    dst.flush()
    os.fsync(dst.fileno())

  print("==> Writing GPT and hybrid MBR")
  write_gpt(str(output), total_sectors, parts)
  new_gpt = parse_gpt(str(output))
  write_hybrid_mbr(str(output), new_gpt)

  print("==> Adding the TranquilOS boot entry to the ESP")
  inject_tranquilos_esp(str(output), parts[0]["first_lba"], str(tranquilos),
                        tq_mbr[0]["first_lba"])
  verify_image(str(output))
  print("==> Dual-boot image ready")


def verify_image(path):
  gpt = parse_gpt(path)
  if len(gpt["partitions"]) != 5:
    fail(f"{path}: expected 5 GPT partitions")
  names = [part["name"] for part in gpt["partitions"]]
  if names != ["EFI", "vendor", "system", "user", "rootfs"]:
    fail(f"{path}: unexpected partition names: {names}")
  if gpt["partitions"][0]["type"] != ESP_TYPE:
    fail(f"{path}: partition 1 is not an EFI system partition")
  for part in gpt["partitions"][1:]:
    if part["type"] != LINUX_TYPE:
      fail(f"{path}: partition {part['number']} is not a Linux filesystem")
  with open(path, "rb") as f:
    f.seek(gpt["backup_lba"] * SECTOR_SIZE)
    backup = f.read(SECTOR_SIZE)
  if backup[:8] != b"EFI PART":
    fail(f"{path}: backup GPT header missing")
  (revision, header_size, header_crc, _reserved, current_lba, backup_lba,
   first_usable, last_usable, disk_guid_raw, entries_lba, num_entries,
   entry_size, entries_crc) = struct.unpack_from("<IIIIQQQQ16sQIII", backup, 8)
  check = bytearray(backup[:header_size])
  struct.pack_into("<I", check, 16, 0)
  if zlib.crc32(check) & 0xFFFFFFFF != header_crc:
    fail(f"{path}: backup GPT header CRC mismatch")
  if current_lba != gpt["total_sectors"] - 1 or backup_lba != 1:
    fail(f"{path}: backup GPT header points at the wrong sectors")
  if disk_guid_raw != gpt["disk_guid"].bytes_le:
    fail(f"{path}: backup GPT disk GUID differs from the primary")
  with open(path, "rb") as f:
    f.seek(entries_lba * SECTOR_SIZE)
    backup_entries = f.read(num_entries * entry_size)
  if zlib.crc32(backup_entries) & 0xFFFFFFFF != entries_crc:
    fail(f"{path}: backup GPT entry table CRC mismatch")
  if backup_entries != gpt["entries_raw"]:
    fail(f"{path}: backup GPT entry table differs from the primary")

  mbr = read_mbr(path)
  if mbr[0]["type"] != 0xEE or mbr[0]["first_lba"] != 1:
    fail(f"{path}: protective MBR entry missing")
  for index, part in zip((1, 2, 3), gpt["partitions"][1:4]):
    entry = mbr[index]
    if entry["type"] != 0x83 or entry["first_lba"] != part["first_lba"] or \
       entry["sectors"] != part["sectors"]:
      fail(f"{path}: hybrid MBR entry {index + 1} does not match GPT partition {part['number']}")

  with open(path, "rb") as f:
    for part in gpt["partitions"]:
      f.seek(part["first_lba"] * SECTOR_SIZE)
      head = f.read(1024)
      if part["name"] == "EFI":
        if head[0] not in (0xEB, 0xE9) or head[510:512] != b"\x55\xaa":
          fail(f"{path}: EFI partition has no FAT boot sector")
      else:
        f.seek(part["first_lba"] * SECTOR_SIZE + 1024 + 56)
        if f.read(2) != b"\x53\xef":
          fail(f"{path}: partition {part['number']} has no ext superblock")

  spec = mtools_spec(path, gpt["partitions"][0]["first_lba"])
  required = ["EFI/BOOT/BOOTAA64.EFI", "EFI/systemd/systemd-bootaa64.efi",
              TRANQUILOS_LOADER, TRANQUILOS_BOOT, TRANQUILOS_DTB,
              TRANQUILOS_ENTRY, "loader/loader.conf"]
  for name in required:
    if mdir_listing(spec, name) is None:
      fail(f"{path}: /{name} is missing from the ESP")
  linux_dir = mdir_listing(spec, "EFI/Linux") or []
  if not any(line.lower().endswith(".efi") for line in linux_dir):
    fail(f"{path}: no Ubuntu UKI under /EFI/Linux")
  entry = mtools("type", "-i", spec, "::/" + TRANQUILOS_ENTRY).stdout
  efi_line = [line.split(None, 1)[1].strip() for line in entry.splitlines()
              if line.strip().lower().startswith("efi ")]
  if not efi_line or mdir_listing(spec, efi_line[0].lstrip("/")) is None:
    fail(f"{path}: TranquilOS loader entry points at a missing file")
  print(f"verified: {path}: 5 partitions, hybrid MBR, Ubuntu UKI + TranquilOS entry")
  print("  " + ", ".join(f"p{p['number']} {p['name']} {p['sectors'] // 2048} MiB" for p in gpt["partitions"]))


def cmd_verify(args):
  verify_image(args.image)


def install_power_menu(root):
  root = Path(root)
  mode_file = root / "usr/share/gnome-shell/modes/ubuntu.json"
  if not mode_file.is_file():
    print(f"{root}: GNOME Ubuntu session not found; skipping the Reboot to TranquilOS power menu")
    return False
  source = POWER_MENU_SOURCE
  extension = root / "usr/share/gnome-shell/extensions" / POWER_MENU_UUID
  extension.mkdir(parents=True, exist_ok=True)
  shutil.copyfile(source / "extension" / "metadata.json", extension / "metadata.json")
  shutil.copyfile(source / "extension" / "extension.js", extension / "extension.js")
  gui = root / "usr/local/bin/gaokun3-reboot-tranquilos-gui"
  gui.parent.mkdir(parents=True, exist_ok=True)
  shutil.copyfile(source / "gaokun3-reboot-tranquilos-gui", gui)
  gui.chmod(0o755)
  desktop = root / "usr/share/applications/gaokun3-reboot-tranquilos.desktop"
  desktop.parent.mkdir(parents=True, exist_ok=True)
  shutil.copyfile(source / "gaokun3-reboot-tranquilos.desktop", desktop)
  data = json.loads(mode_file.read_text())
  extensions = data.setdefault("enabledExtensions", [])
  if POWER_MENU_UUID not in extensions:
    extensions.append(POWER_MENU_UUID)
  mode_file.write_text(json.dumps(data, indent=4) + "\n")
  print("installed the Reboot to TranquilOS power menu; log out and back in to load it")
  return True


def cmd_power_menu(args):
  install_power_menu(args.root)


def copy_tranquilos_boot(image, esp):
  mbr = validate_tranquilos_mbr(str(image))
  with tempfile.TemporaryDirectory(prefix="tranquilos-") as temp:
    files = extract_tranquilos_boot(str(image), mbr[0]["first_lba"], temp)
    needed = sum(os.path.getsize(path) for path in files.values()) + len(TRANQUILOS_ENTRY_TEXT)
    if shutil.disk_usage(esp).free < needed:
      fail(f"{esp}: not enough free space for the TranquilOS boot files")
    (esp / "EFI" / "TranquilOS").mkdir(parents=True, exist_ok=True)
    (esp / "boot").mkdir(exist_ok=True)
    (esp / "loader" / "entries").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(files["BOOTAA64.EFI"], esp / TRANQUILOS_LOADER)
    shutil.copyfile(files["boot.img"], esp / TRANQUILOS_BOOT)
    shutil.copyfile(files["huawei-gaokun3.dtb"], esp / TRANQUILOS_DTB)
    (esp / TRANQUILOS_ENTRY).write_text(TRANQUILOS_ENTRY_TEXT, encoding="utf-8")
  return mbr


def cmd_install(args):
  image = Path(args.tranquilos)
  esp = Path(args.esp)
  if not (esp / "loader" / "loader.conf").is_file():
    fail(f"{esp}: loader/loader.conf not found; use the mounted Ubuntu EFI system partition")
  if not (esp / "EFI" / "BOOT" / "BOOTAA64.EFI").is_file():
    fail(f"{esp}: systemd-boot was not found")
  if not list((esp / "EFI" / "Linux").glob("*.efi")):
    fail(f"{esp}: no UKI found under EFI/Linux")
  if (esp / "boot").exists() and not (esp / "boot").is_dir():
    fail(f"{esp}/boot exists and is not a directory")
  copy_tranquilos_boot(image, esp)
  if hasattr(os, "sync"):
    os.sync()
  print(f"installed TranquilOS boot entry into {esp}")
  print("keep the TranquilOS USB disk attached; its p2-p4 hold vendor, system and user")
  install_power_menu("/")


def partition_device(disk, number):
  if str(disk)[-1].isdigit():
    return Path(f"{disk}p{number}")
  return Path(f"{disk}{number}")


def update_data_partitions(image, mbr, data_disk, assume_yes):
  disk = Path(data_disk).resolve()
  try:
    mode = os.stat(disk).st_mode
  except OSError:
    fail(f"{data_disk}: cannot stat the data disk")
  if not stat.S_ISBLK(mode):
    fail(f"{data_disk}: not a block device")
  mounted = set()
  try:
    with open("/proc/self/mounts") as f:
      mounted = {line.split()[0] for line in f if line.strip()}
  except OSError:
    pass
  targets = []
  for number, entry in zip((2, 3, 4), mbr[1:]):
    part = partition_device(disk, number)
    if not part.is_block_device():
      fail(f"{part}: partition {number} of {disk} not found")
    result = subprocess.run(["blockdev", "--getsize64", str(part)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if result.returncode != 0:
      fail(f"{part}: cannot read the partition size")
    size = int(result.stdout.strip())
    if size != entry["sectors"] * 512:
      fail(f"{part}: size {size} does not match the TranquilOS image "
           f"({entry['sectors'] * 512}); re-merge and reflash the disk")
    if str(part) in mounted or str(part.resolve()) in mounted:
      fail(f"{part}: mounted; unmount it before updating")
    targets.append((number, part, entry))
  if not assume_yes:
    if not sys.stdin.isatty():
      fail("pass --yes to overwrite the TranquilOS data partitions")
    answer = input(f"Overwrite vendor/system/user partitions on {disk}? [y/N] ")
    if answer.lower() not in ("y", "yes"):
      fail("cancelled")
  for number, part, entry in targets:
    print(f"==> Writing {part} from TranquilOS partition {number}")
    subprocess.run(["dd", f"if={image}", f"of={part}", "bs=8M",
                    "iflag=skip_bytes,count_bytes",
                    f"skip={entry['first_lba'] * 512}",
                    f"count={entry['sectors'] * 512}",
                    "conv=fsync", "status=none"], check=True)
  if hasattr(os, "sync"):
    os.sync()


def cmd_update(args):
  image = Path(args.tranquilos)
  esp = Path(args.esp)
  if not (esp / "loader" / "loader.conf").is_file():
    fail(f"{esp}: loader/loader.conf not found; run install first")
  mbr = copy_tranquilos_boot(image, esp)
  if args.data_disk:
    update_data_partitions(image, mbr, args.data_disk, args.yes)
  if hasattr(os, "sync"):
    os.sync()
  print(f"updated the TranquilOS boot payload in {esp}")
  if args.data_disk:
    print(f"updated the TranquilOS data partitions on {args.data_disk}")


def main():
  parser = argparse.ArgumentParser()
  sub = parser.add_subparsers(dest="command", required=True)
  merge = sub.add_parser("merge")
  merge.add_argument("ubuntu")
  merge.add_argument("tranquilos")
  merge.add_argument("output")
  merge.add_argument("--force", action="store_true")
  merge.set_defaults(func=cmd_merge)
  verify = sub.add_parser("verify")
  verify.add_argument("image")
  verify.set_defaults(func=cmd_verify)
  install = sub.add_parser("install")
  install.add_argument("tranquilos")
  install.add_argument("--esp", default="/boot/efi")
  install.set_defaults(func=cmd_install)
  update = sub.add_parser("update")
  update.add_argument("tranquilos")
  update.add_argument("--esp", default="/boot/efi")
  update.add_argument("--data-disk")
  update.add_argument("--yes", action="store_true")
  update.set_defaults(func=cmd_update)
  power_menu = sub.add_parser("power-menu")
  power_menu.add_argument("root", nargs="?", default="/")
  power_menu.set_defaults(func=cmd_power_menu)
  args = parser.parse_args()
  args.func(args)


if __name__ == "__main__":
  main()
