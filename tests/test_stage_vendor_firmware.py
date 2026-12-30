import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "stage_vendor_firmware.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("stage_vendor_firmware", SCRIPT_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _count_trailing_literals(comp: bytes) -> int:
    """Parse an LZ4 raw block and return the literal length of the final sequence."""
    i = 0
    n = len(comp)
    last_lit = 0
    while i < n:
        token = comp[i]
        i += 1
        lit = token >> 4
        if lit == 15:
            while True:
                b = comp[i]
                i += 1
                lit += b
                if b != 255:
                    break
        i += lit
        last_lit = lit
        if i == n:
            break
        i += 2  # offset
        ml = token & 0x0F
        if ml == 15:
            while True:
                b = comp[i]
                i += 1
                ml += b
                if b != 255:
                    break
    return last_lit


class TestStageVendorFirmware(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_mod()

    def test_lz4_roundtrip_and_lastliterals_boundary(self):
        # Empty & 1..20 byte boundaries
        for n in range(0, 21):
            payload = bytes((i * 7) & 0xFF for i in range(n))
            comp = self.mod.lz4_raw_compress(payload)
            self.assertEqual(self.mod.lz4_raw_decompress(comp, len(payload)), payload)

        # Specific regression: b"ABCDABCDXY" previously emitted a match leaving only 2 trailing literals (< 5!)
        edge = b"ABCDABCDXY"
        comp_edge = self.mod.lz4_raw_compress(edge)
        self.assertEqual(self.mod.lz4_raw_decompress(comp_edge, len(edge)), edge)
        self.assertGreaterEqual(_count_trailing_literals(comp_edge), 5)

        # Repeating data >= 32B must compress and still end with >= 5 trailing literals
        rep = b"ABCD" * 200 + b"12345"
        comp_rep = self.mod.lz4_raw_compress(rep)
        self.assertLess(len(comp_rep), len(rep))
        self.assertEqual(self.mod.lz4_raw_decompress(comp_rep, len(rep)), rep)
        self.assertGreaterEqual(_count_trailing_literals(comp_rep), 5)

        # Incompressible + >64KB offset test
        incomp = bytes(((i * 131 + 17) ^ (i >> 3)) & 0xFF for i in range(70000))
        big = b"WXYZ" * 16 + incomp + b"WXYZ" * 16
        comp_big = self.mod.lz4_raw_compress(big)
        self.assertEqual(self.mod.lz4_raw_decompress(comp_big, len(big)), big)
        self.assertGreaterEqual(_count_trailing_literals(comp_big), 5)

    def test_lz4_decompress_bounds_errors(self):
        bad_inputs = [
            (b"\xf0", 20),             # truncated lit_len ext
            (b"\x50abc", 5),           # truncated literal payload
            (b"\x40abcd\x01", 8),      # truncated offset (1 byte)
            (b"\x40abcd\x00\x00", 8),  # zero offset
            (b"\x40abcd\x09\x00", 8),  # offset > len(out)
            (b"\x4fabcd\x04\x00", 30), # truncated match_len ext
            (b"\x40abcd", 10),         # decompressed size mismatch
        ]
        for raw, exp_sz in bad_inputs:
            with self.assertRaises(ValueError):
                self.mod.lz4_raw_decompress(raw, exp_sz)

    def test_multi_subdir_policy_files_no_collision(self):
        with tempfile.TemporaryDirectory() as td:
            fw = Path(td) / "fw"
            p1 = fw / "ipados-27.0.1-24A446" / "OS" / "manifest.header.bin"
            p2 = fw / "ipados-27.0.1-24A446" / "SystemOS" / "manifest.header.bin"
            p3 = fw / "ipados-26.5.2-23F84" / "OS" / "manifest.header.bin"
            for idx, p in enumerate((p1, p2, p3), start=1):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(f"hdr-{idx}".encode())

            amb = {"manifest.header.bin"}
            self.assertEqual(
                self.mod._find_input_file(fw, "kernel/scripts/policies/ipados-27.0.1-24A446/OS/manifest.header.bin", ambiguous_names=amb),
                p1,
            )
            self.assertEqual(
                self.mod._find_input_file(fw, "kernel/scripts/policies/ipados-27.0.1-24A446/SystemOS/manifest.header.bin", ambiguous_names=amb),
                p2,
            )
            self.assertEqual(
                self.mod._find_input_file(fw, "kernel/scripts/policies/ipados-26.5.2-23F84/OS/manifest.header.bin", ambiguous_names=amb),
                p3,
            )
            # Missing OS subdir MUST return None instead of colliding with another subdir!
            self.assertIsNone(
                self.mod._find_input_file(fw, "kernel/scripts/policies/macos-27.3-26C5035r/OS/manifest.header.bin", ambiguous_names=amb)
            )

    def test_manifest_path_traversal_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            m = Path(td) / "proprietary-files.txt"
            for bad in ("../escape.bin", "/etc/passwd", "a/../../b.bin", "a\\b.bin"):
                m.write_text(f"{bad}|{'0' * 64}|4|test\n", encoding="utf-8")
                with self.assertRaises(ValueError):
                    self.mod.parse_manifest(m)

    def test_stage_all_roundtrip_and_gcc_syntax_check(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            repo = tdp / "repo"
            fw = tdp / "fw"
            repo.mkdir()
            fw.mkdir()

            blobs = {
                ".cache/firmware/adreno/a750_gmu.bin": b"GMU_TEST_DATA_" * 32 + b"TAIL1",
                ".cache/firmware/adreno/a750_sqe.fw": b"SQE_TEST_DATA_" * 20 + b"TAIL2",
                ".cache/firmware/adreno/a750_aqe.fw": b"AQE_TEST_DATA_" * 16 + b"TAIL3",
                ".cache/firmware/adreno/a750_zap.mdt": b"\x7fELF" + b"\x11" * 60,
                ".cache/firmware/adreno/a750_zap.b01": b"\x22" * 48,
                "kernel/scripts/policies/ipados-27.0.1-24A446/OS/manifest.header.bin": b"OS_HDR_24A446",
                "kernel/scripts/policies/ipados-27.0.1-24A446/SystemOS/manifest.header.bin": b"SYSOS_HDR_24A446",
            }
            lines = []
            for rel, data in blobs.items():
                sha = hashlib.sha256(data).hexdigest()
                lines.append(f"{rel}|{sha}|{len(data)}|synthetic")
                dst = fw / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(data)
            (repo / "proprietary-files.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")

            self.mod.stage_all(repo, fw, require_all=True)

            fw_dir = repo / "kernel" / "gmu" / "firmware"
            self.assertTrue((fw_dir / "FirmwareBytes.inc").is_file())
            self.assertTrue((fw_dir / "Nt01ZapImage.h").is_file())
            self.assertEqual(
                (repo / "kernel/scripts/policies/ipados-27.0.1-24A446/OS/manifest.header.bin").read_bytes(),
                b"OS_HDR_24A446",
            )
            self.assertEqual(
                (repo / "kernel/scripts/policies/ipados-27.0.1-24A446/SystemOS/manifest.header.bin").read_bytes(),
                b"SYSOS_HDR_24A446",
            )

            # Verify generated headers compile cleanly via gcc -x c++ -std=c++17 -fsyntax-only
            if shutil.which("gcc"):
                probe_cpp = tdp / "probe_headers.cpp"
                probe_cpp.write_text(
                    '#include <stdint.h>\n'
                    '#include "FirmwareBytes.inc"\n'
                    '#include "Nt01ZapImage.h"\n'
                    'static_assert(GmuBytes > 0 && SqeBytes > 0 && AqeBytes > 0, "ok");\n',
                    encoding="utf-8",
                )
                res = subprocess.run(
                    ["gcc", "-x", "c++", "-std=c++17", "-fsyntax-only", f"-I{fw_dir}", str(probe_cpp)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(res.returncode, 0, res.stderr)

            # Verify verify_roundtrip_from_headers succeeds
            rt_work = tdp / "rt"
            rt_work.mkdir()
            self.mod.verify_roundtrip_from_headers(repo, fw_dir, rt_work)

            # CLI exit code check (missing required arg -> exit 2)
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
            proc = subprocess.run(
                [sys.executable, str(SCRIPT_PATH)],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
