"""Resume and verify official Ollama model blobs over bounded HTTP ranges.

Useful on connections where the Ollama CLI's large parallel streams reset.
Only public model artifacts are downloaded. Existing verified blobs remain.
"""
from concurrent.futures import ThreadPoolExecutor
import argparse
import hashlib
import json
from pathlib import Path
import time
import urllib.request

from .local_runtime import RUNTIME

REGISTRY = "https://registry.ollama.ai/v2/library/qwen2.5"
MODEL = "0.5b"
CHUNK = 4 * 1024 * 1024


def open_url(url, headers=None):
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=45)


def download_blob(layer):
    digest, size = layer["digest"].split(":", 1)[1], layer["size"]
    blobs = RUNTIME / "models" / "blobs"
    blobs.mkdir(parents=True, exist_ok=True)
    target = blobs / ("sha256-" + digest)
    if target.is_file() and target.stat().st_size == size:
        with target.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() == digest:
                return
    parts = blobs / (digest + ".parts")
    parts.mkdir(exist_ok=True)
    def download_part(start):
        end = min(size, start + CHUNK) - 1
        part = parts / str(start)
        length = end - start + 1
        if part.is_file() and part.stat().st_size == length:
            return part
        for attempt in range(4):
            try:
                with open_url(REGISTRY + "/blobs/sha256:" + digest,
                              {"Range": f"bytes={start}-{end}"}) as response:
                    if response.status == 206:
                        if not response.headers.get("Content-Range", "").startswith(f"bytes {start}-{end}/"):
                            raise RuntimeError("Unexpected model byte range")
                    elif not (start == 0 and size <= CHUNK and response.status == 200):
                        raise RuntimeError("Registry did not honor bounded download")
                    content = response.read(length + 1)
                if len(content) != length:
                    raise RuntimeError("Incomplete model chunk")
                part.write_bytes(content)
                return part
            except Exception:
                if attempt == 3:
                    raise
                time.sleep(attempt + 1)
    print(f"Downloading verified model blob ({size // 1024 // 1024} MiB)...", flush=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        files = list(pool.map(download_part, range(0, size, CHUNK)))
    temporary = target.with_suffix(".download")
    sha = hashlib.sha256()
    with temporary.open("wb") as output:
        for part in files:
            content = part.read_bytes()
            sha.update(content)
            output.write(content)
    if sha.hexdigest() != digest:
        raise RuntimeError("Model SHA-256 mismatch; no model was installed")
    temporary.replace(target)
    for part in files:
        part.unlink()
    parts.rmdir()


def main(tag=MODEL, activate=False):
    with open_url(REGISTRY + "/manifests/" + tag) as response:
        manifest = json.load(response)
    for layer in [manifest["config"], *manifest["layers"]]:
        download_blob(layer)
    target = RUNTIME / "models/manifests/registry.ollama.ai/library/qwen2.5" / tag
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(manifest), encoding="utf-8")
    if activate:
        from dotenv import set_key
        set_key(RUNTIME.parents[1] / ".env", "OLLAMA_MODEL", "qwen2.5:" + tag)
    print(f"Verified local model qwen2.5:{tag} installed." + (" Activated for this project." if activate else ""), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", choices=("0.5b", "1.5b"), default=MODEL)
    parser.add_argument("--activate", action="store_true")
    options = parser.parse_args()
    main(options.tag, options.activate)
