import hashlib
import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
SNAP_SCRIPT = REPO_ROOT / "scripts" / "nt01-sensor-registry-snapshot.py"
ADDON_SCRIPT = REPO_ROOT / "scripts" / "build-nt01-sensor-addon.py"

MOCK_ADDON_TOOL = """
import json
from pathlib import Path

def read(path):
    raw = json.loads(Path(path).read_text(encoding='utf-8'))
    return [(n, m, bytes.fromhex(h)) for n, m, h in raw]

def write(path, items):
    out = [[n, m, d.hex()] for n, m, d in items]
    Path(path).write_text(json.dumps(out), encoding='utf-8')
"""


def _load_mod(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _build_capture(files: list[tuple[int, str, bytes]], uppercase: bool = False, trailing_ws: bool = False) -> str:
    ws = "   " if trailing_ws else ""
    lines = []
    for inode, path, data in files:
        lines.append(f"[0.10] NT01_REG_ENTRY {inode} {len(data)} {path}{ws}")
        for off in range(0, len(data), 96):
            chunk = data[off:off + 96]
            hx = chunk.hex().upper() if uppercase else chunk.hex()
            lines.append(f"[0.11] NT01_REG_BYTES {inode} {off} {hx}{ws}")
    lines.append(f"[0.20] NT01_REG_END {len(files)}{ws}")
    return "\n".join(lines) + "\n"


class TestSensorRegistrySnapshot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_mod(SNAP_SCRIPT, "nt01_sensor_registry_snapshot")

    def test_nsr1_sorting_zero_byte_and_multichunk(self):
        big = bytes(range(256))
        log = _build_capture(
            [
                (10, "/mnt/vendor/persist/sensors/z.bin", big),
                (11, "/mnt/vendor/persist/sensors/empty.bin", b""),
                (12, "/mnt/vendor/persist/sensors/a/cfg.txt", b"hello"),
            ],
            uppercase=True,
            trailing_ws=True,
        )
        blob, files = self.mod.snapshot(log)
        self.assertTrue(blob.startswith(b"NSR1"))
        self.assertEqual(set(files.keys()), {
            "/mnt/vendor/persist/sensors/a/cfg.txt",
            "/mnt/vendor/persist/sensors/empty.bin",
            "/mnt/vendor/persist/sensors/z.bin",
        })
        # Parse NSR1 binary format and confirm sorted order
        off = 4
        seen = []
        while off < len(blob):
            plen, dlen = struct.unpack_from("<II", blob, off)
            off += 8
            path = blob[off:off + plen - 1].decode()
            self.assertEqual(blob[off + plen - 1], 0)
            off += plen
            data = blob[off:off + dlen]
            off += dlen
            seen.append((path, data))
        self.assertEqual([p for p, _ in seen], sorted(files.keys()))
        self.assertEqual(dict(seen)["/mnt/vendor/persist/sensors/z.bin"], big)
        self.assertEqual(dict(seen)["/mnt/vendor/persist/sensors/empty.bin"], b"")

    def test_missing_shifted_trailing_and_traversal_errors(self):
        # Missing chunk must raise ValueError (NOT KeyError!)
        missing = (
            "NT01_REG_ENTRY 1 120 /mnt/vendor/persist/sensors/f.bin\n"
            f"NT01_REG_BYTES 1 0 {'aa' * 96}\n"
            "NT01_REG_END 1\n"
        )
        with self.assertRaises(ValueError):
            self.mod.snapshot(missing)

        # Shifted chunk sizes (95 + 25 = 120 total, but chunk 0 != 96!) must raise ValueError
        shifted = (
            "NT01_REG_ENTRY 1 120 /mnt/vendor/persist/sensors/f.bin\n"
            f"NT01_REG_BYTES 1 0 {'aa' * 95}\n"
            f"NT01_REG_BYTES 1 96 {'bb' * 25}\n"
            "NT01_REG_END 1\n"
        )
        with self.assertRaises(ValueError):
            self.mod.snapshot(shifted)

        # Trailing extra chunk
        trailing = (
            "NT01_REG_ENTRY 1 4 /mnt/vendor/persist/sensors/f.bin\n"
            "NT01_REG_BYTES 1 0 deadbeef\n"
            "NT01_REG_BYTES 2 0 cafe\n"
            "NT01_REG_END 1\n"
        )
        with self.assertRaises(ValueError):
            self.mod.snapshot(trailing)

        # Path traversal
        trav = (
            "NT01_REG_ENTRY 1 1 /mnt/vendor/persist/sensors/../secret\n"
            "NT01_REG_BYTES 1 0 aa\n"
            "NT01_REG_END 1\n"
        )
        with self.assertRaises(ValueError):
            self.mod.snapshot(trav)

    def test_cli_roundtrip_and_same_base_out_error(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            addon_tool = tdp / "addon_tool.py"
            addon_tool.write_text(MOCK_ADDON_TOOL, encoding="utf-8")
            base = tdp / "base.addon"
            base.write_text(json.dumps([["existing/file", 0o644, "0102"]]), encoding="utf-8")
            out = tdp / "out.addon"
            log = tdp / "cap.log"
            log.write_text(_build_capture([(1, "/mnt/vendor/persist/sensors/s.dat", b"1234")]), encoding="utf-8")

            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
            res = subprocess.run(
                [sys.executable, str(SNAP_SCRIPT), "--log", str(log), "--addon-tool", str(addon_tool), "--base", str(base), "--out", str(out)],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("1 files", res.stdout)

            # --base == --out rejected
            res2 = subprocess.run(
                [sys.executable, str(SNAP_SCRIPT), "--log", str(log), "--addon-tool", str(addon_tool), "--base", str(base), "--out", str(base)],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res2.returncode, 2)


class TestBuildSensorAddon(unittest.TestCase):
    def _setup_fixture(self, tdp: Path):
        addon_tool = tdp / "addon_tool.py"
        addon_tool.write_text(MOCK_ADDON_TOOL, encoding="utf-8")
        base = tdp / "base.addon"
        base.write_text(json.dumps([["base/keep", 0o644, "ab"]]), encoding="utf-8")
        stock = tdp / "stock"
        f1 = stock / "vendor/etc/sensors/sns_reg_config"
        f2 = stock / "vendor/etc/sensors/config/json.lst"
        f3 = stock / "vendor/etc/sensors/config/accel.json"
        for p, body in ((f1, b"reg=1\n"), (f2, b"accel.json\n"), (f3, b"{}\n")):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(body)
        hashes = tdp / "hashes.txt"
        hashes.write_text(
            "# comment line\n\n"
            f"{hashlib.sha256(f1.read_bytes()).hexdigest().upper()}  */vendor/etc/sensors/sns_reg_config\n"
            f"{hashlib.sha256(f2.read_bytes()).hexdigest()}  /vendor/etc/sensors/config/json.lst\n"
            f"{hashlib.sha256(f3.read_bytes()).hexdigest()} */vendor/etc/sensors/config/accel.json\n",
            encoding="utf-8",
        )
        devinfo = tdp / "soc0.json"
        devinfo.write_text(
            json.dumps({
                "/sys/devices/soc0/hw_platform": "QRD",
                "/sys/devices/soc0/platform_subtype": "0",
                "/sys/devices/soc0/platform_subtype_id": "0",
                "/sys/devices/soc0/platform_version": "1",
                "/sys/devices/soc0/revision": "2.0",
                "/sys/devices/soc0/soc_id": "557",
            }),
            encoding="utf-8",
        )
        return addon_tool, base, stock, hashes, devinfo

    def test_happy_path_with_comments_uppercase_and_star_prefix(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            addon_tool, base, stock, hashes, devinfo = self._setup_fixture(tdp)
            out = tdp / "out.addon"
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
            res = subprocess.run(
                [
                    sys.executable, str(ADDON_SCRIPT),
                    "--addon-tool", str(addon_tool),
                    "--base", str(base),
                    "--stock", str(stock),
                    "--device-hashes", str(hashes),
                    "--device-info", str(devinfo),
                    "--out", str(out),
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("9 inputs", res.stdout)

    def test_hash_mismatch_missing_control_and_bad_soc0(self):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            addon_tool, base, stock, hashes, devinfo = self._setup_fixture(tdp)
            out = tdp / "out.addon"

            # Non-string soc0 field -> ValueError (non-zero exit, mentions soc0)
            bad_soc0 = tdp / "bad_soc0.json"
            bad_soc0.write_text(json.dumps({"/sys/devices/soc0/hw_platform": 123}), encoding="utf-8")
            res = subprocess.run(
                [
                    sys.executable, str(ADDON_SCRIPT),
                    "--addon-tool", str(addon_tool), "--base", str(base), "--stock", str(stock),
                    "--device-hashes", str(hashes), "--device-info", str(bad_soc0), "--out", str(out),
                ],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("ValueError", res.stderr)

            # Missing control file -> ValueError
            bad_hashes = tdp / "bad_hashes.txt"
            bad_hashes.write_text(
                f"{hashlib.sha256((stock / 'vendor/etc/sensors/config/accel.json').read_bytes()).hexdigest()} /vendor/etc/sensors/config/accel.json\n",
                encoding="utf-8",
            )
            res2 = subprocess.run(
                [
                    sys.executable, str(ADDON_SCRIPT),
                    "--addon-tool", str(addon_tool), "--base", str(base), "--stock", str(stock),
                    "--device-hashes", str(bad_hashes), "--device-info", str(devinfo), "--out", str(out),
                ],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(res2.returncode, 0)
            self.assertIn("Missing stock registry control files", res2.stderr)

            # Hash mismatch -> ValueError
            (stock / "vendor/etc/sensors/sns_reg_config").write_bytes(b"corrupted")
            res3 = subprocess.run(
                [
                    sys.executable, str(ADDON_SCRIPT),
                    "--addon-tool", str(addon_tool), "--base", str(base), "--stock", str(stock),
                    "--device-hashes", str(hashes), "--device-info", str(devinfo), "--out", str(out),
                ],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(res3.returncode, 0)
            self.assertIn("Device hash mismatch", res3.stderr)


if __name__ == "__main__":
    unittest.main()
