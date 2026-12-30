#!/usr/bin/env python3
"""Append verified qvanise sensor inputs to the desktop-common addon."""
import argparse
import hashlib
import json
from pathlib import Path
import runpy


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--addon-tool", required=True, type=Path, help="UniXNU addon-add-dir.py")
    parser.add_argument("--base", required=True, type=Path, help="baseline kernel.macho.gpuaddon")
    parser.add_argument("--stock", required=True, type=Path, help="extracted stock tree containing vendor/")
    parser.add_argument("--device-hashes", required=True, type=Path, help="on-device sha256sum of active vendor inputs")
    parser.add_argument("--device-info", required=True, type=Path, help="captured soc0 attributes in JSON")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if args.base.resolve() == args.out.resolve():
        parser.error("--out must be separate from --base")

    inputs = {}
    for raw_line in args.device_hashes.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            raise ValueError(f"Malformed device hash line: {raw_line!r}")
        digest = parts[0].strip().lower()
        name = parts[1].strip()
        if name.startswith("*"):
            name = name[1:]
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError(f"Invalid SHA-256 digest for {name}: {digest!r}")
        if not name.startswith("/vendor/etc/sensors/") or ".." in Path(name).parts or name in inputs:
            raise ValueError(f"Invalid or duplicate sensor input {name}")
        data = (args.stock / name.lstrip("/")).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Device hash mismatch for {name}")
        inputs[name] = data
    required = {"/vendor/etc/sensors/sns_reg_config", "/vendor/etc/sensors/config/json.lst"}
    if not required.issubset(inputs):
        raise ValueError("Missing stock registry control files")
    device = json.loads(args.device_info.read_text(encoding="utf-8"))
    if not isinstance(device, dict):
        raise ValueError("Device info JSON must be an object")
    for attr in ("hw_platform", "platform_subtype", "platform_subtype_id", "platform_version", "revision", "soc_id"):
        name = f"/sys/devices/soc0/{attr}"
        val = device.get(name)
        if not isinstance(val, str):
            raise ValueError(f"Missing or non-string soc0 attribute {name}")
        inputs[name] = val.encode("utf-8")
    archive = runpy.run_path(str(args.addon_tool))
    base = archive["read"](args.base)
    added = [("sensors" + name, 0o644, data) for name, data in sorted(inputs.items())]
    if {name for name, _, _ in base} & {name for name, _, _ in added}:
        raise ValueError("Base already contains sensor inputs")
    archive["write"](args.out, base + added)
    if archive["read"](args.out) != base + added:
        raise ValueError("Addon read-back mismatch")
    print(f"{len(added)} inputs, SHA-256 {hashlib.sha256(args.out.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    main()
