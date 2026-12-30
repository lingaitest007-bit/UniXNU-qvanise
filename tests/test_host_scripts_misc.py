import hashlib
import importlib.util
import os
from pathlib import Path
import struct
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_mod(rel_path: str, mod_name: str):
    path = REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(mod_name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _make_adt_node(name: str, props: list[tuple[str, bytes]], children: list[bytes] = ()) -> bytes:
    all_props = [("name", name.encode("ascii") + b"\x00")] + list(props)
    out = bytearray(struct.pack("<II", len(all_props), len(children)))
    for k, v in all_props:
        out.extend(k.encode("ascii").ljust(32, b"\x00"))
        out.extend(struct.pack("<I", len(v)))
        out.extend(v)
        pad = (-len(v)) & 3
        if pad:
            out.extend(b"\x00" * pad)
    for c in children:
        out.extend(c)
    return bytes(out)


class TestHostScriptsMisc(unittest.TestCase):
    def test_prepare_nt01_kernel_inputs(self):
        script = REPO_ROOT / "scripts" / "prepare-nt01-kernel-inputs.py"
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src = tdp / "src"
            src.mkdir()
            (src / "sub").mkdir()
            (src / "sub/cmd.json").write_text('{"dir": "@NT01_INPUTS@/x"}\n', encoding="utf-8")
            (src / "relocation-files.txt").write_text("sub/cmd.json\n", encoding="utf-8")
            archive = tdp / "inputs.tar.gz"
            with tarfile.open(archive, "w:gz") as tf:
                tf.add(src / "sub/cmd.json", arcname="sub/cmd.json")
                tf.add(src / "relocation-files.txt", arcname="relocation-files.txt")
            sha = hashlib.sha256(archive.read_bytes()).hexdigest().upper()
            dest = tdp / "out-inputs"

            res = subprocess.run(
                [sys.executable, str(script), "--archive", str(archive), "--sha256", sha, "--dest", str(dest)],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn(str(dest.resolve()), (dest / "sub/cmd.json").read_text(encoding="utf-8"))
            self.assertEqual((dest / "source-archive.sha256").read_text(encoding="utf-8").strip(), sha.lower())

            # Traversal record must fail and clean up temp dir
            (src / "relocation-files.txt").write_text("../escape.txt\n", encoding="utf-8")
            bad_archive = tdp / "bad.tar.gz"
            with tarfile.open(bad_archive, "w:gz") as tf:
                tf.add(src / "relocation-files.txt", arcname="relocation-files.txt")
            bad_sha = hashlib.sha256(bad_archive.read_bytes()).hexdigest()
            dest2 = tdp / "out-bad"
            res2 = subprocess.run(
                [sys.executable, str(script), "--archive", str(bad_archive), "--sha256", bad_sha, "--dest", str(dest2)],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(res2.returncode, 0)
            self.assertFalse(dest2.exists())
            self.assertEqual(list(tdp.glob(".kernel-inputs-*")), [])

    def test_wifi_userspace_addon_roundtrip_with_pack_m2a_addon(self):
        wifi_mod = _load_mod("scripts/stage-nt01-wifi-userspace.py", "stage_nt01_wifi_userspace")
        m2a_mod = _load_mod("os/ipados-18.6.2-22G100/scripts/pack_m2a_addon_22G100.py", "pack_m2a_addon_22G100")

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            bundle = tdp / "Metal2Adreno.bundle"
            bundle.mkdir()
            (bundle / "Metal2Adreno").write_bytes(b"FAKE_MACHO_DATA")
            (bundle / "Info.plist").write_bytes(b"<plist/>")
            out_addon = tdp / "gpuaddon.bin"
            m2a_mod.pack_addon(bundle, out_addon)

            entries = wifi_mod.addon_entries(out_addon)
            self.assertIn("addons/Metal2Adreno.bundle/Metal2Adreno", entries)
            mode, digest = entries["addons/Metal2Adreno.bundle/Metal2Adreno"]
            self.assertEqual(mode, 0o755)
            self.assertEqual(digest, hashlib.sha256(b"FAKE_MACHO_DATA").digest())

            # Test modules() parser
            tc_path = tdp / "trust.bin"
            m1, m2 = b"MOD1DATA", b"MOD2PAYLOAD"
            off1 = 12
            off2 = 12 + len(m1)
            tc_path.write_bytes(struct.pack("<III", 2, off1, off2) + m1 + m2)
            self.assertEqual(wifi_mod.modules(tc_path), [m1, m2])

            # Malformed addon with length=0 must raise ValueError
            bad_addon = tdp / "bad.bin"
            bad_body = struct.pack("<IIQQ", 0, 0o644, 0, 0)
            bad_addon.write_bytes(b"NGPUADD2" + struct.pack("<IIQ", 1, 0, 24 + len(bad_body)) + bad_body)
            with self.assertRaises(ValueError):
                wifi_mod.addon_entries(bad_addon)

    def test_build_qvanise_kernel_rewrite_and_env_parameterization(self):
        bk_mod = _load_mod("scripts/build-qvanise-kernel.py", "build_qvanise_kernel")
        tpl = ["clang++", "-O2", "-MD", "-MF", "a.d", "-c", "old/Src.cpp", "-o", "old/Src.o"]
        rewritten = bk_mod.rewrite_compile_cmd(tpl, Path("/new/Foo.cpp"), Path("/out/Foo.o"), ["-DTEST=1"], opt="-Oz")
        self.assertEqual(rewritten, ["clang++", "-Oz", "-c", "/new/Foo.cpp", "-o", "/out/Foo.o", "-DTEST=1"])

        # Missing source placeholder must raise ValueError
        with self.assertRaises(ValueError):
            bk_mod.rewrite_compile_cmd(["clang++", "-O2", "-o", "x.o"], Path("a.cpp"), Path("b.o"), [])

        # Confirm SDKROOT_IOS and LLVM_OBJCOPY env parameterization exist in source
        src_txt = (REPO_ROOT / "scripts/build-qvanise-kernel.py").read_text(encoding="utf-8")
        self.assertIn('os.environ.get(\n        "SDKROOT_IOS"', src_txt)
        self.assertIn('os.environ.get("LLVM_OBJCOPY"', src_txt)

    def test_camera_adt_inspect_and_pack_ipados18_v2_helpers(self):
        cam_mod = _load_mod("userspace/camera/stage-nt01-camera-adt.py", "stage_nt01_camera_adt")

        chosen = _make_adt_node("chosen", [("chip-id", struct.pack("<I", 0x8142))])
        product = _make_adt_node("product", [("existing", b"ok\x00")])
        adt = _make_adt_node("device-tree", [], [chosen, product])

        nodes = cam_mod.inspect(adt)
        self.assertIn("/device-tree/chosen", nodes)
        self.assertIn("/device-tree/product", nodes)

        # Truncated ADT raises ValueError
        with self.assertRaises(ValueError):
            cam_mod.inspect(adt[:-4])

        # Load pack_ipados18_v2 with minimal stubbed kit.* imports
        kit_pkg = types.ModuleType("kit")
        kit_adt = types.ModuleType("kit.adt")
        kit_adt.inspect_adt_bytes = lambda b: {}
        kit_ba = types.ModuleType("kit.bootargs_codec")
        kit_ba.encode_boot_args = lambda s: s
        kit_store = types.ModuleType("kit.store")
        kit_store.materialize_blobs = lambda *a, **k: {}
        kit_store.verify_manifest = lambda *a, **k: {}
        saved = {k: sys.modules.get(k) for k in ("kit", "kit.adt", "kit.bootargs_codec", "kit.store")}
        sys.modules.update({"kit": kit_pkg, "kit.adt": kit_adt, "kit.bootargs_codec": kit_ba, "kit.store": kit_store})
        try:
            p18 = _load_mod("os/ipados-18.6.2-22G100/scripts/pack_ipados18_v2.py", "pack_ipados18_v2")
        finally:
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v

        hdr = p18.build_v2_header(b"KERN", b"DTB!", os_version=0x220001AC)
        self.assertEqual(len(hdr), 4096)
        self.assertEqual(hdr[:8], b"ANDROID!")
        ksize, _, _, _, _, _, _, pagesz, ver, osv = struct.unpack_from("<10I", hdr, 8)
        self.assertEqual((ksize, pagesz, ver, osv), (4, 4096, 2, 0x220001AC))

        buf = bytearray(adt)
        p18.patch_adt_u32_prop(buf, "/device-tree/chosen", "chip-id", 0x8142, 0x8132)
        patched_nodes = cam_mod.inspect(bytes(buf))
        self.assertEqual(struct.unpack("<I", patched_nodes["/device-tree/chosen"][3]["chip-id"])[0], 0x8132)

        upserted, prop_cnt = p18.upsert_adt_props(
            bytes(buf),
            "/device-tree/product",
            [("device-perf-memory-class", struct.pack("<I", 8)), ("existing", b"new\x00")],
        )
        self.assertEqual(prop_cnt, 3)  # name + existing + device-perf-memory-class
        up_nodes = cam_mod.inspect(upserted)
        self.assertEqual(up_nodes["/device-tree/product"][3]["existing"], b"new\x00")
        self.assertEqual(struct.unpack("<I", up_nodes["/device-tree/product"][3]["device-perf-memory-class"])[0], 8)


if __name__ == "__main__":
    unittest.main()
