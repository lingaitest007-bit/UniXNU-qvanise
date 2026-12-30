import gzip
import os
from pathlib import Path
import stat
import struct
import subprocess
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
DSU_SCRIPT = REPO_ROOT / "tools" / "veloboot-dsu.sh"


def _make_mock_env(td: Path, status_sequence: list[str], push_fail: bool = False):
    bin_dir = td / "bin"
    bin_dir.mkdir()
    tmp_dir = td / "tmp"
    tmp_dir.mkdir()
    state_file = td / "poll_count.txt"
    state_file.write_text("0", encoding="utf-8")
    seq_file = td / "status_seq.txt"
    seq_file.write_text("\n".join(status_sequence) + "\n", encoding="utf-8")
    log_file = td / "adb_calls.log"
    pushed_copy = td / "pushed.img.gz"

    # Zero-latency sleep shim
    sleep_sh = bin_dir / "sleep"
    sleep_sh.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    sleep_sh.chmod(sleep_sh.stat().st_mode | stat.S_IXUSR)

    mock_adb = bin_dir / "mock-adb"
    mock_adb.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
echo "$*" >> "{log_file}"
if [ "${{1:-}}" = "push" ]; then
  cp "$2" "{pushed_copy}"
  {"exit 1" if push_fail else "exit 0"}
fi
if [ "${{1:-}}" = "shell" ]; then
  shift
  cmd="$*"
  if [ "$cmd" = "gsi_tool status" ]; then
    idx=$(cat "{state_file}")
    echo $((idx + 1)) > "{state_file}"
    line=$(sed -n "$((idx + 1))p" "{seq_file}")
    if [ -z "$line" ]; then
      line=$(tail -n 1 "{seq_file}")
    fi
    printf '%s\\r\\n' "$line"
    exit 0
  fi
  echo "OK: $cmd"
  exit 0
fi
exit 0
""",
        encoding="utf-8",
    )
    mock_adb.chmod(mock_adb.stat().st_mode | stat.S_IXUSR)

    env = dict(os.environ)
    env["ADB"] = str(mock_adb)
    env["TMPDIR"] = str(tmp_dir)
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    return env, tmp_dir, log_file, pushed_copy


class TestVelobootDsu(unittest.TestCase):
    def _run(self, args: list[str], env: dict[str, str]):
        return subprocess.run(
            ["bash", str(DSU_SCRIPT), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_help_and_invalid_subcommand(self):
        with tempfile.TemporaryDirectory() as td:
            env, _, _, _ = _make_mock_env(Path(td), ["not installed"])
            for flag in ("help", "-h", "--help"):
                r = self._run([flag], env)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("Usage:", r.stdout)
            bad = self._run(["unknown-action"], env)
            self.assertEqual(bad.returncode, 2)

    def test_status_and_discard(self):
        with tempfile.TemporaryDirectory() as td:
            env, _, log_file, _ = _make_mock_env(Path(td), ["installed (disabled)"])
            r1 = self._run(["status"], env)
            self.assertEqual(r1.returncode, 0, r1.stderr)
            self.assertIn("installed (disabled)", r1.stdout)
            r2 = self._run(["discard"], env)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertIn("ACTION_DISCARD_INSTALL", log_file.read_text(encoding="utf-8"))

    def test_create_polls_past_not_installed_and_unmatched_quote(self):
        with tempfile.TemporaryDirectory() as td:
            env, _, _, _ = _make_mock_env(
                Path(td),
                [
                    "not installed",
                    "uninstalled",
                    "can't read status yet",
                    "installed (disabled)",
                ],
            )
            r = self._run(["create", "32", "2", "slot_a"], env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Ready: installed (disabled)", r.stdout)

    def test_create_timeout_does_not_match_not_installed(self):
        with tempfile.TemporaryDirectory() as td:
            env, _, _, _ = _make_mock_env(Path(td), ["not installed"])
            r = self._run(["create", "16", "1", "veloboot"], env)
            self.assertEqual(r.returncode, 1)
            self.assertIn("Timed out", r.stderr)

    def test_create_dual_sparse_image_and_temp_cleanup(self):
        with tempfile.TemporaryDirectory() as td:
            env, tmp_dir, _, pushed = _make_mock_env(Path(td), ["not installed", "installed"])
            r = self._run(["create-dual", "48", "32", "dual_slot"], env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("userdata_gsi=48 GiB, system_gsi=32 GiB", r.stdout)
            # Verify pushed gzipped Android sparse image header & 0xCAC3 chunk
            raw = gzip.decompress(pushed.read_bytes())
            magic, maj, min_, fhdr, chdr, blksz, total_blks, total_chunks, _ = struct.unpack_from("<IHHHHIIII", raw, 0)
            self.assertEqual(magic, 0xED26FF3A)
            self.assertEqual((maj, min_, fhdr, chdr, blksz, total_chunks), (1, 0, 28, 12, 4096, 1))
            self.assertEqual(total_blks, 32 * 262144)
            ctype, _, cblks, csz = struct.unpack_from("<HHII", raw, 28)
            self.assertEqual((ctype, cblks, csz), (0xCAC3, 32 * 262144, 12))
            # Verify temp file cleaned up
            self.assertEqual(list(tmp_dir.iterdir()), [])

        # Also verify temp file cleanup on adb push failure
        with tempfile.TemporaryDirectory() as td:
            env, tmp_dir, _, _ = _make_mock_env(Path(td), ["installed"], push_fail=True)
            r = self._run(["create-dual", "32", "32", "dual_slot"], env)
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual(list(tmp_dir.iterdir()), [])

    def test_argument_validation_rejects_octal_small_and_dot_slots(self):
        with tempfile.TemporaryDirectory() as td:
            env, _, _, _ = _make_mock_env(Path(td), ["installed"])
            bad_cases = [
                ["create", "08", "1", "veloboot"],
                ["create", "010", "1", "veloboot"],
                ["create", "7", "1", "veloboot"],
                ["create", "abc", "1", "veloboot"],
                ["create", "16", "0", "veloboot"],
                ["create", "16", "01", "veloboot"],
                ["create", "16", "1", "."],
                ["create", "16", "1", ".."],
                ["create", "16", "1", "bad/slot"],
                ["create-dual", "08", "16", "veloboot"],
                ["create-dual", "16", "010", "veloboot"],
                ["create-dual", "16", "16", ".."],
            ]
            for argv in bad_cases:
                r = self._run(argv, env)
                self.assertEqual(r.returncode, 2, f"Expected rc=2 for {argv}, got {r.returncode}: {r.stderr}")


if __name__ == "__main__":
    unittest.main()
