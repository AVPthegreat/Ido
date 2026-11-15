"""Repo config (.ido.yml): parsing, validation, path/severity/budget rules."""

from __future__ import annotations

from ido.github.fake import FakeGitHubClient
from ido.llm.schema import FindingSeverity
from ido.repo_config import load_repo_config_github, load_repo_config_local, parse_repo_config


class TestParse:
    def test_defaults_when_missing(self) -> None:
        cfg = parse_repo_config(None)
        assert cfg.enabled and cfg.severity_threshold == "low"
        assert cfg.max_inline_comments is None
        assert cfg.issues == []

    def test_full_config(self) -> None:
        cfg = parse_repo_config(
            "enabled: true\n"
            "include:\n  - src/**\n"
            "exclude:\n  - src/generated/**\n"
            "severity_threshold: medium\n"
            "max_inline_comments: 3\n"
        )
        assert cfg.path_allowed("src/app.py")
        assert not cfg.path_allowed("docs/readme.md")
        assert not cfg.path_allowed("src/generated/x.py")
        assert cfg.max_inline_comments == 3

    def test_invalid_yaml_falls_back(self) -> None:
        cfg = parse_repo_config("enabled: [unclosed")
        assert cfg.enabled  # defaults survive
        assert cfg.issues

    def test_invalid_values_recorded_not_fatal(self) -> None:
        cfg = parse_repo_config("severity_threshold: extreme\nmax_inline_comments: 99\n")
        assert cfg.severity_threshold == "low"  # default kept
        assert len(cfg.issues) == 2

    def test_kill_switch(self) -> None:
        assert parse_repo_config("enabled: false").enabled is False

    def test_severity_floor(self) -> None:
        cfg = parse_repo_config("severity_threshold: high\n")
        assert cfg.severity_allowed(FindingSeverity.critical)
        assert cfg.severity_allowed(FindingSeverity.high)
        assert not cfg.severity_allowed(FindingSeverity.medium)
        assert not cfg.severity_allowed(FindingSeverity.low)


class TestLoaders:
    def test_local_file(self, tmp_path) -> None:
        (tmp_path / ".ido.yml").write_text("severity_threshold: high\n")
        cfg = load_repo_config_local(str(tmp_path))
        assert cfg.severity_threshold == "high"

    def test_local_missing_is_defaults(self, tmp_path) -> None:
        assert load_repo_config_local(str(tmp_path)).enabled

    def test_github_fetch(self) -> None:
        fake = FakeGitHubClient(file_contents={".ido.yml": "enabled: false\n"})
        assert load_repo_config_github(fake, "o/r").enabled is False

    def test_github_404_is_defaults(self) -> None:
        fake = FakeGitHubClient()  # nothing scripted
        assert load_repo_config_github(fake, "o/r").enabled


class TestSkipCategories:
    def test_parsed_and_applied(self) -> None:
        cfg = parse_repo_config("skip_categories: [style, tests]\n")
        assert cfg.skip_categories == ["tests", "style"]  # canonical order
        assert not cfg.category_allowed("style")
        assert cfg.category_allowed("security")
        assert cfg.issues == []
        assert cfg.to_dict()["skip_categories"] == ["tests", "style"]

    def test_unknown_names_reported_known_ones_kept(self) -> None:
        cfg = parse_repo_config("skip_categories: [style, nitpicks]\n")
        assert cfg.skip_categories == ["style"]
        assert len(cfg.issues) == 1 and "nitpicks" in cfg.issues[0]

    def test_wrong_shape_is_an_issue_not_a_crash(self) -> None:
        cfg = parse_repo_config("skip_categories: style\n")
        assert cfg.skip_categories == [] and cfg.issues

    def test_default_allows_everything(self) -> None:
        cfg = parse_repo_config(None)
        assert all(cfg.category_allowed(c) for c in ("security", "style", "tests"))
