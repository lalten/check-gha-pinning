import os
import subprocess
import sys
from contextlib import nullcontext as does_not_raise
from pathlib import Path
from unittest.mock import MagicMock, call, patch

import pytest
import ruamel.yaml

from check_gha_pinning import (
    ActionTagsBySha,
    ActionTagsByTag,
    _build_github_url,
    _check,
    _get_action_refs,
    _NotPinnedToCommitError,
    _RepoHasNoRefsError,
    _RepoNotFoundError,
    _UnpinnedContainerError,
    check_pinning,
)
from check_gha_pinning import (
    main as check_gha_pinning_main,
)


def _build_ls_remote_output(by_sha: ActionTagsBySha) -> str:
    return "\n".join([f"{sha}\trefs/tags/{tag}" for sha, tags in by_sha.items() for tag in tags])


def _build_by_tags_from_by_sha(by_sha: ActionTagsBySha) -> ActionTagsByTag:
    return {tag: sha for sha, tags in by_sha.items() for tag in tags}


@pytest.fixture(autouse=True)
def _default_github_host(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("GITHUB_SERVER_URL", raising=False)


@pytest.mark.parametrize(
    "action, expected",
    [
        ("actions/checkout", "https://github.com/actions/checkout"),
        ("actions/checkout@v4", "https://github.com/actions/checkout"),
        ("actions/checkout@aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d", "https://github.com/actions/checkout"),
        ("actions/something/else@v4", "https://github.com/actions/something"),
        ("owner/repo.js@v1", "https://github.com/owner/repo.js"),
        ("owner/repo.js/sub/path@v1", "https://github.com/owner/repo.js"),
        ("owner/my_repo@v1", "https://github.com/owner/my_repo"),
        ("owner/.github@v1", "https://github.com/owner/.github"),
        ("user_corp/repo@v1", "https://github.com/user_corp/repo"),
    ],
)
def test_build_github_url(action: str, expected: str):
    assert _build_github_url(action) == expected


def test_build_github_url_server_url():
    assert _build_github_url("owner/my_repo.js/sub@v1", "https://ghe.example.com") == (
        "https://ghe.example.com/owner/my_repo.js"
    )


@pytest.mark.parametrize("action", ["invalid", "owner/repo!suffix@v1", "./local/action@v1", "../local/action@v1"])
def test_build_github_url_invalid(action: str):
    with pytest.raises(AttributeError):
        _build_github_url(action)


def _ls_remote_call(repo_url: str, stderr: int | None = None):
    return call(["git", "ls-remote", "--tags", "--heads", "--exit-code", repo_url], text=True, stderr=stderr)


@patch("subprocess.check_output")
def test_get_action_refs_prefers_server_url(mock_check_output: MagicMock, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://ghe.example.com")
    mock_check_output.return_value = "aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d\trefs/tags/v1"
    assert _get_action_refs("org/private@v1") == (
        {"v1": "aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d"},
        {"aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d": ["v1"]},
        {},
    )
    assert mock_check_output.call_args_list == [
        _ls_remote_call("https://ghe.example.com/org/private", subprocess.DEVNULL)
    ]


@patch("subprocess.check_output")
def test_get_action_refs_falls_back_to_github(mock_check_output: MagicMock, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://ghe.example.com")
    mock_check_output.side_effect = [
        subprocess.CalledProcessError(128, cmd="git"),
        "aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d\trefs/tags/v4",
    ]
    assert _get_action_refs("actions/checkout@v4") == (
        {"v4": "aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d"},
        {"aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d": ["v4"]},
        {},
    )
    assert mock_check_output.call_args_list == [
        _ls_remote_call("https://ghe.example.com/actions/checkout", subprocess.DEVNULL),
        _ls_remote_call("https://github.com/actions/checkout"),
    ]


@patch("subprocess.check_output")
def test_get_action_refs_no_fallback_if_repo_exists(mock_check_output: MagicMock, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://ghe.example.com")
    mock_check_output.side_effect = subprocess.CalledProcessError(2, cmd="git")
    with pytest.raises(_RepoHasNoRefsError):
        _get_action_refs("actions/checkout@v4")
    assert mock_check_output.call_count == 1


@patch("subprocess.check_output")
def test_get_action_refs_not_found_anywhere(mock_check_output: MagicMock, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://ghe.example.com")
    mock_check_output.side_effect = subprocess.CalledProcessError(128, cmd="git")
    with pytest.raises(_RepoNotFoundError) as cm:
        _get_action_refs("org/private@v1")
    assert str(cm.value) == "repo https://ghe.example.com/org/private or https://github.com/org/private not found"


@patch("subprocess.check_output")
def test_get_action_refs_success(mock_check_output: MagicMock):
    action = "example/repo"
    repo_url = _build_github_url(action)

    expected_by_sha = {
        "aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d": ["v3", "v3.1", "v3.1.5"],
        "7c211433f02071597741e6ff5a8ea34789abbf43": ["v2"],
    }
    expected_by_tag = _build_by_tags_from_by_sha(expected_by_sha)
    mock_check_output.return_value = _build_ls_remote_output(expected_by_sha)

    by_tag, by_sha, branches = _get_action_refs(action)
    assert not branches
    for tag, sha in expected_by_tag.items():
        assert tag in by_tag.keys()
        assert sha == by_tag.pop(tag)
    assert not by_tag

    for sha, tags in expected_by_sha.items():
        assert sha in by_sha.keys()
        assert set(tags) == set(by_sha.pop(sha))
    assert not by_sha

    mock_check_output.assert_called_once_with(
        ["git", "ls-remote", "--tags", "--heads", "--exit-code", repo_url], text=True, stderr=None
    )


@pytest.mark.parametrize("reverse", [False, True])
@patch("subprocess.check_output")
def test_get_action_refs_annotated_tag_uses_peeled_sha(mock_check_output: MagicMock, reverse: bool):
    action = "example/repo"
    lines = [
        "1111111111111111111111111111111111111111\trefs/tags/v1.2.3",
        "2222222222222222222222222222222222222222\trefs/tags/v1.2.3^{}",
    ]
    mock_check_output.return_value = "\n".join(reversed(lines) if reverse else lines)

    by_tag, by_sha, _ = _get_action_refs(action)

    assert by_tag == {"v1.2.3": "2222222222222222222222222222222222222222"}
    assert by_sha == {"2222222222222222222222222222222222222222": ["v1.2.3"]}


@patch("subprocess.check_output")
def test_get_action_refs_repo_has_no_refs(mock_check_output: MagicMock):
    action = "example/repo"
    repo_url = _build_github_url(action)
    mock_check_output.return_value = ""
    with pytest.raises(_RepoHasNoRefsError) as cm:
        _get_action_refs(action)
    assert str(cm.value) == f"repo {repo_url} has no tags or branches"
    mock_check_output.assert_called_once_with(
        ["git", "ls-remote", "--tags", "--heads", "--exit-code", repo_url], text=True, stderr=None
    )


@patch("subprocess.check_output")
def test_get_action_refs_repo_not_found(mock_check_output: MagicMock):
    action = "example/repo"
    repo_url = _build_github_url(action)
    mock_check_output.side_effect = subprocess.CalledProcessError(
        128, cmd=["git", "ls-remote", "-t", "--exit-code", repo_url]
    )
    with pytest.raises(_RepoNotFoundError) as cm:
        _get_action_refs(action)
    assert str(cm.value) == f"repo {repo_url} not found"
    mock_check_output.assert_called_once_with(
        ["git", "ls-remote", "--tags", "--heads", "--exit-code", repo_url], text=True, stderr=None
    )


@patch("subprocess.check_output")
def test_get_action_refs_other_error(mock_check_output: MagicMock):
    action = "example/repo"
    repo_url = _build_github_url(action)
    mock_check_output.side_effect = subprocess.CalledProcessError(
        1, cmd=["git", "ls-remote", "-t", "--exit-code", repo_url]
    )
    with pytest.raises(subprocess.CalledProcessError):
        _get_action_refs(action)
    mock_check_output.assert_called_once_with(
        ["git", "ls-remote", "--tags", "--heads", "--exit-code", repo_url], text=True, stderr=None
    )


@pytest.mark.parametrize(
    "line, expectation",
    [
        ("./path", does_not_raise()),
        ("docker://image@sha256:5891b5b522d5df086d0ff0b110fbd9d21bb4fc7163af34d08286a2e846f6be03", does_not_raise()),
        ("docker://image:latest", pytest.raises(_UnpinnedContainerError)),
        ("docker://image@sha256:not_a_hash", pytest.raises(_UnpinnedContainerError)),
        ("docker://image@sha256:" + "a" * 64 + ".bak", pytest.raises(_UnpinnedContainerError)),
        ("actions/checkout@f572d396fae9206628714fb2ce00f72e94f2258f", does_not_raise()),
        ("actions/checkout@" + "a" * 40 + ".bak", pytest.raises(_NotPinnedToCommitError)),
        ("actions/checkout@v4.1.1", pytest.raises(_NotPinnedToCommitError)),
        ("actions/checkout@main", pytest.raises(_NotPinnedToCommitError)),
    ],
)
def test__check(line, expectation):
    with expectation:
        _check(line)


def test_check_pinning_empty_file():
    file = MagicMock()
    with patch("ruamel.yaml.YAML.load", return_value=None):
        assert check_pinning(file) == []


def test_check_pinning_yaml_parsing_failure():
    file = MagicMock()
    with patch("ruamel.yaml.YAML.load", side_effect=ruamel.yaml.YAMLError("Parsing error")):
        assert check_pinning(file) == ["Error parsing yaml: Parsing error"]


def test_check_pinning_yaml_parsing_success_no_jobs():
    file = MagicMock()
    file_contents = {"some_key": "some_value"}
    with patch("ruamel.yaml.YAML.load", return_value=file_contents):
        assert check_pinning(file) == []


@pytest.mark.parametrize(
    "action, check_exception, expected",
    [
        ("valid_action", None, None),
        ("unpinned_action # noqa: gha-pinning", None, None),
        ("unpinned_container", _UnpinnedContainerError(), "unpinned_container is not pinned to sha256"),
        ("unpinned_action", _NotPinnedToCommitError(), "unpinned_action is not pinned to commit"),
    ],
)
@patch("check_gha_pinning._check")
@patch("os.environ", {"GHA_PINNING_SKIP_GIT_CHECK": "1"})
def test_check_pinning_success_no_github_check(
    mock__check: MagicMock,
    action: str,
    check_exception: Exception,
    expected: str,
):
    file = MagicMock()
    file_path = ".github/workflows/test.yaml"
    file.__str__.return_value = file_path
    yaml = ruamel.yaml.YAML()
    yaml_str = f"""\
jobs:
  some_job:
    steps:
      - uses: {action}
"""
    if check_exception:
        mock__check.side_effect = check_exception
    with patch("ruamel.yaml.YAML.load", return_value=yaml.load(yaml_str)):
        check = check_pinning(file)
        if expected:
            assert len(check) == 1
            problem: str = check.pop(0)
            assert problem.startswith(f"{file_path}:4:")
            assert expected in problem
        assert not check


def test_check_pinning_with_comment_before_with():
    """Test that comments before 'with:' don't cause AttributeError."""
    file = MagicMock()
    file_path = ".github/workflows/test.yaml"
    file.__str__.return_value = file_path
    yaml = ruamel.yaml.YAML()
    yaml_str = """\
jobs:
  test-job:
    runs-on: ubuntu-latest
    steps:
    - uses: actions/checkout@8e8c483db84b4bee98b60c0593521ed34d9990e8 # v6.0.1
      with:
        # Hello
        ref: ${{ github.event.pull_request.head.ref }}
"""
    with patch("ruamel.yaml.YAML.load", return_value=yaml.load(yaml_str)):
        # Should not raise AttributeError
        result = check_pinning(file)
        # The action is properly pinned, so no problems should be reported
        assert result == []


@patch("check_gha_pinning._check")
@patch("check_gha_pinning._get_action_refs")
def test_check_pinning_success_github_check(
    mock__get_action_refs: MagicMock,
    mock__check: MagicMock,
):
    file = MagicMock()
    file_path = ".github/workflows/test.yaml"
    file.__str__.return_value = file_path
    yaml = ruamel.yaml.YAML()

    action = "invalid_action@v3"
    yaml_str = f"""\
jobs:
  some_job:
    steps:
      - uses: {action}
"""
    mock__check.side_effect = _NotPinnedToCommitError()

    by_sha = {
        "aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d": ["v3", "v3.1", "v3.1.5"],
    }
    by_tag = _build_by_tags_from_by_sha(by_sha)
    mock__get_action_refs.return_value = (by_tag, by_sha, {})
    with patch("ruamel.yaml.YAML.load", return_value=yaml.load(yaml_str)):
        assert check_pinning(file) == [
            f".github/workflows/test.yaml:4: {action} is not pinned to commit (should be aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d # v3.1.5)"
        ]


@pytest.mark.parametrize("reusable_workflow", [False, True])
@pytest.mark.parametrize(
    "version, tag",
    [
        ("v4.1.1", "v4.1.1"),
        ("v4.1.2", "v4.1.1"),
        ("v4.1.1-rc.1", "v4.1.1"),
        ("v4.1.1-rc.1", "v4.1.1-rc.1"),
        ("v4.1.1+build.1", "v4.1.1+build.1"),
        ("v4.1.1.9", "v4.1.1"),
    ],
)
@patch("subprocess.check_output")
def test_check_pinning_version_comment(
    mock_check_output: MagicMock,
    tmp_path: Path,
    reusable_workflow: bool,
    version: str,
    tag: str,
):
    sha = "aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d"
    action = f"example/repo/.github/workflows/test.yml@{sha}" if reusable_workflow else f"actions/checkout@{sha}"
    uses = f"    uses: {action}" if reusable_workflow else f"    steps:\n      - uses: {action}"
    workflow = tmp_path / "test.yaml"
    workflow.write_text(f"jobs:\n  test:\n{uses} # {version}\n")
    by_sha = {sha: ["v4", tag], "b" * 40: ["v4.1.2"]}
    mock_check_output.return_value = _build_ls_remote_output(by_sha)

    expected = []
    if version != tag:
        line = 3 if reusable_workflow else 4
        expected = [f"{workflow}:{line}: {action}: version comment {version} does not match pinned commit"]
    assert check_pinning(workflow, check_for_version_mismatch=True) == expected
    mock_check_output.assert_called_once_with(
        ["git", "ls-remote", "--tags", "--heads", "--exit-code", _build_github_url(action)], text=True, stderr=None
    )


@pytest.mark.parametrize(
    "action, comment, enabled",
    [
        ("actions/checkout@aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d", "", True),
        ("actions/checkout@aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d", " # v4.1.2", False),
        ("actions/checkout@aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d", "\n        # v4.1.2", True),
        ("actions/checkout@aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d", " # note\n        # v4.1.2", True),
        ("actions/checkout@aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d", " # v4.1.2 # noqa: gha-pinning", True),
        ("./local-action", " # v4.1.2", True),
        ("docker://image@sha256:" + "a" * 64, " # v4.1.2", True),
    ],
)
@patch("check_gha_pinning._get_action_refs")
def test_check_pinning_version_comment_skipped(
    mock__get_action_refs: MagicMock, tmp_path: Path, action: str, comment: str, enabled: bool
):
    workflow = tmp_path / "test.yaml"
    workflow.write_text(f"jobs:\n  test:\n    steps:\n      - uses: {action}{comment}\n")

    assert check_pinning(workflow, check_for_version_mismatch=enabled) == []
    mock__get_action_refs.assert_not_called()


@pytest.mark.parametrize("error_type", [_RepoNotFoundError, _RepoHasNoRefsError])
@patch("check_gha_pinning._get_action_refs")
def test_check_pinning_version_comment_lookup_error(
    mock__get_action_refs: MagicMock, tmp_path: Path, error_type: type[Exception]
):
    action = "actions/checkout@aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d"
    workflow = tmp_path / "test.yaml"
    workflow.write_text(f"jobs:\n  test:\n    steps:\n      - uses: {action} # v4.1.1\n")
    mock__get_action_refs.side_effect = error_type("lookup failed")

    assert check_pinning(workflow, check_for_version_mismatch=True) == [f"{workflow}:4: {action}: lookup failed"]


_FIX_SHA = "aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d"


@pytest.mark.parametrize("branch", ["main", "release/v1", "release@candidate"])
@pytest.mark.parametrize("with_tags", [False, True])
@pytest.mark.parametrize("fix", [False, True])
@patch("subprocess.check_output")
def test_check_pinning_branch_suggestion(
    mock_check_output: MagicMock, tmp_path: Path, branch: str, with_tags: bool, fix: bool
):
    action = f"example/repo@{branch}"
    workflow = tmp_path / "test.yaml"
    original = f"jobs:\n  test:\n    steps:\n      - uses: {action}\n"
    workflow.write_text(original)
    mock_check_output.return_value = f"{_FIX_SHA}\trefs/heads/{branch}"
    if with_tags:
        mock_check_output.return_value += f"\n{_FIX_SHA}\trefs/tags/v1.2.3"

    assert check_pinning(workflow, fix=fix) == [
        f"{workflow}:4: {action} is not pinned to commit (should be {_FIX_SHA})"
    ]
    assert workflow.read_text() == original
    mock_check_output.assert_called_once_with(
        ["git", "ls-remote", "--tags", "--heads", "--exit-code", "https://github.com/example/repo"],
        text=True,
        stderr=None,
    )


@patch("subprocess.check_output")
def test_version_shaped_branch_suggestion_round_trips_without_tag_comment(mock_check_output: MagicMock, tmp_path: Path):
    branch = "v1.2.3"
    action = f"example/repo@{branch}"
    workflow = tmp_path / "test.yaml"
    workflow.write_text(f"jobs:\n  test:\n    steps:\n      - uses: {action}\n")
    mock_check_output.return_value = f"{_FIX_SHA}\trefs/heads/{branch}"

    assert check_pinning(workflow) == [f"{workflow}:4: {action} is not pinned to commit (should be {_FIX_SHA})"]

    workflow.write_text(f"jobs:\n  test:\n    steps:\n      - uses: example/repo@{_FIX_SHA}\n")
    assert check_pinning(workflow, check_for_version_mismatch=True) == []
    mock_check_output.assert_called_once_with(
        ["git", "ls-remote", "--tags", "--heads", "--exit-code", "https://github.com/example/repo"],
        text=True,
        stderr=None,
    )


@pytest.mark.parametrize("ref", ["v1", "release/v1"])
@pytest.mark.parametrize("fix", [False, True])
@patch("subprocess.check_output")
def test_check_pinning_tag_precedes_same_named_branch(
    mock_check_output: MagicMock, tmp_path: Path, fix: bool, ref: str
):
    action = f"example/repo@{ref}"
    specific_tag = f"{ref}.2.3"
    workflow = tmp_path / "test.yaml"
    workflow.write_text(f"jobs:\n  test:\n    steps:\n      - uses: {action}\n")
    mock_check_output.return_value = (
        f"{'b' * 40}\trefs/heads/{ref}\n"
        f"{'c' * 40}\trefs/tags/{ref}\n"
        f"{_FIX_SHA}\trefs/tags/{ref}^{{}}\n"
        f"{_FIX_SHA}\trefs/tags/{specific_tag}"
    )

    status = "fixed:" if fix else "should be"
    assert check_pinning(workflow, fix=fix) == [
        f"{workflow}:4: {action} is not pinned to commit ({status} {_FIX_SHA} # {specific_tag})"
    ]
    expected_action = f"example/repo@{_FIX_SHA} # {specific_tag}" if fix else action
    assert workflow.read_text() == f"jobs:\n  test:\n    steps:\n      - uses: {expected_action}\n"


@pytest.mark.parametrize("with_tags", [False, True])
@patch("subprocess.check_output")
def test_version_comment_does_not_use_branch_names(mock_check_output: MagicMock, tmp_path: Path, with_tags: bool):
    action = f"example/repo@{_FIX_SHA}"
    workflow = tmp_path / "test.yaml"
    workflow.write_text(f"jobs:\n  test:\n    steps:\n      - uses: {action} # v1.2.3\n")
    mock_check_output.return_value = f"{_FIX_SHA}\trefs/heads/v1.2.3"
    if with_tags:
        mock_check_output.return_value += f"\n{_FIX_SHA}\trefs/tags/v1.2.2"

    status = " (fixed: # v1.2.2)" if with_tags else ""
    assert check_pinning(workflow, check_for_version_mismatch=True, fix=True) == [
        f"{workflow}:4: {action}: version comment v1.2.3 does not match pinned commit{status}"
    ]
    version = "v1.2.2" if with_tags else "v1.2.3"
    assert workflow.read_text() == f"jobs:\n  test:\n    steps:\n      - uses: {action} # {version}\n"


@patch("subprocess.check_output")
def test_branch_only_repo_does_not_fall_back_to_github(
    mock_check_output: MagicMock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://ghe.example.com")
    mock_check_output.return_value = f"{_FIX_SHA}\trefs/heads/main"
    workflow = tmp_path / "test.yaml"
    workflow.write_text("jobs:\n  test:\n    uses: example/repo/.github/workflows/test.yml@missing\n")

    assert check_pinning(workflow) == [
        f"{workflow}:3: example/repo/.github/workflows/test.yml@missing: tag or branch missing not found"
    ]
    assert mock_check_output.call_args_list == [
        _ls_remote_call("https://ghe.example.com/example/repo", subprocess.DEVNULL)
    ]


def test_branch_suggestion_with_local_git_repo(tmp_path: Path):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "--quiet", "--initial-branch=release/v1", str(repo)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--quiet",
            "--allow-empty",
            "-m",
            "Initial commit",
        ],
        check=True,
    )
    sha = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    workflow = tmp_path / "test.yaml"
    action = "example/repo/.github/workflows/test.yml@release/v1"
    original = f"jobs:\n  test:\n    uses: {action}\n"
    workflow.write_text(original)

    with patch("check_gha_pinning._build_github_url", return_value=str(repo)):
        assert check_pinning(workflow, fix=True) == [
            f"{workflow}:3: {action} is not pinned to commit (should be {sha})"
        ]
    assert workflow.read_text() == original


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
@pytest.mark.parametrize(
    "line, fixed",
    [
        ("- uses: actions/checkout@v4", f"- uses: actions/checkout@{_FIX_SHA} # v4.1.1"),
        ("- uses: actions/checkout@v4  ", f"- uses: actions/checkout@{_FIX_SHA} # v4.1.1"),
        ('- uses: "actions/checkout@v4"  # note', f'- uses: "actions/checkout@{_FIX_SHA}"  # v4.1.1 # note'),
        ("- uses: 'actions/checkout@v4' #v4", f"- uses: 'actions/checkout@{_FIX_SHA}' #v4.1.1"),
        ("- {uses: actions/checkout@v4}", None),
    ],
)
@patch("check_gha_pinning._get_action_refs")
def test_check_pinning_fix_unpinned(
    mock__get_action_refs: MagicMock, tmp_path: Path, line: str, fixed: str | None, eol: str
):
    by_sha = {_FIX_SHA: ["v4", "v4.1.1"]}
    mock__get_action_refs.return_value = (_build_by_tags_from_by_sha(by_sha), by_sha, {})
    workflow = tmp_path / "test.yaml"
    head = f"jobs:{eol}  test:{eol}    steps:{eol}"
    workflow.write_bytes(f"{head}    {line}{eol}    - run: true{eol}".encode())

    problems = check_pinning(workflow, fix=True)

    assert workflow.read_bytes().decode() == f"{head}    {fixed or line}{eol}    - run: true{eol}"
    status = "fixed:" if fixed else "should be"
    assert problems == [f"{workflow}:4: actions/checkout@v4 is not pinned to commit ({status} {_FIX_SHA} # v4.1.1)"]


@pytest.mark.parametrize(
    "by_sha, fixed_comment",
    [
        ({_FIX_SHA: ["v4", "v4.1.1"], "b" * 40: ["v4.1.2"]}, "# v4.1.1 # note"),
        ({"b" * 40: ["v4.1.2"]}, None),
    ],
)
@patch("check_gha_pinning._get_action_refs")
def test_check_pinning_fix_version_comment(
    mock__get_action_refs: MagicMock, tmp_path: Path, by_sha: ActionTagsBySha, fixed_comment: str | None
):
    mock__get_action_refs.return_value = (_build_by_tags_from_by_sha(by_sha), by_sha, {})
    action = f"actions/checkout@{_FIX_SHA}"
    workflow = tmp_path / "test.yaml"
    workflow.write_text(f"jobs:\n  test:\n    steps:\n      - uses: {action} # v4.1.2 # note\n")

    problems = check_pinning(workflow, check_for_version_mismatch=True, fix=True)

    comment = fixed_comment or "# v4.1.2 # note"
    assert workflow.read_text() == f"jobs:\n  test:\n    steps:\n      - uses: {action} {comment}\n"
    status = " (fixed: # v4.1.1)" if fixed_comment else ""
    assert problems == [f"{workflow}:4: {action}: version comment v4.1.2 does not match pinned commit{status}"]


@patch("subprocess.check_output")
def test_check_pinning_default_does_not_access_network(mock_check_output: MagicMock, tmp_path: Path):
    workflow = tmp_path / "test.yaml"
    workflow.write_text(
        "jobs:\n  test:\n    steps:\n"
        "      - uses: actions/checkout@aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d # v4.1.2\n"
    )

    assert check_pinning(workflow) == []
    mock_check_output.assert_not_called()


@patch("check_gha_pinning._check")
@patch("check_gha_pinning._get_action_refs")
def test_check_pinning_ref_not_found(
    mock__get_action_refs: MagicMock,
    mock__check: MagicMock,
):
    file = MagicMock()
    file_path = ".github/workflows/test.yaml"
    file.__str__.return_value = file_path
    yaml = ruamel.yaml.YAML()
    yaml_str = """\
jobs:
  some_job:
    steps:
      - uses: actions/checkout@v2
"""
    mock__check.side_effect = _NotPinnedToCommitError()

    by_sha = {
        "aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d": ["v3", "v3.1", "v3.1.5"],
    }
    by_tag = _build_by_tags_from_by_sha(by_sha)
    mock__get_action_refs.return_value = (by_tag, by_sha, {})

    with patch("ruamel.yaml.YAML.load", return_value=yaml.load(yaml_str)):
        assert check_pinning(file) == [".github/workflows/test.yaml:4: actions/checkout@v2: tag or branch v2 not found"]


@patch("check_gha_pinning._check")
@patch("check_gha_pinning._get_action_refs")
def test_check_pinning_repo_not_found(
    mock__get_action_refs: MagicMock,
    mock__check: MagicMock,
):
    file = MagicMock()
    file_path = ".github/workflows/test.yaml"
    file.__str__.return_value = file_path
    yaml = ruamel.yaml.YAML()
    yaml_str = """\
jobs:
  some_job:
    steps:
      - uses: actions/checkout@v2
"""
    mock__check.side_effect = _NotPinnedToCommitError()
    mock__get_action_refs.side_effect = _RepoNotFoundError("repo https://github.com/actions/checkout not found")

    with patch("ruamel.yaml.YAML.load", return_value=yaml.load(yaml_str)):
        assert check_pinning(file) == [
            (
                ".github/workflows/test.yaml:4: actions/checkout@v2 is not pinned to commit "
                "(repo https://github.com/actions/checkout not found)"
            )
        ]


@patch("pathlib.Path")
@patch("check_gha_pinning.check_pinning")
def test_main_success_no_args_no_files(mock_check_pinning: MagicMock, mock_path: MagicMock):
    mock_path.return_value.is_file.return_value = False
    mock_path.return_value.is_dir.return_value = True
    mock_path.return_value.rglob.return_value = []
    with patch.object(sys, "argv", ["check_gha_pinning"]):
        mock_check_pinning.return_value = []
        assert check_gha_pinning_main() == 0

        mock_check_pinning.assert_not_called()
        mock_path.assert_called_with(".github/workflows")


@patch("pathlib.Path")
def test_main_success_args_files(mock_path: MagicMock):
    mock_path.return_value.is_file.return_value = True
    mock_path.return_value.is_dir.return_value = False
    mock_path.return_value.__hash__.side_effect = [1, 2]
    with patch.object(sys, "argv", ["check_gha_pinning", "file1", "file2"]):
        with patch("check_gha_pinning.check_pinning") as mock_check_pinning:
            mock_check_pinning.return_value = []
            assert check_gha_pinning_main() == 0
            mock_path.assert_has_calls([call("file1"), call("file2")], any_order=True)

            mock_check_pinning.assert_called()
            assert mock_check_pinning.call_count == 2


@pytest.mark.parametrize(
    "flags, enabled, fix",
    [([], False, False), (["--check-for-version-mismatch"], True, False), (["--fix"], False, True)],
)
@patch("pathlib.Path")
@patch("check_gha_pinning.check_pinning")
def test_main_version_check_option(
    mock_check_pinning: MagicMock, mock_path: MagicMock, flags: list[str], enabled: bool, fix: bool
):
    mock_path.return_value.is_file.return_value = True
    with patch.object(sys, "argv", ["check_gha_pinning", *flags, "file1"]):
        mock_check_pinning.return_value = []
        assert check_gha_pinning_main() == 0
        mock_check_pinning.assert_called_once_with(mock_path.return_value, check_for_version_mismatch=enabled, fix=fix)


@patch("pathlib.Path")
@patch("check_gha_pinning.check_pinning")
def test_main_skip_git_check_option(
    mock_check_pinning: MagicMock, mock_path: MagicMock, monkeypatch: pytest.MonkeyPatch
):
    mock_path.return_value.is_file.return_value = True
    monkeypatch.setenv("GHA_PINNING_SKIP_GIT_CHECK", "")
    with patch.object(sys, "argv", ["check_gha_pinning", "--skip-git-check", "file1"]):
        mock_check_pinning.return_value = []
        assert check_gha_pinning_main() == 0
        assert os.environ["GHA_PINNING_SKIP_GIT_CHECK"] == "1"
        mock_check_pinning.assert_called_once_with(mock_path.return_value, check_for_version_mismatch=False, fix=False)


@pytest.mark.parametrize("flags, env_value", [(["--skip-git-check"], ""), ([], "1")])
def test_main_rejects_fix_without_git_lookups(
    flags: list[str], env_value: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setenv("GHA_PINNING_SKIP_GIT_CHECK", env_value)
    monkeypatch.setattr(sys, "argv", ["check-gha-pinning", "--fix", *flags, __file__])
    with patch("check_gha_pinning.check_pinning") as check, pytest.raises(SystemExit) as exc:
        check_gha_pinning_main()

    assert exc.value.code == 2
    assert "--fix requires Git lookups" in capsys.readouterr().err
    check.assert_not_called()


def test_main_success_args_dirs():
    with patch("pathlib.Path") as mock_file:
        mock_file.return_value.is_file.return_value = True
        mock_file.return_value.__hash__.side_effect = [1, 2, 3, 4]
        with patch("pathlib.Path") as mock_path:
            mock_path.return_value.is_file.return_value = False
            mock_path.return_value.is_dir.return_value = True
            mock_path.return_value.rglob.side_effect = [
                [mock_file("file1"), mock_file("file2")],
                [mock_file("file3"), mock_file("file4")],
            ]
            with patch.object(sys, "argv", ["check_gha_pinning", "dir1", "dir2"]):
                with patch("check_gha_pinning.check_pinning") as mock_check_pinning:
                    mock_check_pinning.return_value = []
                    assert check_gha_pinning_main() == 0
                    mock_path.assert_has_calls([call("dir1"), call("dir2")], any_order=True)
                    mock_file.assert_has_calls(
                        [call("file1"), call("file2"), call("file3"), call("file4")], any_order=True
                    )

                    mock_check_pinning.assert_called()
                    assert mock_check_pinning.call_count == 4


@patch("builtins.print")
@patch("pathlib.Path")
@patch("check_gha_pinning.check_pinning")
def test_main_success_args_file_with_problems(
    mock_check_pinning: MagicMock, mock_file: MagicMock, mock_print: MagicMock
):
    mock_file.return_value.is_file.return_value = True
    with patch.object(sys, "argv", ["check_gha_pinning", "file1"]):
        mock_check_pinning.return_value = ["line1", "line2"]
        assert check_gha_pinning_main() == 1

        mock_check_pinning.assert_called()
        mock_print.assert_called()
        mock_print.assert_called_once_with("line1\nline2")
