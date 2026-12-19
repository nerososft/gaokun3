#!/usr/bin/env python3
import importlib.util
import json
import os
import struct
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
  "tranquilos_image", REPO / "scripts" / "tranquilos-image.py")
ti = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ti)


def run(*args):
  subprocess.run(args, check=True, stdout=subprocess.DEVNULL)


def newfile(path, size):
  with open(path, "wb") as f:
    f.truncate(size)


def make_fat(path, size_mb, files, dirs):
  newfile(path, size_mb * 1024 * 1024)
  run("mformat", "-F", "-v", "EFI", "-i", path, "::")
  for directory in dirs:
    run("mmd", "-i", path, "::/" + directory)
  for target, source in files.items():
    run("mcopy", "-i", path, source, "::/" + target)


def make_ext(path, size_mb, fstype):
  newfile(path, size_mb * 1024 * 1024)
  run("mke2fs", "-q", "-F", "-t", fstype, "-b", "1024", path)


def write_protective_mbr(path, total_sectors):
  with open(path, "r+b") as f:
    mbr = bytearray(512)
    entry = bytearray(16)
    entry[1:4] = b"\xff\xff\xff"
    entry[4] = 0xEE
    entry[5:8] = b"\xff\xff\xff"
    struct.pack_into("<II", entry, 8, 1, min(total_sectors - 1, 0xFFFFFFFF))
    mbr[446:462] = entry
    mbr[510:512] = b"\x55\xaa"
    f.write(mbr)


def write_mbr(path, starts, sizes):
  with open(path, "r+b") as f:
    mbr = bytearray(512)
    for index, (start, size) in enumerate(zip(starts, sizes)):
      entry = bytearray(16)
      entry[1:4] = b"\xff\xff\xff"
      entry[4] = 0x0C if index == 0 else 0x83
      entry[5:8] = b"\xff\xff\xff"
      struct.pack_into("<II", entry, 8, start * 2048, size * 2048)
      mbr[446 + index * 16:446 + (index + 1) * 16] = entry
    mbr[510:512] = b"\x55\xaa"
    f.seek(0)
    f.write(mbr)


