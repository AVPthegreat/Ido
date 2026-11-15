"""Fix branch push: keeps the file mode, never reuses or updates an existing branch."""

from __future__ import annotations

import pytest

from ido.core.errors import IdoError
from ido.fixes.push import push_patch_branch
from ido.github.fake import FakeGitHubClient

SHA = "a" * 40


def _push(gh: FakeGitHubClient, path: str, branch: str = "ido/fix/F-AAAAA-aaaaaaa"):
    return push_patch_branch(
        gh,
        repo_full_name="o/r",
        head_sha=SHA,
        branch=branch,
        path=path,
        new_content="fixed\n",
        message="m",
        fallback_suffix="FX-BBBBB",
    )


def _tree_entry(gh: FakeGitHubClient) -> dict:
    return next(c for c in gh.calls if c["op"] == "create_tree")["entries"][0]


class TestFileMode:
    def test_executable_script_keeps_its_mode(self) -> None:
        # the push used to write 100644 always, dropping +x from scripts
        gh = FakeGitHubClient(file_modes={"bin/deploy.sh": "100755", "bin/other": "100644"})
        _push(gh, "bin/deploy.sh")
        assert _tree_entry(gh)["mode"] == "100755"

    def test_regular_nested_file_stays_100644(self) -> None:
        gh = FakeGitHubClient(file_modes={"src/pkg/mod.py": "100644"})
        _push(gh, "src/pkg/mod.py")
        assert _tree_entry(gh)["mode"] == "100644"

    @pytest.mark.parametrize("mode", ["120000", "160000"])
    def test_symlink_or_submodule_refused_before_any_write(self, mode: str) -> None:
        gh = FakeGitHubClient(file_modes={"link.py": mode})
        with pytest.raises(IdoError):
            _push(gh, "link.py")
        assert not [c for c in gh.calls if c["op"] in ("create_blob", "create_ref")]

    def test_missing_path_refused(self) -> None:
        gh = FakeGitHubClient(file_modes={"src/a.py": "100644"})
        with pytest.raises(IdoError):
            _push(gh, "lib/a.py")


class TestBranchName:
    def test_second_push_at_same_head_gets_a_suffixed_branch(self) -> None:
        gh = FakeGitHubClient(file_modes={"a.py": "100644"})
        _sha1, first = _push(gh, "a.py")
        _sha2, second = _push(gh, "a.py")
        assert first == "ido/fix/F-AAAAA-aaaaaaa"
        assert second == "ido/fix/F-AAAAA-aaaaaaa-FX-BBBBB"
        refs = [c["ref"] for c in gh.calls if c["op"] == "create_ref"]
        # the existing branch is never updated: one failed create, then a new ref
        assert refs == [
            "refs/heads/ido/fix/F-AAAAA-aaaaaaa",
            "refs/heads/ido/fix/F-AAAAA-aaaaaaa",
            "refs/heads/ido/fix/F-AAAAA-aaaaaaa-FX-BBBBB",
        ]
        assert not [c for c in gh.calls if c["op"] in ("update_ref", "delete_ref")]
