"""Prepare explicit public sources, or verify an sdist and a wheel without installing either."""

from __future__ import annotations

import argparse
import base64
import configparser
import csv
import hashlib
import io
import re
import stat
import tarfile
import tomllib
import zipfile
from email.parser import BytesParser
from pathlib import Path

MODULES = {"agent-plugin-check": "src/apcheck", "agenthub-memory": "agenthub_memory"}
REPOSITORY_FILES = (".gitignore", ".github/workflows/check.yml")
PUBLIC_FILES = {"README.md", "LICENSE", "scripts/release_check.py", "docs/index.html"}
HOLDOUT = "tests/fixtures/retrieval_holdout.json"
PROJECT_FILES = {
    "agent-plugin-check": {"CONTRIBUTING.md"},
    "agenthub-memory": {
        "run.py",
        HOLDOUT,
        "tests/fixtures/grounding_holdout.json",
        "tests/fixtures/evidence_suite.json",
        "docs/evaluation.html",
    },
}
EXTENSIONS = (".py", ".md", ".html", ".js", ".mjs", ".css", ".toml", ".typed")
LIMIT = 2 * 1024 * 1024
LICENSE_ID = "LicenseRef-MITNC-1.1"
LICENSE_SHA256 = "13308d8eb5cf561ca23a5ac6e72f58ed0a43ff150ea4859eeae566db8ac8db15"
DISTRIBUTION_LIMIT = 16 * 1024 * 1024
SENSITIVE = re.compile(
    r"(?i)(?:[a-z]:[/\\]+users[/\\]+|/(?:home|users)/)[\w.-]+"
    r"|-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"
    r"|\b(?:gh[pousr]_|github_pat_|sk-|xai-)[A-Za-z0-9._-]{20,}"
    r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|https?://[^\s/:]+:[^\s/@]+@"
)


def require(ok: object, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def regular(file: Path, folder: bool = False) -> None:
    info = file.lstat()
    expected = stat.S_ISDIR if folder else stat.S_ISREG
    require(
        expected(info.st_mode)
        and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
        "expected regular file or directory, without links",
    )


def inspect(data: bytes, name: str) -> None:
    require(len(data) <= LIMIT, "oversized release member")
    text = data.decode("utf-8-sig")
    require("\0" not in text and not SENSITIVE.search(text), f"review sensitive or binary file: {name}")


def source(root: Path, name: str) -> bytes:
    require(re.fullmatch(r"[a-zA-Z0-9_.-]+(?:/[a-zA-Z0-9_.-]+)*", name), "literal relative path required")
    parts = name.split("/")
    require(not any(p in (".", "..") or p.endswith(".") for p in parts), "invalid path component")
    current = root
    for part in parts[:-1]:
        current /= part
        regular(current, folder=True)
    file = current / parts[-1]
    regular(file)
    with file.open("rb") as stream:
        data = stream.read(LIMIT + 1)
    inspect(data, name)
    return data


def public_path(project: str, entry: str) -> bool:
    """Constrain even explicit includes. Never allow private datasets by extension."""
    if entry in PUBLIC_FILES or entry in PROJECT_FILES[project]:
        return True
    parts = entry.split("/")
    if any(p.startswith(".") or p in ("archive", "reports") for p in parts):
        return False
    if entry.startswith("docs/"):
        return len(parts) == 2 and entry.endswith(".md")
    if entry.startswith("tests/"):
        return len(parts) == 2 and entry.endswith(".py")
    allowed: tuple[str, ...] = (MODULES[project] + "/",)
    if project == "agent-plugin-check":
        allowed += ("examples/", "integrations/")
    return entry.startswith(allowed) and entry.endswith(EXTENSIONS)


def inventory(root: Path) -> tuple[str, str, dict[str, bytes]]:
    regular(root, folder=True)
    files = {f: source(root, f) for f in ("pyproject.toml", "MANIFEST.in")}
    project = tomllib.loads(files["pyproject.toml"].decode())["project"]
    name, version = project["name"], project["version"]
    require(name in MODULES and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version), "unknown project/version")
    require(
        project.get("license") == LICENSE_ID and project.get("license-files") == ["LICENSE"],
        "expected MITNC-1.1 project license and explicit LICENSE",
    )
    module = MODULES[name]
    for line in files["MANIFEST.in"].decode().splitlines():
        line = line.strip()
        if line == "prune tests":
            require(
                not any(n.startswith("tests/") for n in files),
                "put prune tests before every explicit test include",
            )
            continue
        if not line or line.startswith("#"):
            continue
        command, *entries = line.split()
        require(command == "include" and entries, "use explicit includes only")
        for entry in entries:
            require(entry not in files and public_path(name, entry), "invalid include")
            try:
                files[entry] = source(root, entry)
            except FileNotFoundError as exc:
                raise ValueError(f"listed file not found: {entry}") from exc
    required = PUBLIC_FILES | PROJECT_FILES[name]
    require(required <= files.keys(), f"missing required includes: {sorted(required - files.keys())}")
    normalized_license = files["LICENSE"].replace(b"\r\n", b"\n")
    require(
        hashlib.sha256(normalized_license).hexdigest() == LICENSE_SHA256,
        "license differs from the reviewed MITNC-1.1 text and copyright notice",
    )
    # A missing module must fail here, even if a filtered build happens to work.
    found = {f.relative_to(root).as_posix() for f in (root / module).rglob("*.py")}
    require(
        found == {n for n in files if n.startswith(module + "/") and n.endswith(".py")},
        "module list differs from MANIFEST.in",
    )
    return name, version, files


