"""Install and run project-local MongoDB and Ollama without Docker or admin rights.

Only official HTTPS releases are downloaded. Runtime files, models and database
records stay in ignored data/local-runtime; existing servers are never stopped.
"""

from __future__ import annotations

import argparse
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import urllib.request
import zipfile


ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "data" / "local-runtime"
MONGO_VERSION = "8.0.38"
OLLAMA_VERSION = "0.40.21"
MAILPIT_VERSION = "1.34.1"
OLLAMA_ARCHIVE_SIZE = 1_742_541_101
MONGO_ARCHIVE_SIZE = 809_171_598
MONGO_URL = f"https://fastdl.mongodb.org/windows/mongodb-windows-x86_64-{MONGO_VERSION}.zip"
OLLAMA_URL = f"https://github.com/ollama/ollama/releases/download/v{OLLAMA_VERSION}/ollama-windows-amd64.zip"
MAILPIT_URL = f"https://github.com/axllent/mailpit/releases/download/v{MAILPIT_VERSION}/mailpit-windows-amd64.zip"
USER_AGENT = "ShopSyncAI-local-runtime"


class RemoteZip(io.RawIOBase):
    """Read individual files from the official ZIP using bounded HTTP ranges."""

    def __init__(self, url: str, size: int):
        self.url, self.size, self.position = url, size, 0
        self.cached_start, self.cached_data = -1, b""

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=0):
        self.position = (offset if whence == 0 else self.position + offset
                         if whence == 1 else self.size + offset)
        if self.position < 0:
            raise ValueError("Negative archive offset")
        return self.position

    def read(self, count=-1):
        count = self.size - self.position if count < 0 else min(count, self.size - self.position)
        if count <= 0:
            return b""
        offset = self.position - self.cached_start
        if not (offset >= 0 and offset + count <= len(self.cached_data)):
            end = min(self.size, self.position + max(count, 1_048_576)) - 1
            request = urllib.request.Request(self.url, headers={
                "Range": f"bytes={self.position}-{end}", "User-Agent": USER_AGENT,
            })
            with urllib.request.urlopen(request, timeout=90) as response:
                if response.status != 206:
                    raise RuntimeError("Release server must support HTTP ranges; no full GPU download was attempted.")
                expected = f"bytes {self.position}-{end}/"
                if not response.headers.get("Content-Range", "").startswith(expected):
                    raise RuntimeError("Release server returned an unexpected archive range")
                self.cached_start = self.position
                self.cached_data = response.read(end - self.position + 1)
            offset = 0
        result = self.cached_data[offset:offset + count]
        if len(result) != count:
            raise RuntimeError("Incomplete release archive download")
        self.position += len(result)
        return result


def extract_member(archive, member, destination):
    destination = destination.resolve()
    target = (destination / member.filename).resolve()
    if not target.is_relative_to(destination):
        raise RuntimeError("Unsafe archive path")
    target.parent.mkdir(parents=True, exist_ok=True)
    with archive.open(member) as source, target.open("wb") as output:
        shutil.copyfileobj(source, output)


def install_mailpit():
    RUNTIME.mkdir(parents=True, exist_ok=True)
    mailpit = RUNTIME / "mailpit" / "mailpit.exe"
    if not mailpit.is_file():
        print("Installing the local password-recovery email inbox...", flush=True)
        request = urllib.request.Request(MAILPIT_URL, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=90) as response:
            with zipfile.ZipFile(io.BytesIO(response.read(30_000_000))) as archive:
                for member in archive.infolist():
                    if not member.is_dir():
                        extract_member(archive, member, RUNTIME / "mailpit")
        if not mailpit.is_file():
            raise RuntimeError("Mailpit archive did not contain the expected executable")
    return mailpit


def install():
    RUNTIME.mkdir(parents=True, exist_ok=True)
    mongo = RUNTIME / "mongodb" / f"mongodb-win32-x86_64-windows-{MONGO_VERSION}" / "bin" / "mongod.exe"
    if not mongo.is_file():
        print("Installing MongoDB runtime (debug symbols excluded)...", flush=True)
        with zipfile.ZipFile(RemoteZip(MONGO_URL, MONGO_ARCHIVE_SIZE)) as archive:
            for member in archive.infolist():
                if not member.is_dir() and (member.filename.endswith("/mongod.exe") or member.filename.endswith(".dll")):
                    extract_member(archive, member, RUNTIME / "mongodb")
        if not mongo.is_file():
            raise RuntimeError("MongoDB archive did not contain the expected executable")
        print("MongoDB installed locally.", flush=True)
    ollama = RUNTIME / "ollama" / "ollama.exe"
    if not ollama.is_file():
        print("Downloading official Ollama CPU runtime (GPU archives excluded)...", flush=True)
        with zipfile.ZipFile(RemoteZip(OLLAMA_URL, OLLAMA_ARCHIVE_SIZE)) as archive:
            for member in archive.infolist():
                name = member.filename.lower()
                if member.is_dir() or any(part in name for part in ("cuda", "vulkan", "rocm", "mlx")):
                    continue
                extract_member(archive, member, RUNTIME / "ollama")
        print("Ollama CPU runtime installed locally.", flush=True)
    return mongo, ollama, install_mailpit()


