"""Resolve the same shared store in packaged Codex and native processes."""
import os
import stat
from pathlib import Path


def verify_path(root, path):
    """Reject redirected store files and nested directories below the chosen base."""
    # Windows realpath can temporarily return the extended-length spelling during
    # concurrent first creation. Check the directory entries themselves instead.
    cursor = root
    for part in path.relative_to(root).parts:
        if part == "..":
            raise ValueError("unexpected storage redirection")
        cursor /= part
        try:
            info = cursor.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("unexpected storage redirection")
        if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
            raise ValueError("unexpected storage hard link")


def native_root():
    return Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share")) / "AgentHubMemory"


def default_root():
    native = native_root()
    if os.name == "nt":
        installed = native.parent / "Packages/OpenAI.Codex_2p2nqsd0c76g0/LocalCache/Local/AgentHubMemory"
        if (installed / "chatgpt-tunnel.id").is_file() and (installed / "shared.sqlite3").is_file():
            return installed
    return native

