"""Build-time only downloader. Does not import or execute Cactus.

Artifacts are pinned to immutable revisions and verified against SHA-256.
The runtime image does not contain this script. No downloads on app startup.
"""
import hashlib
import io
import json
from pathlib import Path
import platform
import sys
from urllib.request import urlopen
import zipfile

ENGINE_REVISION = "7a7cdaecce37d83bea9060a1b8be81daba02c00c"
ENGINE_VERSION = "4.2.2"
MANIFEST_SHA256 = "bf121e6c66e933b0a310d39e36606509aff1e1aa4ff63aa7544683ee32b5e1a7"
MODEL_REVISION = "88cb00eeb8928ddbcd410b491584f938ba030b07"
MODEL_SHA256 = "b6e02f048568ac5d01a2042556c658061e699acbc0aa2a1439f52f3d461dffeb"


def fetch(url, sha256, expected_size=None):
    with urlopen(url, timeout=120) as response:
        data = response.read(256 * 1024 * 1024 + 1)
    if len(data) > 256 * 1024 * 1024:
        raise RuntimeError("Artifact too large")
    if hashlib.sha256(data).hexdigest() != sha256:
        raise RuntimeError("Artifact SHA-256 mismatch")
    if expected_size is not None and len(data) != expected_size:
        raise RuntimeError("Artifact size mismatch")
    return data


def main():
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "assets")
    target.mkdir(parents=True, exist_ok=True)
    machine = platform.machine().lower()
    arch = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}.get(machine)
    if sys.platform != "linux" or arch is None:
        raise RuntimeError("Build inside the Linux amd64/aarch64 Docker image")
    root = f"https://huggingface.co/Cactus-Compute/cactus/resolve/{ENGINE_REVISION}/releases/{ENGINE_VERSION}/"
    manifest = json.loads(fetch(root + "manifest.json", MANIFEST_SHA256))
    if manifest["api"] != "cactus" or manifest["version"] != ENGINE_VERSION:
        raise RuntimeError("Incompatible engine manifest")
    name = f"python/cactus_runtime-{ENGINE_VERSION}-py3-none-manylinux2014_{arch}.whl"
    entry = manifest["files"][name]
    wheel = fetch(root + name, entry["sha256"], entry["size"])
    with zipfile.ZipFile(io.BytesIO(wheel)) as archive:
        library = archive.read("cactus/libcactus.so")
    model = fetch(
        f"https://huggingface.co/Cactus-Compute/whistle/resolve/{MODEL_REVISION}/whistle.cact",
        MODEL_SHA256,
    )
    for filename, data in (("libcactus.so", library), ("whistle.cact", model)):
        temp = target / (filename + ".part")
        temp.write_bytes(data)
        temp.replace(target / filename)
    (target / "provenance.json").write_text(json.dumps({
        "cactus_python": "4.3.0", "engine": ENGINE_VERSION,
        "engine_revision": ENGINE_REVISION, "model_revision": MODEL_REVISION,
        "model_sha256": MODEL_SHA256,
        "library_sha256": hashlib.sha256(library).hexdigest(),
        "wheel_sha256": entry["sha256"],
    }, indent=2) + "\n")
    print("Verified local engine and model prepared.")


if __name__ == "__main__":
    main()
