#!/usr/bin/env python3
"""Run on a macOS GitHub Actions runner to produce a packed macOS Data seed (.dbr).

Contains no device-unique chip ID or serial number. Only uses the public macOS 27.3
(26C62) IPSW OS volume template.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid

DEVICE = Path(os.environ.get("DEVICE_DIR", "device")).resolve()
CORE = DEVICE / "sources/UniXNU"
sys.path.insert(0, str(CORE / "scripts"))
from unixnu import cli, ipsw
from unixnu.config import Context


def sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main():
    opts = cli.parser().parse_args(["ipsw", "fetch", "-D", str(DEVICE), "--os", "macos-27"])
    ctx = Context(opts)
    source = ipsw.Ipsw(ctx)
    expected = ctx.board["root"]["os_image_sha256"]

    original = source.extract("OS")
    print("Extracted IPSW member:", original, flush=True)
    plain_name = original.name.removesuffix(".aea")
    plain = source.cache / plain_name
    tool = shutil.which("ipsw")
    if not tool:
        raise SystemExit("ipsw binary not found on PATH")

    if original.suffix == ".aea":
        if not plain.is_file() or sha(plain) != expected:
            work = Path(tempfile.mkdtemp(dir=str(source.cache), prefix=".dec-"))
            subprocess.run([tool, "fw", "aea", str(original), "--output", str(work)], check=True)
            cand = work / plain_name
            if not cand.is_file() or sha(cand) != expected:
                raise SystemExit("Decrypted OS image does not match profile SHA-256")
            cand.replace(plain)
        if original.is_file():
            original.unlink()
    else:
        plain = original

    if sha(plain) != expected:
        raise SystemExit("OS plaintext SHA-256 mismatch")
    print("Verified plain OS image:", plain, flush=True)

    outdir = DEVICE / "out" / "ci-seed"
    outdir.mkdir(parents=True, exist_ok=True)
    out = outdir / "data-linux-candidate.dbr"
    out.unlink(missing_ok=True)

    volume_uuid = str(uuid.uuid4()).upper()
    seed_script = CORE / "scripts/make-macos-data-seed.py"
    cmd = [
        "sudo", "-E", sys.executable, str(seed_script), str(plain), str(out),
        "--gib", "8", "--skip-setup",
        "--user", "unixnu:unixnu", "--auto-login",
        "--volume-uuid", volume_uuid,
    ]
    print("Running:", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True)

    spec = importlib.util.spec_from_file_location("packed_ramdisk", CORE / "drivers/DarwinBoot/Test/packed_ramdisk.py")
    pram = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pram)
    _, extents = pram.regions(out.read_bytes())
    ids = set()
    for _, data in extents:
        for at in range(0, len(data), 4096):
            block = data[at:at + 4096]
            if block[32:36] == b"APSB":
                ids.add(str(uuid.UUID(bytes=bytes(block[240:256]))).upper())
    if len(ids) != 1:
        raise SystemExit(f"Expected one APFS volume UUID inside .dbr, got {ids}")
    real_uuid = ids.pop()

    record = out.with_suffix(out.suffix + ".json")
    record.write_text(json.dumps({"volume_uuid": real_uuid}, indent=2) + "\n")
    print("SEED_UUID=" + real_uuid, flush=True)
    print("SEED_SIZE=" + str(out.stat().st_size), flush=True)
    print("SEED_SHA256=" + sha(out), flush=True)


if __name__ == "__main__":
    main()
