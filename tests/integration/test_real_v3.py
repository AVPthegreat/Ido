"""real_v3 (large mixed real-world PRs): dataset integrity, repeat-run statistics,
and the human-labelling kit."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

from ido.bench.metrics import mean_ci, repeat_summary, t975
from ido.bench.runner import load_bench, run_bench
from ido.review.diffmodel import parse_files

ROOT = Path(__file__).parents[2]
DATASET = ROOT / "eval" / "datasets" / "real_v3"
V2 = ROOT / "eval" / "datasets" / "real_v2"
LANGS = {"python", "javascript", "typescript", "go", "java", "php", "ruby"}
SECRET = re.compile(r"AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|sk-ant|gh[pousr]_\w{36}")


def _script(name: str):  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _raw() -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted((DATASET / "cases").glob("*.json"))]


# --- dataset -------------------------------------------------------------------


def test_real_v3_size_mix_languages_and_splits() -> None:
    raw = _raw()
    buggy = [c for c in raw if c["ground_truth"]]
    clean = [c for c in raw if not c["ground_truth"]]
    assert len(buggy) >= 120 and len(clean) >= 40
    assert {c["language"] for c in buggy} == LANGS
    assert {c["language"] for c in clean} == LANGS
    for c in raw:
        changed = sum(f["additions"] + f["deletions"] for f in c["files"])
        assert 50 <= changed <= 400, c["case_id"]
        assert changed == c["changed_lines"]
        assert len(c["files"]) >= 3, c["case_id"]
    manifest = json.loads((DATASET / "manifest.json").read_text())
    ids = [c["case_id"] for c in raw]
    assert manifest["cases"] == len(raw) == len(set(ids))
    assert sorted(manifest["splits"]["tuning"] + manifest["splits"]["heldout"]) == sorted(ids)
    assert len(load_bench(DATASET)) == len(raw) - len(manifest["excluded_by_human"])


def test_buggy_cases_keep_their_real_v2_split_so_held_out_stays_unread() -> None:
    for c in _raw():
        if not c["ground_truth"]:
            continue
        v2 = json.loads((V2 / "cases" / f"{c['source']['from_real_v2']}.json").read_text())
        assert c["split"] == v2["split"], c["case_id"]
        assert c["group"] == v2["group"]
        assert c["ground_truth"][0]["why"] == v2["ground_truth"][0]["why"]


def test_labels_sit_on_the_diff_and_carry_the_v2_bug_lines() -> None:
    for c in _raw():
        diffs = {fd.new_path: fd for fd in parse_files(c["files"])}
        for gt in c["ground_truth"]:
            assert gt["label_source"] in ("ai", "human")
            for loc in gt["locations"]:
                assert diffs[loc["file_path"]].is_new_side_range(
                    loc["line_start"], loc["line_end"]
                ), (c["case_id"], loc)
            if gt["label_source"] != "ai":
                continue
            # the labelled head lines hold the code real_v2 labelled (minus blank edge
            # lines and removed hint comments; a label moved off a blank line may
            # name the next code line, so allow 3 lines around the old label)
            v2 = json.loads((V2 / "cases" / f"{c['source']['from_real_v2']}.json").read_text())
            for loc, old in zip(gt["locations"], v2["ground_truth"][0]["locations"], strict=True):
                new_lines = c["head_files"][loc["file_path"]].splitlines()
                old_lines = v2["head_files"][old["file_path"]].splitlines()
                got = [x.strip() for x in new_lines[loc["line_start"] - 1 : loc["line_end"]]]
                assert any(got), (c["case_id"], loc, "label on blank lines only")
                lo = max(0, old["line_start"] - 4)
                window = {x.strip() for x in old_lines[lo : old["line_end"] + 3]}
                assert all(x in window or "the issue" in x for x in got), (c["case_id"], loc)
                if not gt.get("label_adjusted"):
                    assert got == [
                        x.strip() for x in old_lines[old["line_start"] - 1 : old["line_end"]]
                    ], (c["case_id"], loc)


def test_file_order_and_title_do_not_point_at_the_bug() -> None:
    buggy = [c for c in _raw() if c["ground_truth"]]
    first = sum(
        [f["filename"] for f in c["files"]].index(c["ground_truth"][0]["file_path"]) == 0
        for c in buggy
    )
    expected = sum(1 / len(c["files"]) for c in buggy)  # a uniform position
    sd = sum((1 / len(c["files"])) * (1 - 1 / len(c["files"])) for c in buggy) ** 0.5
    assert first <= expected + 3 * sd, (first, expected)
    for c in _raw():
        assert c["pr_title"] == f"Update {len(c['files'])} files"
        assert list(c["head_files"]) == [f["filename"] for f in c["files"]]


def test_no_advisory_ids_or_fix_notes_reach_the_reviewer() -> None:
    ids = re.compile(r"GHSA-|CVE-\d{4}", re.IGNORECASE)
    note = re.compile(r"vulnerab|security (fix|issue|bug|patch)|\badvisory\b", re.IGNORECASE)
    comment = re.compile(r"^[+-]\s*(#|//|/\*|\*)")
    for c in _raw():
        seen = json.dumps([c["pr_title"], c["files"], c["base_files"], c["head_files"]])
        assert not ids.search(seen), c["case_id"]
        for f in c["files"]:
            for ln in f["patch"].splitlines():
                if comment.match(ln):
                    assert not note.search(ln), (c["case_id"], ln)


def test_scrub_keeps_head_labels_aligned() -> None:
    b = _script("build_real_v3")
    head = "a = 1\n# See GHSA-abcd-efgh-ijkl for details\nb = check(x)  # CVE-2024-12345\n\nc = 3\n"
    text, mapping = b.scrub(head)
    assert text == "a = 1\nb = check(x)  # the issue\n\nc = 3\n"
    assert mapping == {1: 1, 2: None, 3: 2, 4: 3, 5: 4}
    lines = text.splitlines()
    assert b.remap_label(2, 3, mapping, lines)[:2] == (2, 2)  # removed line, then code
    lo, hi, note = b.remap_label(4, 4, mapping, lines)  # a blank line moves to code
    assert (lo, hi) == (2, 2) and note  # the line before wins a tie


def test_no_case_claims_a_human_label_it_does_not_have() -> None:
    labels = DATASET / "human_labels.json"
    agreed = set()
    if labels.is_file():
        agreed = {
            cid
            for cid, e in json.loads(labels.read_text())["cases"].items()
            if e["status"] == "agreed"
        }
    for c in _raw():
        if c["ground_truth"]:
            assert (c["label_source"] == "human") == (c["case_id"] in agreed), c["case_id"]


def test_provenance_licences_titles_and_no_secrets() -> None:
    sources = (DATASET / "SOURCES.md").read_text()
    for path in sorted((DATASET / "cases").glob("*.json")):
        text = path.read_text()
        assert not SECRET.search(text), path.name
        c = json.loads(text)
        s = c["source"]
        assert s["license"] and s["compare_url"].startswith("https://github.com/")
        assert s["license_files"], path.name
        for rel in s["license_files"]:
            assert (DATASET / rel).is_file(), rel
        assert c["case_id"] in sources
        assert c["pr_description"] == ""
        if c["ground_truth"]:
            assert s["kind"] == "embedded-reversed-fix"
            assert s["fix_commit_url"].startswith("https://github.com/")
            assert (s.get("advisory") or "").startswith("GHSA-") or (
                s.get("bugfix_pr") or ""
            ).startswith("https://github.com/")
        else:
            assert s["kind"] == "clean-range"


def test_excerpt_markers_are_identical_on_both_sides() -> None:
    b = _script("build_real_v3")
    base = "".join(f"line {i}\n" for i in range(1, 1201))
    head = base.replace("line 100\n", "line 100 changed\n").replace("line 900\n", "")
    a_ex, b_ex, bmap = b.excerpt(base, head, "python")
    assert "# ... " in b_ex and a_ex.count("omitted") == b_ex.count("omitted") == 3
    patch = b.unified_patch(a_ex, b_ex)
    assert (
        sum(1 for ln in patch.splitlines() if ln[:1] in "+-" and ln[:3] not in ("+++", "---")) == 3
    )
    # head line 100 is the changed line; its excerpt line holds it
    assert b_ex.splitlines()[bmap[100] - 1] == "line 100 changed"


# --- repeat runs ---------------------------------------------------------------


def test_mean_ci_uses_student_t() -> None:
    out = mean_ci([0.79, 0.75])
    assert out["mean"] == pytest.approx(0.77)
    sd = 0.0282843
    assert out["sd"] == pytest.approx(sd, abs=1e-5)
    half = 12.706 * sd / 2**0.5
    assert out["ci95"] == pytest.approx([0.77 - half, 0.77 + half], abs=1e-4)
    assert mean_ci([0.8])["ci95"] is None and mean_ci([None])["mean"] is None
    assert t975(40) == 1.96
    summary = repeat_summary([{"f1": 0.5, "recall": 0.4}, {"f1": 0.7, "recall": None}])
    assert summary["f1"]["n"] == 2 and summary["recall"]["n"] == 1


def test_runner_repeats_report_mean_and_ci(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ido.core.config import get_settings

    monkeypatch.setenv("IDO_STATIC_ENABLED", "false")
    get_settings.cache_clear()
    subset = tmp_path / "subset" / "cases"
    subset.mkdir(parents=True)
    for p in sorted((DATASET / "cases").glob("*.json"))[:3]:
        subset.joinpath(p.name).write_text(p.read_text())
    out = run_bench(
        dataset_dir=subset.parent,
        configs=["signals", "single"],
        llm_mode="fake",
        results_dir=tmp_path / "out",
        repeats=3,
    )
    assert out["repeats"] == 3
    single = out["configs"]["single"]
    assert single["repeats"] == 3 and len(single["repeat_runs"]) == 3
    stats = single["repeat_stats"]
    assert stats["runs"] == 3 and stats["overall"]["f1"]["n"] in (0, 3)
    assert set(stats["splits"]) == set(single["splits"])
    # deterministic configs run once
    assert out["configs"]["signals"]["repeats"] == 1
    assert "repeat_stats" not in out["configs"]["signals"]
    md = Path(out["paths"]["markdown"]).read_text()
    assert "Repeat runs: mean and 95% CI across runs" in md
    with pytest.raises(ValueError):
        run_bench(dataset_dir=subset.parent, configs=["single"], llm_mode="fake", repeats=0)


# --- human-labelling kit -------------------------------------------------------


def test_label_kit_subset_import_and_conflicts(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    kit = _script("real_v3_label_kit")
    cases = kit.load_cases()
    subset = kit.pick_subset(cases, 60)
    assert len(subset) == 60 and len({cases[c]["language"] for c in subset}) == 7
    assert subset == json.loads((DATASET / "label_kit" / "subset.json").read_text())["cases"]
    page = kit.cmd_make(60, tmp_path / "kit.html").read_text()
    assert all(cid in page for cid in subset) and "Download answers" in page

    # a sandbox copy of the dataset so the test never edits the committed cases
    sandbox = tmp_path / "real_v3"
    (sandbox / "cases").mkdir(parents=True)
    (sandbox / "label_kit").mkdir()
    for cid in subset[:3]:
        (sandbox / "cases" / f"{cid}.json").write_text(
            (DATASET / "cases" / f"{cid}.json").read_text()
        )
    (sandbox / "label_kit" / "subset.json").write_text(json.dumps({"cases": subset[:3]}))
    monkeypatch.setattr(kit, "KIT", sandbox / "label_kit")
    local = kit.load_cases(sandbox)
    a, b, c = subset[:3]

    def lines_of(cid: str) -> dict:
        out: dict = {}
        for loc in local[cid]["ground_truth"][0]["locations"]:
            out.setdefault(loc["file_path"], []).extend(
                range(loc["line_start"], loc["line_end"] + 1)
            )
        return out

    one = {
        "kit": "real_v3",
        "labelled_by": "Person A",
        "exported_at": "2026-11-20T10:00:00Z",
        "answers": [
            {"case_id": a, "verdict": "confirmed", "lines": lines_of(a)},
            {"case_id": b, "verdict": "unusable", "lines": {}},
            {"case_id": c, "verdict": "confirmed", "lines": lines_of(c)},
        ],
    }
    two = {
        "kit": "real_v3",
        "labelled_by": "Person B",
        "exported_at": "2026-11-21T10:00:00Z",
        "answers": [{"case_id": c, "verdict": "unusable", "lines": {}}],
    }
    f1, f2 = tmp_path / "a.json", tmp_path / "b.json"
    f1.write_text(json.dumps(one))
    f2.write_text(json.dumps(two))
    record = kit.merge_answers(local, [f1, f2], {})
    assert record["cases"][a]["status"] == "agreed"
    assert record["cases"][c]["status"] == "conflict"
    changed = kit.apply_labels(sandbox / "cases", record)
    assert sorted(changed) == sorted([a, b])
    got_a = json.loads((sandbox / "cases" / f"{a}.json").read_text())
    assert got_a["label_source"] == "human" and got_a["human_label"]["labelled_by"] == "Person A"
    assert got_a["ground_truth"][0]["locations"] == local[a]["ground_truth"][0]["locations"]
    got_b = json.loads((sandbox / "cases" / f"{b}.json").read_text())
    assert got_b["exclude"] is True
    got_c = json.loads((sandbox / "cases" / f"{c}.json").read_text())
    assert got_c["label_source"] == "ai"  # two people disagree: left as the AI had it
    assert [x.case_id for x in load_bench(sandbox)] == sorted([a, c])

    # a line outside the diff is refused
    path = next(iter(lines_of(a)))
    bad = dict(one, answers=[{"case_id": a, "verdict": "edited", "lines": {path: [99999]}}])
    f1.write_text(json.dumps(bad))
    with pytest.raises(ValueError):
        kit.merge_answers(local, [f1], {})

    # A imported alone, then B disagrees: the case goes back to the AI label
    f1.write_text(json.dumps(dict(one, answers=one["answers"][:1])))
    record = kit.merge_answers(local, [f1], {})
    kit.apply_labels(sandbox / "cases", record)
    assert json.loads((sandbox / "cases" / f"{a}.json").read_text())["label_source"] == "human"
    f2.write_text(json.dumps(dict(two, answers=[{"case_id": a, "verdict": "unusable"}])))
    record = kit.merge_answers(local, [f2], record)
    assert record["cases"][a]["status"] == "conflict"
    assert a in kit.apply_labels(sandbox / "cases", record)
    back = json.loads((sandbox / "cases" / f"{a}.json").read_text())
    assert back["label_source"] == "ai" and "human_label" not in back and "exclude" not in back
    assert back["ground_truth"][0]["label_source"] == "ai"
    assert back["ground_truth"][0]["locations"] == local[a]["ground_truth"][0]["locations"]
    assert not list((sandbox / "cases").glob(".*.tmp"))  # atomic writes leave no temp files

    # answers of the wrong shape are refused, not half-imported
    for lines in ([1, 2], {path: "12"}, {path: [True]}, {path: [-3]}):
        f1.write_text(
            json.dumps(dict(one, answers=[{"case_id": a, "verdict": "edited", "lines": lines}]))
        )
        with pytest.raises(SystemExit):
            kit.merge_answers(local, [f1], {})


# --- trivial baselines -------------------------------------------------------


def test_trivial_baselines_pick_files_and_post_one_comment_per_hunk() -> None:
    from ido.bench.baselines import chosen_file, posted_for

    patch = "@@ -1,2 +1,2 @@\n a\n-b\n+c\n@@ -10,1 +10,2 @@\n x\n+y\n"
    files = [
        {"filename": "big.py", "additions": 9, "deletions": 9, "patch": patch},
        {"filename": "small.py", "additions": 1, "deletions": 1, "patch": patch},
    ]
    assert chosen_file(files, "first-file") == "big.py"
    assert chosen_file(files, "smallest-file") == "small.py"
    posted = posted_for(files, "smallest-file")
    assert [(p["file_path"], p["line_start"]) for p in posted] == [
        ("small.py", 2),
        ("small.py", 11),
    ]
    with pytest.raises(ValueError):
        chosen_file(files, "largest-file")


def test_real_v3_trivial_baselines_stay_a_low_floor(tmp_path) -> None:
    out = run_bench(
        dataset_dir=DATASET,
        configs=["first-file", "smallest-file"],
        llm_mode="fake",
        results_dir=tmp_path,
    )
    first, small = out["configs"]["first-file"], out["configs"]["smallest-file"]
    assert first["file_level"]["share"] <= first["file_level"]["uniform_expectation"] + 0.1
    # known limitation: the bug file is often the smallest change; the floor is documented
    assert small["file_level"]["share"] < 0.5
    assert small["overall"]["f1"] < 0.3 and first["overall"]["f1"] < 0.1
    assert small["overall"]["fpr_clean_prs"] == 1.0
    assert not (tmp_path / "latest.json").exists()  # baselines never reach the dashboard
