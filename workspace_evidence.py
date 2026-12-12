"""Capture and compare workspace snapshots for end-to-end tests.

Record relative paths, file types, and SHA-256 hashes of regular files
recursively without following symlinks. Snapshots show only differences
that persist between captures, so transient changes can go undetected."""

import os
import stat
from datetime import UTC, datetime
from hashlib import file_digest, sha256
from pathlib import Path
from typing import TypedDict


class FileEvidence(TypedDict):
    type: str
    sha256: str | None


FILE_TYPES = {
    stat.S_IFREG: "file",
    stat.S_IFDIR: "directory",
    stat.S_IFLNK: "symlink",
    stat.S_IFIFO: "fifo",
    stat.S_IFSOCK: "socket",
    stat.S_IFCHR: "character_device",
    stat.S_IFBLK: "block_device",
}
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _require_stable(original: os.stat_result, current: os.stat_result) -> None:
    if (
        not os.path.samestat(original, current)
        or original.st_mode != current.st_mode
        or original.st_size != current.st_size
        or original.st_mtime_ns != current.st_mtime_ns
        or original.st_ctime_ns != current.st_ctime_ns
    ):
        raise OSError("Workspace changed during snapshot")


def _capture_directory(directory: int, prefix: str, snapshot: dict[str, FileEvidence]) -> None:
    original_directory = os.fstat(directory)
    with os.scandir(directory) as entries:
        for entry in entries:
            name = entry.name
            relative = f"{prefix}{name}"
            original = entry.stat(follow_symlinks=False)
            kind = FILE_TYPES.get(stat.S_IFMT(original.st_mode), "other")
            digest = None
            if kind == "file":
                descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                with os.fdopen(descriptor, "rb", buffering=0) as file:
                    _require_stable(original, os.fstat(descriptor))
                    digest = file_digest(file, "sha256").hexdigest()
                    _require_stable(original, os.fstat(descriptor))
            elif kind == "symlink":
                digest = sha256(os.fsencode(os.readlink(name, dir_fd=directory))).hexdigest()
            elif kind == "directory":
                child = os.open(name, DIRECTORY_FLAGS, dir_fd=directory)
                try:
                    _require_stable(original, os.fstat(child))
                    _capture_directory(child, f"{relative}/", snapshot)
                finally:
                    os.close(child)
            _require_stable(original, os.stat(name, dir_fd=directory, follow_symlinks=False))
            snapshot[relative] = {"type": kind, "sha256": digest}
    _require_stable(original_directory, os.fstat(directory))


def capture_workspace(root: Path) -> dict[str, FileEvidence]:
    return capture_snapshot(root)[0]


def capture_snapshot(root: Path) -> tuple[dict[str, FileEvidence], dict[str, object]]:
    snapshot: dict[str, FileEvidence] = {}
    directory = os.open(root, DIRECTORY_FLAGS)
    try:
        original = os.fstat(directory)
        _capture_directory(directory, "", snapshot)
        _require_stable(original, root.lstat())
    except RecursionError as error:
        raise OSError("Workspace directory nesting exceeded snapshot limit") from error
    finally:
        os.close(directory)
    return dict(sorted(snapshot.items())), {
        "captured_at": datetime.now(UTC).isoformat(timespec="microseconds"),
        "scope": {
            "root": str(root),
            "device": original.st_dev,
            "inode": original.st_ino,
            "recursive": True,
            "follow_symlinks": False,
        },
    }


def diff_workspace(before: dict[str, FileEvidence], after: dict[str, FileEvidence]) -> dict[str, list[str]]:
    return {
        "added": sorted(after.keys() - before.keys()),
        "modified": sorted(path for path in before.keys() & after.keys() if before[path] != after[path]),
        "removed": sorted(before.keys() - after.keys()),
    }
