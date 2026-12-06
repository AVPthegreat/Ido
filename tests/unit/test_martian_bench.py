"""Martian bench harness: dataset, gateway, spend meter, estimate (no network)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import httpx
import pytest

from ido.bench.martian import dataset
from ido.bench.martian.estimate import (
    HIGH_MULTIPLIER,
    build_estimate,
    estimate_judge,
    stage_role,
)
from ido.bench.martian.gateway import (
    COMPLETION_RESERVE_TOKENS,
    FakeJudgeBackend,
    ForwardBackend,
    Gateway,
    SpendMeter,
    classify,
)
from tests.martian_support import FakeRunner, make_offline, pr_url

# --- dataset ----------------------------------------------------------------------


def test_load_prs_and_case_ids(tmp_path: Path) -> None:
    offline = make_offline(tmp_path, prs_per_source=2)
    prs = dataset.load_prs(offline)
    assert len(prs) == 10
    assert prs[0].source_repo == "sentry"
    assert prs[0].case_id == "sentry__example__sentry__1"
    assert prs[0].comments[0].category == "security"
    assert prs[0].owner_repo_number == ("example", "sentry", 1)


def test_bad_pr_url_rejected() -> None:
    pr = dataset.MartianPR(
        url="https://gitlab.com/a/b/-/merge_requests/1", title="", source_repo="x"
    )
    with pytest.raises(ValueError, match="not a GitHub PR url"):
        _ = pr.case_id


def test_load_prs_empty_tree_raises(tmp_path: Path) -> None:
    (tmp_path / "golden_comments").mkdir()
    for s in dataset.BENCH_SOURCES:
        (tmp_path / "golden_comments" / f"{s}.json").write_text("[]")
    with pytest.raises(FileNotFoundError):
        dataset.load_prs(tmp_path)


def test_select_prs_round_robin_and_only(tmp_path: Path) -> None:
    prs = dataset.load_prs(make_offline(tmp_path, prs_per_source=2))
    three = dataset.select_prs(prs, limit=3)
    assert [p.source_repo for p in three] == ["sentry", "grafana", "keycloak"]
    seven = dataset.select_prs(prs, limit=7)
    assert len(seven) == 7 and seven[5].source_repo == "sentry" and seven[5].url.endswith("/2")
    assert dataset.select_prs(prs) == prs
    only = dataset.select_prs(prs, only=[pr_url("grafana", 2), "discourse__example__discourse__1"])
    assert {p.case_id for p in only} == {
        "grafana__example__grafana__2",
        "discourse__example__discourse__1",
    }
    with pytest.raises(ValueError, match="unknown benchmark PRs"):
        dataset.select_prs(prs, only=["nope"])


def test_fetch_benchmark_pins_commit_and_is_idempotent(tmp_path: Path) -> None:
    runner = FakeRunner(rev_parse=dataset.BENCH_COMMIT)
    runner.offline_src = make_offline(tmp_path / "src")  # type: ignore[attr-defined]
    data = tmp_path / "data"
    offline = dataset.fetch_benchmark(data, run=runner)
    assert (offline / "golden_comments" / "sentry.json").is_file()
    assert not (dataset.benchmark_dir(data) / ".git").exists()  # history dropped
    argvs = [c[0] for c in runner.calls]
    assert ["git", "fetch", "-q", "--depth", "1", "origin", dataset.BENCH_COMMIT] in argvs
    assert any(a[:3] == ["git", "sparse-checkout", "set"] for a in argvs)
    n = len(runner.calls)
    dataset.fetch_benchmark(data, run=runner)  # pinned marker: no second fetch
    assert len(runner.calls) == n


def test_fetch_benchmark_wrong_commit_raises(tmp_path: Path) -> None:
    runner = FakeRunner(rev_parse="0" * 40)
    with pytest.raises(RuntimeError, match="expected"):
        dataset.fetch_benchmark(tmp_path, run=runner)


def _api(owner: str = "example", repo: str = "sentry", n: int = 1) -> dict[str, object]:
    base = f"repos/{owner}/{repo}/pulls/{n}"
    return {
        base: {"head": {"sha": "h" * 40}, "base": {"sha": "b" * 40}, "title": "T", "body": None},
        f"{base}/files?per_page=100&page=1": [
            {
                "filename": "app.py",
                "status": "modified",
                "additions": 1,
                "deletions": 0,
                "patch": "@@ -1 +1,2 @@\n x = 1\n+y = eval(z)",
            },
            {"filename": "new.py", "status": "added", "patch": "@@ -0,0 +1 @@\n+a = 1"},
            {"filename": "gone.py", "status": "removed", "patch": ""},
            {"filename": "big.bin", "status": "modified"},
            {"filename": "moved.py", "previous_filename": "old.py", "status": "renamed"},
        ],
    }


def _blobs() -> dict[tuple[str, str], str]:
    h, b = "h" * 40, "b" * 40
    return {
        (h, "app.py"): "x = 1\ny = eval(z)\n",
        (b, "app.py"): "x = 1\n",
        (h, "new.py"): "a = 1\n",
        (b, "gone.py"): "old\n",
        (h, "big.bin"): "x" * (dataset.MAX_FILE_BYTES + 1),
        (h, "moved.py"): "m\n",
        (b, "old.py"): "m\n",
    }


def test_fetch_case_writes_bench_case_and_deletes_clone(tmp_path: Path) -> None:
    pr = dataset.load_prs(make_offline(tmp_path))[0]
    runner = FakeRunner(api=_api(), blobs=_blobs())
    path = dataset.fetch_case(pr, tmp_path / "data", run=runner)
    case = json.loads(path.read_text())
    assert case["case_id"] == pr.case_id and case["language"] == "python"
    assert case["martian_url"] == pr.url and case["golden_comments"][0]["category"] == "security"
    assert case["head_files"] == {
        "app.py": "x = 1\ny = eval(z)\n",
        "new.py": "a = 1\n",
        "moved.py": "m\n",
    }
    assert case["base_files"] == {"app.py": "x = 1\n", "gone.py": "old\n", "old.py": "m\n"}
    assert case["files"][4]["previous_filename"] == "old.py"
    assert case["pr_description"] == "" and case["ground_truth"] == []
    fetch = [c[0] for c in runner.calls if c[0][:2] == ["git", "fetch"]]
    assert fetch == [
        ["git", "fetch", "-q", "--depth", "1", "--filter=blob:none", "origin", "h" * 40, "b" * 40]
    ]
    assert list((tmp_path / "data" / "tmp").iterdir()) == []  # clone removed
    # cached: a second call makes no request
    n = len(runner.calls)
    dataset.fetch_case(pr, tmp_path / "data", run=runner)
    assert len(runner.calls) == n
    # loads with the existing runner
    from ido.bench.runner import load_bench

    assert load_bench(dataset.cases_dir(tmp_path / "data"))[0].case_id == pr.case_id


def test_fetch_case_base_unreachable_falls_back_to_head(tmp_path: Path) -> None:
    pr = dataset.load_prs(make_offline(tmp_path))[0]
    runner = FakeRunner(api=_api(), blobs=_blobs(), fail_base_fetch=True)
    case = json.loads(dataset.fetch_case(pr, tmp_path / "d", run=runner).read_text())
    assert case["base_files"] == {} and "app.py" in case["head_files"]


def test_pull_files_paginates() -> None:
    page1 = [{"filename": f"f{i}.py"} for i in range(100)]
    runner = FakeRunner(
        api={
            "repos/o/r/pulls/1/files?per_page=100&page=1": page1,
            "repos/o/r/pulls/1/files?per_page=100&page=2": [{"filename": "last.py"}],
        }
    )
    assert len(dataset.pull_files("o", "r", 1, run=runner)) == 101


def test_clean_removes_everything(tmp_path: Path) -> None:
    data = tmp_path / "d"
    (data / "cases").mkdir(parents=True)
    (data / "cases" / "x.json").write_text("12345")
    assert dataset.dir_size(data) == 5
    assert dataset.clean(data) == 5
    assert not data.exists()
    assert dataset.clean(data) == 0


# --- gateway ----------------------------------------------------------------------

JUDGE_PROMPT = (
    "Golden Comment (the issue we're looking for):\n{g}\n\n"
    "Candidate Issue (from the tool's review):\n{c}\n\nInstructions:\n- ..."
)


def _body(user: str, model: str = "m") -> dict:
    return {
        "model": model,
        "messages": [{"role": "system", "content": "s"}, {"role": "user", "content": user}],
    }


def _meter(cap: float = 1.0) -> SpendMeter:
    return SpendMeter(cap_usd=cap, input_usd_per_mtok=5.0, output_usd_per_mtok=25.0)


def test_classify_martian_prompts() -> None:
    assert classify(JUDGE_PROMPT.format(g="a", c="b")) == "judge"
    assert classify("You are identifying duplicate code review comments.\n...") == "dedup"
    assert classify("...\nCode Review Comment:\nfoo\n\nInstructions:") == "extract"
    assert classify("hello") == "other"


def test_fake_judge_extract_dedup_and_match() -> None:
    fake = FakeJudgeBackend(_meter())
    review = "**HIGH** eval on user input in handler\n\nmore text here\n\n---\n\nok\n\n---\n\n"
    review += "Missing null check in parse_config when value is None"
    out = fake.answer(f"intro\nCode Review Comment:\n{review}\n\nInstructions:\n- x")
    assert len(out["issues"]) == 2  # the short "ok" chunk is dropped
    dedup = fake.answer(
        "You are identifying duplicate code review comments.\nCandidates:\n"
        "0. a\n1. b\n2. c with\n7. not an index\n\nReturn ONLY a JSON object where"
    )
    assert dedup == {"groups": [[0], [1], [2]]}
    hit = fake.answer(
        JUDGE_PROMPT.format(g="eval of user input is unsafe", c="unsafe eval of user input")
    )
    miss = fake.answer(JUDGE_PROMPT.format(g="eval of user input is unsafe", c="typo in docs"))
    assert hit["match"] is True and miss["match"] is False
    assert fake.answer("unrelated") == {}
    status, payload = fake.complete(_body(JUDGE_PROMPT.format(g="x", c="y")))
    assert (
        status == 200 and json.loads(payload["choices"][0]["message"]["content"])["match"] is False
    )
    assert fake.meter.by_step["judge"].calls == 1 and fake.meter.spent_usd == 0


def test_spend_meter_reserves_and_trips() -> None:
    m = _meter(cap=0.01)
    assert m.cost(1_000_000, 0) == 5.0 and m.cost(0, 1_000_000) == 25.0
    assert m.worst_case("x" * 400) == pytest.approx(m.cost(130, COMPLETION_RESERVE_TOKENS))
    assert m.admit(0.006)
    assert not m.admit(0.006)  # reserved + new would pass the cap
    assert m.tripped and m.refused == 1
    assert not m.admit(0.0001)  # tripped stays tripped
    m.settle(0.006, "judge", 100, 10, 0.002)
    s = m.summary()
    assert s["spent_usd"] == 0.002 and s["by_step"]["judge"]["calls"] == 1 and s["cap_reached"]
    m.release(5.0)
    assert m.reserved_usd == 0.0


def _forward(meter: SpendMeter, handler) -> ForwardBackend:  # type: ignore[no-untyped-def]
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return ForwardBackend(
        meter,
        base_url="https://up.example/v1/",
        api_key="sk-test",
        upstream_model="claude-x",
        client=client,
    )


def test_forward_backend_rewrites_model_and_meters() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "{}"}}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 100},
            },
        )

    meter = _meter(cap=1.0)
    status, _ = _forward(meter, handler).complete(
        _body(JUDGE_PROMPT.format(g="a", c="b"), "anthropic/x")
    )
    assert status == 200
    assert str(seen[0].url) == "https://up.example/v1/chat/completions"
    assert json.loads(seen[0].content)["model"] == "claude-x"
    assert seen[0].headers["authorization"] == "Bearer sk-test"
    assert meter.spent_usd == pytest.approx((1000 * 5 + 100 * 25) / 1e6)
    assert meter.reserved_usd == 0 and meter.by_step["judge"].prompt_tokens == 1000


def test_forward_backend_refuses_over_cap_without_calling_upstream() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json={})

    meter = _meter(cap=0.0001)
    status, payload = _forward(meter, handler).complete(_body("Code Review Comment:\nx"))
    assert status == 402 and payload["error"]["type"] == "spend_cap"
    assert calls == [] and meter.tripped


def test_forward_backend_missing_usage_charges_reservation_and_errors_release() -> None:
    meter = _meter(cap=1.0)
    ok = _forward(meter, lambda r: httpx.Response(200, json={"choices": []}))
    ok.complete(_body("hello"))
    assert meter.spent_usd == pytest.approx(meter.worst_case("s\nhello"))
    before = meter.spent_usd
    bad = _forward(meter, lambda r: httpx.Response(429, json={"error": {"message": "slow"}}))
    assert bad.complete(_body("hello"))[0] == 429
    assert meter.spent_usd == before and meter.reserved_usd == 0
    text = _forward(meter, lambda r: httpx.Response(500, text="oops"))
    assert text.complete(_body("hello"))[1]["error"]["message"].startswith("upstream returned")

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    assert _forward(meter, boom).complete(_body("hello"))[0] == 502
    assert meter.reserved_usd == 0


def test_gateway_http_auth_and_routes() -> None:
    meter = _meter()
    with Gateway(FakeJudgeBackend(meter)) as gw:
        url = gw.base_url + "/chat/completions"
        assert gw.base_url.startswith("http://127.0.0.1:")
        auth = {"Authorization": f"Bearer {gw.secret}"}
        assert httpx.post(url, json=_body("x")).status_code == 401
        assert httpx.post(gw.base_url + "/embeddings", json={}, headers=auth).status_code == 404
        bad = httpx.post(url, content=b"{not json", headers=auth)
        assert bad.status_code == 400
        r = httpx.post(
            url,
            json=_body(JUDGE_PROMPT.format(g="null pointer crash", c="null pointer crash")),
            headers=auth,
        )
        assert r.status_code == 200
        assert json.loads(r.json()["choices"][0]["message"]["content"])["match"] is True


# --- estimate ---------------------------------------------------------------------


def test_stage_role_mapping() -> None:
    assert stage_role("triage") == "triage"
    assert stage_role("specialist:security") == "security"
    assert stage_role("specialist:correctness") == "logic"
    assert stage_role("specialist:style") == "quality"
    assert stage_role("specialist:unknown") == "quality"
    assert stage_role("odd") == "reviewer"


def test_estimate_judge_counts_calls() -> None:
    usd, calls = estimate_judge([4, 2], input_usd_per_mtok=5, output_usd_per_mtok=25, candidates=5)
    assert calls == 30 and 0 < usd < 0.5
    usd_hi, calls_hi = estimate_judge(
        [4, 2], input_usd_per_mtok=5, output_usd_per_mtok=25, candidates=10
    )
    assert calls_hi == 60 and usd_hi > usd


def test_build_estimate_prices_routed_models_and_flags_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ido.core.config import get_settings

    monkeypatch.setenv("IDO_LLM_MODEL_TRIAGE", "anthropic/claude-haiku-5-5")
    monkeypatch.setenv("IDO_LLM_MODEL_SECURITY", "mystery/model")
    get_settings.cache_clear()
    stages = {
        "triage": {"calls": 2, "prompt_tokens": 10_000},
        "specialist:security": {"calls": 2, "prompt_tokens": 20_000},
    }
    est = build_estimate(stages, [3, 3], judge_input_usd_per_mtok=5, judge_output_usd_per_mtok=25)
    assert est.per_stage["triage"]["model"] == "anthropic/claude-haiku-5-5"
    assert est.unknown_price_models == ["mystery/model"]
    assert est.pipeline_high_usd == pytest.approx(est.pipeline_low_usd * HIGH_MULTIPLIER, rel=1e-3)
    assert est.total_high_usd > est.total_low_usd > 0
    assert est.per_case_high_usd == pytest.approx(est.pipeline_high_usd / 2)
    text = est.render(max_usd=0.0001)
    assert "OVER the cap" in text and "mystery/model" in text
    assert "within the cap" in est.render(max_usd=1000)
    assert est.to_dict()["total_high_usd"] == round(est.total_high_usd, 4)
    get_settings.cache_clear()


# --- cli --------------------------------------------------------------------------


def test_cli_price_parser() -> None:
    from ido.cli_martian import _price

    assert _price("5,25") == (5.0, 25.0)
    with pytest.raises(argparse.ArgumentTypeError):
        _price("5")
    with pytest.raises(argparse.ArgumentTypeError):
        _price("-1,2")


def test_cli_clean_dispatch(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from ido.cli_martian import dispatch

    data = tmp_path / "d"
    data.mkdir()
    (data / "f").write_text("x")
    ns = argparse.Namespace(command="martian", action="clean", data_dir=data)
    assert dispatch(ns) is True
    assert not data.exists() and "removed" in capsys.readouterr().out
    assert dispatch(argparse.Namespace(command="other")) is False


def test_fetch_case_never_reads_submodules_binaries_or_past_case_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # regression: a PR adding a submodule made `git show sha:<gitlink>` print a
    # whole commit (169 MB) into the case
    pr = dataset.load_prs(make_offline(tmp_path))[0]
    api = _api()
    files = api["repos/example/sentry/pulls/1/files?per_page=100&page=1"]
    assert isinstance(files, list)
    files += [
        {"filename": "sub-repo", "status": "added"},
        {"filename": "logo.png", "status": "added"},
    ]
    blobs = _blobs()
    blobs[("h" * 40, "logo.png")] = "binary"
    runner = FakeRunner(
        api=api,
        blobs=blobs,
        gitlinks={("h" * 40, "sub-repo")},
        undecodable={("h" * 40, "logo.png")},
    )
    case = json.loads(dataset.fetch_case(pr, tmp_path / "d", run=runner).read_text())
    assert "sub-repo" not in case["head_files"] and "logo.png" not in case["head_files"]
    assert "app.py" in case["head_files"]
    assert not any(c[0][:2] == ["git", "show"] for c in runner.calls)
    # blobs come down in one batched fetch per commit side, never the gitlink
    assert len(runner.blob_fetches) == 2
    assert all("c" * 40 not in oids for oids in runner.blob_fetches)
    # per-commit cap: only what fits is kept
    monkeypatch.setattr(dataset, "MAX_CASE_BYTES", 10)
    case = json.loads(dataset.fetch_case(pr, tmp_path / "d", run=runner, force=True).read_text())
    assert sum(len(v) for v in case["head_files"].values()) <= 10
