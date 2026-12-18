"""Build a deterministic source ZIP from a reviewed manifest. Refuse secret files."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import zipfile
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument(
    "--include-untracked",
    action="store_true",
    help="Local build before the initial commit",
)
args = parser.parse_args()
root = Path(__file__).resolve().parents[1]
os.chdir(root)
version = json.loads(Path("frontend/package.json").read_text())["version"]
assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(-[a-z0-9.-]+)?", version)
if (
    os.getenv("GITHUB_REF_TYPE") == "tag"
    and os.environ["GITHUB_REF_NAME"] != "v" + version
):
    raise SystemExit("Tag must match the package version")
cmd = ["git", "ls-files", "-z", "--cached"]
if args.include_untracked:
    cmd += ["--others", "--exclude-standard"]
entries = sorted(set(subprocess.check_output(cmd).decode().strip("\x00").split("\x00")))
allowed = {
    ".env.example",
    ".gitignore",
    "LICENSE",
    "README.md",
    "SECURITY.md",
    "TESTING.md",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "bootstrap.py",
    "docker-compose.yml",
}
dirs = {
    ".github",
    "backend",
    "deploy",
    "examples",
    "frontend",
    "postgres",
    "scripts",
    "site",
    "docs",
}
files = []
for name in entries:
    path = Path(name)
    if name not in allowed and path.parts[0] not in dirs:
        continue
    if (
        path.is_symlink()
        or not path.resolve().is_relative_to(root)
        or path.name in {"rates.json", "admin-token"}
        or (path.name.startswith(".env") and name != ".env.example")
        or path.suffix.lower()
        in {".key", ".pem", ".db", ".p12", ".log", ".sqlite", ".pyc"}
        or set(path.parts) & {"node_modules", "certs", ".state", "__pycache__", "dist"}
    ):
        raise SystemExit("Refusing unexpected file " + name)
    data = path.read_bytes()
    if re.search(
        rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|sk-(?:proj-|guard-|ant-)?[a-zA-Z0-9_-]{32,}|(?:API_KEY|PASSWORD|DATA_KEY)=[A-Za-z0-9_-]{24,}",
        data,
    ):
        raise SystemExit("Possible credential in " + name)
    files.append((name, data))
if not {
    "README.md",
    "docker-compose.yml",
    "frontend/package-lock.json",
    "backend/app/main.py",
    "bootstrap.py",
} <= {n for n, _ in files}:
    raise SystemExit("Incomplete source manifest")
dest = Path("release") / f"relayguard-{version}.zip"
dest.parent.mkdir(exist_ok=True)
with zipfile.ZipFile(dest, "w") as bundle:
    for name, data in files:
        item = zipfile.ZipInfo("relayguard/" + name)
        item.create_system = 3
        item.external_attr = 0o100644 << 16
        bundle.writestr(item, data, compress_type=zipfile.ZIP_DEFLATED)
with zipfile.ZipFile(dest) as bundle:
    assert bundle.testzip() is None and len(bundle.namelist()) == len(files)
checksum = hashlib.sha256(dest.read_bytes()).hexdigest()
dest.with_suffix(".zip.sha256").write_bytes(f"{checksum}  {dest.name}\n".encode())
print(dest, len(files), checksum)