def stage(root: Path, out: Path) -> None:
    name, version, files = inventory(root)
    for path in REPOSITORY_FILES:
        files[path] = source(root, path)
    out.mkdir(parents=True, exist_ok=True)
    regular(out, folder=True)
    require(not any(out.iterdir()), "choose a new empty staging directory")
    for path, data in files.items():
        dest = out / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as stream:
            stream.write(data)
    print(f"Staged {name} {version}, {len(files)} explicit files. Review before sharing.")


def distribution(path: Path) -> bytes:
    """Keep the inspected archive and the checksum input identical."""
    regular(path)
    with path.open("rb") as stream:
        payload = stream.read(DISTRIBUTION_LIMIT + 1)
    require(len(payload) <= DISTRIBUTION_LIMIT, "oversized distribution")
    return payload


def sdist(payload: bytes, prefix: str, expected: dict[str, bytes], sidecars: set[str]) -> bytes:
    seen: set[str] = set()
    metadata = b""
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r|gz") as archive:
        for index, item in enumerate(archive):
            require(index < 512 and item.name.split("/")[0] == prefix, "unexpected sdist root")
            name = item.name.removeprefix(prefix + "/")
            if item.isdir():
                require(
                    item.name == prefix
                    or any(n.startswith(name + "/") for n in expected.keys() | sidecars),
                    "unexpected sdist directory",
                )
                continue
            require(item.isfile() and item.size <= LIMIT and name not in seen, "invalid sdist member")
            require(name in expected or name in sidecars, "unexpected sdist file")
            seen.add(name)
            stream = archive.extractfile(item)
            if stream is None:
                raise ValueError("unreadable sdist member")
            data = stream.read(LIMIT + 1)
            inspect(data, name)
            if name in expected:
                require(data == expected[name], f"sdist differs from source: {name}")
            if name == "PKG-INFO":
                metadata = data
    require(seen >= expected.keys() and metadata, "incomplete sdist")
    return metadata


class EntryPoints(configparser.ConfigParser):
    def optionxform(self, optionstr: str) -> str:
        return optionstr