def reachable(url):
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=2) as response:
            return response.status == 200
    except OSError:
        return False


def background(name, command, environment=None):
    stdout = (RUNTIME / f"{name}.stdout.log").open("ab")
    stderr = (RUNTIME / f"{name}.stderr.log").open("ab")
    try:
        process = subprocess.Popen(command, cwd=ROOT, env=environment, stdin=subprocess.DEVNULL,
                                   stdout=stdout, stderr=stderr,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
    finally:
        stdout.close()
        stderr.close()
    (RUNTIME / f"{name}.pid").write_text(str(process.pid), encoding="ascii")
    return process


def start_mailpit():
    executable = install_mailpit()
    if not reachable("http://127.0.0.1:8025/"):
        background("mailpit", [str(executable), "--listen", "127.0.0.1:8025", "--smtp", "127.0.0.1:1025",
                               "--database", str(RUNTIME / "mailpit.sqlite3")])
    print("Local password-recovery inbox: http://127.0.0.1:8025", flush=True)


def start(model):
    from pymongo import MongoClient
    from pymongo.errors import OperationFailure, PyMongoError

    mongo, ollama, mailpit = install()
    database_path = RUNTIME / "mongodb-data"
    database_path.mkdir(parents=True, exist_ok=True)
    uri = "mongodb://127.0.0.1:27017/?directConnection=true"
    client = MongoClient(uri, serverSelectionTimeoutMS=500)
    try:
        client.admin.command("ping")
        print("Using the existing MongoDB server; its configuration is unchanged.", flush=True)
    except PyMongoError:
        background("mongodb", [str(mongo), "--dbpath", str(database_path), "--bind_ip", "127.0.0.1",
                               "--port", "27017", "--replSet", "shopsync-rs"])
        for _ in range(60):
            try:
                client.admin.command("ping")
                break
            except PyMongoError:
                time.sleep(1)
        else:
            raise RuntimeError(f"MongoDB did not start; inspect {RUNTIME / 'mongodb.stderr.log'}")
        try:
            client.admin.command("replSetInitiate", {"_id": "shopsync-rs", "members": [
                {"_id": 0, "host": "127.0.0.1:27017"},
            ]})
        except OperationFailure as exc:
            if exc.code != 23:
                raise
        for _ in range(30):
            if client.admin.command("hello").get("isWritablePrimary"):
                break
            time.sleep(1)
        else:
            raise RuntimeError("MongoDB replica set did not become writable")
        print("MongoDB replica set ready at 127.0.0.1:27017.", flush=True)
    client.close()
    start_mailpit()
    environment = os.environ.copy()
    environment.update(OLLAMA_HOST="127.0.0.1:11434", OLLAMA_MODELS=str(RUNTIME / "models"),
                       OLLAMA_NUM_PARALLEL="1", OLLAMA_KEEP_ALIVE="30m")
    if not reachable("http://127.0.0.1:11434/api/tags"):
        background("ollama", [str(ollama), "serve"], environment)
        for _ in range(30):
            if reachable("http://127.0.0.1:11434/api/tags"):
                break
            time.sleep(1)
        else:
            raise RuntimeError(f"Ollama did not start; inspect {RUNTIME / 'ollama.stderr.log'}")
    from backend.app.core.config import get_settings
    selected_models = dict.fromkeys((model, get_settings().customer_ollama_model))
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open("http://127.0.0.1:11434/api/tags", timeout=5) as response:
        saved = {entry["name"] for entry in json.load(response).get("models", [])}
    for selected in selected_models:
        if selected in saved:
            continue
        print(f"Installing local model {selected}...", flush=True)
        if selected in {"qwen2.5:0.5b", "qwen2.5:1.5b"}:
            from backend.scripts.pull_local_model import main as pull_verified
            pull_verified(selected.split(":", 1)[1])
        else:
            result = subprocess.run([str(ollama), "pull", selected], env=environment,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
            if result.returncode:
                raise RuntimeError("Local model download failed")
    print("Database and real local AI service are ready.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "start", "email"))
    parser.add_argument("--model", default="qwen2.5:0.5b")
    options = parser.parse_args()
    if options.action == "install":
        install()
    elif options.action == "email":
        start_mailpit()
    else:
        start(options.model)


if __name__ == "__main__":
    main()