class TranquilosImageTest(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    cls.temp = tempfile.TemporaryDirectory(prefix="tranquilos-test-")
    base = Path(cls.temp.name)
    loader = base / "BOOTAA64.EFI"
    loader.write_bytes(b"MZ" + b"\0" * 62)
    uki = base / "ubuntu.efi"
    uki.write_bytes(b"fake uki")
    boot = base / "boot.img"
    newfile(boot, 2 * 1024 * 1024)
    dtb = base / "huawei-gaokun3.dtb"
    dtb.write_bytes(b"\xd0\x0d\xfe\xed" + b"\0" * 60)
    loader_conf = base / "loader.conf"
    loader_conf.write_text("default @saved\ntimeout 5\n")

    esp = base / "ubuntu-esp.img"
    make_fat(esp, 16, {
      "EFI/BOOT/BOOTAA64.EFI": str(loader),
      "EFI/systemd/systemd-bootaa64.efi": str(loader),
      "EFI/Linux/ubuntu-test.efi": str(uki),
      "loader/loader.conf": str(loader_conf),
    }, ["EFI", "EFI/BOOT", "EFI/systemd", "EFI/Linux", "loader"])
    root = base / "ubuntu-root.img"
    make_ext(root, 16, "ext4")
    cls.ubuntu = base / "ubuntu.img"
    total = (1 + 16 + 16 + 1) * 1024 * 1024
    newfile(cls.ubuntu, total)
    with open(cls.ubuntu, "r+b") as out:
      out.seek(1024 * 1024)
      out.write(esp.read_bytes())
      out.seek(17 * 1024 * 1024)
      out.write(root.read_bytes())
    parts = [
      {"name": "EFI", "type": ti.ESP_TYPE, "guid": uuid.uuid4(),
       "first_lba": 2048, "last_lba": 2048 + 16 * 2048 - 1, "sectors": 16 * 2048},
      {"name": "rootfs", "type": ti.LINUX_TYPE, "guid": uuid.uuid4(),
       "first_lba": 17 * 2048, "last_lba": 17 * 2048 + 16 * 2048 - 1,
       "sectors": 16 * 2048},
    ]
    ti.write_gpt(str(cls.ubuntu), total // 512, parts)
    write_protective_mbr(str(cls.ubuntu), total // 512)

    tq_esp = base / "tq-esp.img"
    make_fat(tq_esp, 16, {
      "EFI/BOOT/BOOTAA64.EFI": str(loader),
      "boot/boot.img": str(boot),
      "boot/huawei-gaokun3.dtb": str(dtb),
    }, ["EFI", "EFI/BOOT", "boot"])
    tq_vendor = base / "tq-vendor.img"
    tq_system = base / "tq-system.img"
    tq_user = base / "tq-user.img"
    make_ext(tq_vendor, 2, "ext2")
    make_ext(tq_system, 4, "ext2")
    make_ext(tq_user, 8, "ext2")
    cls.tranquilos = base / "gaokun3-esp.img"
    sizes = [16, 2, 4, 8]
    starts = [1, 17, 19, 23]
    newfile(cls.tranquilos, 31 * 1024 * 1024)
    with open(cls.tranquilos, "r+b") as out:
      for start, source in zip(starts, [tq_esp, tq_vendor, tq_system, tq_user]):
        out.seek(start * 1024 * 1024)
        out.write(source.read_bytes())
    write_mbr(str(cls.tranquilos), starts, sizes)

  @classmethod
  def tearDownClass(cls):
    cls.temp.cleanup()

  def test_merge_and_verify(self):
    output = Path(self.temp.name) / "dual.img"
    result = subprocess.run(
      [str(REPO / "scripts" / "tranquilos-image.py"), "merge",
       str(self.ubuntu), str(self.tranquilos), str(output), "--force"],
      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    self.assertEqual(result.returncode, 0, result.stderr)
    gpt = ti.parse_gpt(str(output))
    self.assertEqual([p["name"] for p in gpt["partitions"]],
                     ["EFI", "vendor", "system", "user", "rootfs"])
    self.assertEqual([p["sectors"] // 2048 for p in gpt["partitions"]],
                     [16, 2, 4, 8, 16])
    mbr = ti.read_mbr(str(output))
    self.assertEqual(mbr[0]["type"], 0xEE)
    for index, part in zip((1, 2, 3), gpt["partitions"][1:4]):
      self.assertEqual(mbr[index]["type"], 0x83)
      self.assertEqual(mbr[index]["first_lba"], part["first_lba"])
      self.assertEqual(mbr[index]["sectors"], part["sectors"])
    result = subprocess.run(
      [str(REPO / "scripts" / "tranquilos-image.py"), "verify", str(output)],
      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    self.assertEqual(result.returncode, 0, result.stderr)
    spec = ti.mtools_spec(str(output), gpt["partitions"][0]["first_lba"])
    entry = ti.mtools("type", "-i", spec, "::/" + ti.TRANQUILOS_ENTRY).stdout
    self.assertIn("efi        /EFI/TranquilOS/BOOTAA64.EFI", entry)

  def test_merge_refuses_to_overwrite_without_force(self):
    output = Path(self.temp.name) / "existing.img"
    output.write_bytes(b"x")
    result = subprocess.run(
      [str(REPO / "scripts" / "tranquilos-image.py"), "merge",
       str(self.ubuntu), str(self.tranquilos), str(output)],
      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    self.assertNotEqual(result.returncode, 0)
    self.assertIn("--force", result.stderr)
    self.assertEqual(output.read_bytes(), b"x")

  def test_install_into_esp_directory(self):
    esp = Path(self.temp.name) / "esp"
    (esp / "loader").mkdir(parents=True)
    (esp / "EFI" / "BOOT").mkdir(parents=True)
    (esp / "EFI" / "Linux").mkdir(parents=True)
    (esp / "loader" / "loader.conf").write_text("default @saved\n")
    (esp / "EFI" / "BOOT" / "BOOTAA64.EFI").write_bytes(b"x")
    (esp / "EFI" / "Linux" / "ubuntu-test.efi").write_bytes(b"x")
    result = subprocess.run(
      [str(REPO / "scripts" / "tranquilos-image.py"), "install",
       str(self.tranquilos), "--esp", str(esp)],
      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    self.assertEqual(result.returncode, 0, result.stderr)
    for name in (ti.TRANQUILOS_LOADER, ti.TRANQUILOS_BOOT, ti.TRANQUILOS_DTB,
                 ti.TRANQUILOS_ENTRY):
      self.assertTrue((esp / name).is_file(), name)
    self.assertIn("efi", (esp / ti.TRANQUILOS_ENTRY).read_text())

  def test_power_menu(self):
    root = Path(self.temp.name) / "root"
    modes = root / "usr/share/gnome-shell/modes"
    modes.mkdir(parents=True)
    (modes / "ubuntu.json").write_text(json.dumps({
      "parentMode": "user",
      "enabledExtensions": ["ubuntu-dock@ubuntu.com"],
    }))
    result = subprocess.run(
      [str(REPO / "scripts" / "tranquilos-image.py"), "power-menu", str(root)],
      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    self.assertEqual(result.returncode, 0, result.stderr)
    data = json.loads((modes / "ubuntu.json").read_text())
    self.assertEqual(data["enabledExtensions"],
                     ["ubuntu-dock@ubuntu.com", ti.POWER_MENU_UUID])
    extension = root / "usr/share/gnome-shell/extensions" / ti.POWER_MENU_UUID
    self.assertTrue((extension / "extension.js").is_file())
    self.assertTrue((extension / "metadata.json").is_file())
    gui = root / "usr/local/bin/gaokun3-reboot-tranquilos-gui"
    self.assertTrue(gui.is_file())
    self.assertEqual(gui.stat().st_mode & 0o777, 0o755)
    self.assertTrue((root / "usr/share/applications" /
                     "gaokun3-reboot-tranquilos.desktop").is_file())

  def test_update_esp_payload(self):
    esp = Path(self.temp.name) / "update-esp"
    (esp / "loader").mkdir(parents=True)
    (esp / "loader" / "loader.conf").write_text("default @saved\n")
    result = subprocess.run(
      [str(REPO / "scripts" / "tranquilos-image.py"), "update",
       str(self.tranquilos), "--esp", str(esp)],
      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    self.assertEqual(result.returncode, 0, result.stderr)
    for name in (ti.TRANQUILOS_LOADER, ti.TRANQUILOS_BOOT, ti.TRANQUILOS_DTB,
                 ti.TRANQUILOS_ENTRY):
      self.assertTrue((esp / name).is_file(), name)


if __name__ == "__main__":
  unittest.main()
