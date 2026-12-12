import os
from hashlib import sha256

import pytest

from workspace_evidence import capture_workspace, diff_workspace


def test_snapshot_records_relative_paths_and_hashes_without_following_links(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "nested").mkdir()
    (workspace / "nested" / "report.txt").write_bytes(b"report\n")
    external = tmp_path / "outside"
    external.mkdir()
    secret = external / "secret.txt"
    secret.write_bytes(b"outside\n")
    (workspace / "directory-link").symlink_to(external, target_is_directory=True)
    (workspace / "file-link").symlink_to(secret)
    os.mkfifo(workspace / "pipe")

    snapshot = capture_workspace(workspace)

    assert list(snapshot) == ["directory-link", "file-link", "nested", "nested/report.txt", "pipe"]
    assert snapshot["nested"] == {"type": "directory", "sha256": None}
    assert snapshot["nested/report.txt"] == {"type": "file", "sha256": sha256(b"report\n").hexdigest()}
    assert snapshot["directory-link"] == {"type": "symlink", "sha256": sha256(os.fsencode(external)).hexdigest()}
    assert snapshot["file-link"] == {"type": "symlink", "sha256": sha256(os.fsencode(secret)).hexdigest()}
    assert snapshot["pipe"] == {"type": "fifo", "sha256": None}
    secret.write_bytes(b"changed\n")
    assert capture_workspace(workspace) == snapshot


def test_diff_reports_added_modified_and_removed_paths(tmp_path):
    original = tmp_path / "report.txt"
    original.write_bytes(b"version one\n")
    removed = tmp_path / "old.txt"
    removed.touch()
    before = capture_workspace(tmp_path)

    original.write_bytes(b"version two\n")
    removed.unlink()
    (tmp_path / "new.txt").touch()

    assert diff_workspace(before, capture_workspace(tmp_path)) == {
        "added": ["new.txt"],
        "modified": ["report.txt"],
        "removed": ["old.txt"],
    }


def test_snapshot_rejects_missing_or_symlink_workspace(tmp_path):
    workspace = tmp_path / "missing"
    with pytest.raises(OSError):
        capture_workspace(workspace)

    workspace.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(OSError):
        capture_workspace(workspace)