def wheel(
    payload: bytes, prefix: str, expected: dict[str, bytes], scripts: dict[str, dict[str, str]]
) -> bytes:
    info = prefix + ".dist-info/"
    generated = {"METADATA", "WHEEL", "RECORD", "top_level.txt"}
    if scripts:
        generated.add("entry_points.txt")
    allowed = expected.keys() | {info + n for n in generated}
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        require(
            len(archive.namelist()) == len(allowed) and set(archive.namelist()) == allowed,
            "unexpected, duplicate or missing wheel file",
        )
        contents = {}
        for item in archive.infolist():
            require(
                item.file_size <= LIMIT and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG),
                "invalid wheel member",
            )
            data = archive.read(item)
            inspect(data, item.filename)
            if item.filename in expected:
                require(data == expected[item.filename], f"wheel differs from source: {item.filename}")
            contents[item.filename] = data
    if scripts:
        entry = EntryPoints(interpolation=None)
        entry.read_string(contents[info + "entry_points.txt"].decode())
        require(
            not entry.defaults()
            and set(entry.sections()) == set(scripts)
            and all(dict(entry[group]) == targets for group, targets in scripts.items()),
            "unexpected wheel entry points",
        )
    rows = list(csv.reader(io.StringIO(contents[info + "RECORD"].decode())))
    require(len(rows) == len(allowed) and {r[0] for r in rows if r} == allowed, "incomplete wheel RECORD")
    for member, checksum, size in rows:
        if member == info + "RECORD":
            require(not checksum and not size, "unexpected RECORD self-hash")
        else:
            data = contents[member]
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
            require(checksum == "sha256=" + digest and str(len(data)) == size, "wrong wheel RECORD")
    return contents[info + "METADATA"]


def verify(root: Path, dist: Path, tag: str | None = None) -> None:
    name, version, files = inventory(root)
    require(tag is None or tag == f"v{version}", "release tag must match v<project version>")
    slug = name.replace("-", "_")
    prefix = f"{slug}-{version}"
    package = MODULES[name]
    cli = name == "agent-plugin-check"
    runtime = {k.removeprefix("src/"): v for k, v in files.items() if k.startswith(package + "/")}
    version_path = "apcheck/version.py" if cli else "agenthub_memory/__init__.py"
    require(
        re.search(
            rf"""(?m)^(?:VERSION|__version__)\s*=\s*['"]{re.escape(version)}['"]\s*$""",
            runtime[version_path].decode(),
        ),
        "runtime version mismatch",
    )
    regular(dist, folder=True)
    tar, whl = dist / (prefix + ".tar.gz"), dist / (prefix + "-py3-none-any.whl")
    require(set(dist.iterdir()) - {dist / ".gitignore"} == {tar, whl}, "expected one sdist and one wheel")
    source_bytes, wheel_bytes = distribution(tar), distribution(whl)
    egg = ("src/" if cli else "") + slug + ".egg-info/"
    metadata = {"PKG-INFO", "SOURCES.txt", "dependency_links.txt", "requires.txt", "top_level.txt"}
    project = tomllib.loads(files["pyproject.toml"].decode())["project"]
    scripts = {
        group: project[key]
        for group, key in (("console_scripts", "scripts"), ("gui_scripts", "gui-scripts"))
        if project.get(key)
    }
    if scripts:
        metadata.add("entry_points.txt")
    sidecars = {"PKG-INFO", "setup.cfg"} | {egg + n for n in metadata}
    runtime[f"{prefix}.dist-info/licenses/LICENSE"] = files["LICENSE"]
    for raw in (sdist(source_bytes, prefix, files, sidecars), wheel(wheel_bytes, prefix, runtime, scripts)):
        meta = BytesParser().parsebytes(raw)
        require(meta.get_all("Name") == [name] and meta.get_all("Version") == [version], "wrong metadata")
        require(
            meta.get_all("License-Expression") == [LICENSE_ID]
            and meta.get_all("License-File") == ["LICENSE"],
            "wrong license metadata",
        )
    for path, data in ((tar, source_bytes), (whl, wheel_bytes)):
        print(f"{hashlib.sha256(data).hexdigest()}  {path.name}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    for command in ("stage", "verify"):
        sub = subs.add_parser(command)
        sub.add_argument("--root", type=Path, default=Path("."))
        sub.add_argument("--out" if command == "stage" else "--dist", type=Path, required=True)
        if command == "verify":
            sub.add_argument("--tag", help="Require a release tag exactly matching v<project version>.")
    args = parser.parse_args()
    try:
        if args.action == "stage":
            stage(args.root, args.out)
        else:
            verify(args.root, args.dist, args.tag)
    except (
        ValueError,
        KeyError,
        OSError,
        TypeError,
        csv.Error,
        configparser.Error,
        tarfile.TarError,
        zipfile.BadZipFile,
    ) as exc:
        # Never echo credential-like matches or untrusted metadata.
        parser.exit(1, f"Release check failed: {exc if type(exc) is ValueError else type(exc).__name__}\n")


if __name__ == "__main__":
    main()
