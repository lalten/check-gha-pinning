import argparse
import os
import pathlib
import re
import subprocess
import sys
from typing import NamedTuple

import ruamel.yaml
import ruamel.yaml.comments

IGNORE_PRAGMA = "noqa: gha-pinning"

_SHA256 = re.compile(r"\b[a-fA-F0-9]{64}\b")
_SHA1 = re.compile(r"\b[a-f0-9]{40}\b")
_VERSION_COMMENT = re.compile(r"^#[ \t]*(v\d+\.\d+\.\d+[^\s#]*)")
_REPO = re.compile(r"^[a-zA-Z0-9-]+/[a-zA-Z0-9-]+\b")
_TRAILING_COMMENT = re.compile(r"[ \t]*(#.*)?")
_LEADING_VERSION = re.compile(r"^#([ \t]*)v\d[^\s#]*")


class GHAPinningError(RuntimeError):
    """Base class for all errors raised by this module."""


class _RefNotFoundError(GHAPinningError):
    """Git ref is not found by `git ls-remote`."""


class _RepoNotFoundError(GHAPinningError):
    """GitHub repo is not found."""


class _RepoHasNoRefsError(GHAPinningError):
    """GitHub repo has no tags or branches."""


class _UnpinnedContainerError(GHAPinningError):
    """Container is not pinned to a sha256 hash."""


class _NotPinnedToCommitError(GHAPinningError):
    """Action is not pinned to a SHA1 commit hash."""


_GITHUB_URL = "https://github.com"


def _build_github_url(action: str, server_url: str = _GITHUB_URL) -> str:
    repo = re.match(_REPO, action)
    return f"{server_url}/{repo.group()}"


ActionTagsByTag = dict[str, str]
ActionTagsBySha = dict[str, list[str]]


class ActionRefs(NamedTuple):
    by_tag: ActionTagsByTag
    by_sha: ActionTagsBySha
    by_branch: dict[str, str]


def _get_action_refs(action: str) -> ActionRefs:
    server_url = (os.getenv("GITHUB_SERVER_URL") or _GITHUB_URL).rstrip("/")
    repo_urls = [_build_github_url(action, server_url)]
    if server_url != _GITHUB_URL:
        repo_urls.append(_build_github_url(action))

    for repo_url in repo_urls:
        try:
            return _ls_remote_refs(repo_url, quiet=repo_url != repo_urls[-1])
        except _RepoNotFoundError as ex:
            if repo_url == repo_urls[-1]:
                raise _RepoNotFoundError(f"repo {' or '.join(repo_urls)} not found") from ex


def _ls_remote_refs(repo_url: str, quiet: bool = False) -> ActionRefs:
    cmd = ["git", "ls-remote", "--tags", "--heads", "--exit-code", repo_url]
    by_tag: ActionTagsByTag = {}
    by_sha: ActionTagsBySha = {}
    by_branch: dict[str, str] = {}
    try:
        lines = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL if quiet else None).splitlines()
        if not lines:
            raise _RepoHasNoRefsError(f"repo {repo_url} has no tags or branches")
        refs = {}
        for line in lines:
            sha, ref = line.split("\t")
            refs[ref] = sha
        for ref, sha in refs.items():
            if ref.startswith("refs/tags/") and not ref.endswith("^{}"):
                tag = ref.removeprefix("refs/tags/")
                sha = refs.get(ref + "^{}", sha)
                by_tag[tag] = sha
                by_sha.setdefault(sha, []).append(tag)
            elif ref.startswith("refs/heads/"):
                by_branch[ref.removeprefix("refs/heads/")] = sha
        return ActionRefs(by_tag, by_sha, by_branch)
    except subprocess.CalledProcessError as ex:
        if ex.returncode == 2:
            raise _RepoHasNoRefsError(f"repo {repo_url} has no tags or branches") from ex
        elif ex.returncode == 128:
            raise _RepoNotFoundError(f"repo {repo_url} not found") from ex
        raise


def _check(line: str) -> None:
    if "@" not in line:
        return  # local actions (./path) don't use @ versions.
    if line.startswith("docker://"):
        if "sha256:" not in line or not re.match(_SHA256, line.split("sha256:")[1]):
            raise _UnpinnedContainerError()
    elif not re.match(_SHA1, line.split("@")[1]):
        raise _NotPinnedToCommitError()


def _fix_line(lines: list[str], item: ruamel.yaml.comments.CommentedMap, new_action: str, tag: str) -> bool:
    """Rewrite the `uses:` line of `item` in place to `new_action # tag`. Return False if the layout is unsupported."""
    line, col = item.lc.value("uses")
    body = lines[line].rstrip("\r\n")
    eol = lines[line][len(body) :]
    for quote in ("", '"', "'"):
        value = f"{quote}{item['uses']}{quote}"
        if body.startswith(value, col):
            break
    else:
        return False  # e.g. block scalars
    end = col + len(value)
    trailing = _TRAILING_COMMENT.fullmatch(body, end)
    if not trailing:
        return False  # e.g. flow mappings
    comment = trailing.group(1)
    if not comment:
        separator, comment = " ", f"# {tag}"
    else:
        separator = body[end : trailing.start(1)]
        if _LEADING_VERSION.match(comment):
            comment = _LEADING_VERSION.sub(lambda m: f"#{m.group(1)}{tag}", comment, count=1)
        else:
            comment = f"# {tag} {comment}"
    lines[line] = f"{body[:col]}{quote}{new_action}{quote}{separator}{comment}{eol}"
    return True


def check_pinning(file: pathlib.Path, check_for_version_mismatch: bool = False, fix: bool = False) -> list[str]:
    try:
        workflow: dict = ruamel.yaml.YAML().load(file)
    except ruamel.yaml.YAMLError as ex:
        return [f"Error parsing yaml: {ex}"]

    try:
        jobs: dict = workflow.get("jobs", {})
    except AttributeError:
        return []

    lines: list[str] = []
    if fix:
        with open(file, encoding="utf-8", newline="") as f:
            lines = f.readlines()
    fixed = False

    uses = [job for job in jobs.values() if "uses" in job]
    for job in jobs.values():
        for step in job.get("steps", []):
            if "uses" in step:
                uses.append(step)

    problems = []
    for item in uses:
        item: ruamel.yaml.comments.CommentedMap
        action: str = item["uses"]
        if IGNORE_PRAGMA in str(item.ca):
            continue
        prefix = f"{file}:{item.lc.line+1}: {action}"
        try:
            _check(action)
        except _UnpinnedContainerError:
            problems.append(f"{prefix} is not pinned to sha256")
        except _NotPinnedToCommitError:
            if os.getenv("GHA_PINNING_SKIP_GIT_CHECK"):
                problems.append(f"{prefix} is not pinned to commit")
            else:
                ref = action.split("@")[1]
                try:
                    tags, shas, branches = _get_action_refs(action)
                    hash = tags.get(ref)
                    if not hash:
                        hash = branches.get(ref)
                        if not hash:
                            raise _RefNotFoundError(f"tag or branch {ref} not found")
                        problems.append(f"{prefix} is not pinned to commit (should be {hash} # {ref})")
                        continue
                    tags = shas.get(hash)
                    specific_tag = max(tags, key=len)

                    if fix and _fix_line(lines, item, f"{action.split('@')[0]}@{hash}", specific_tag):
                        fixed = True
                        problems.append(f"{prefix} is not pinned to commit (fixed: {hash} # {specific_tag})")
                    else:
                        problems.append(f"{prefix} is not pinned to commit (should be {hash} # {specific_tag})")
                except (_RefNotFoundError, _RepoHasNoRefsError) as ex:
                    problems.append(f"{prefix}: {ex}")
                except _RepoNotFoundError as ex:
                    problems.append(f"{prefix} is not pinned to commit ({ex})")
        else:
            if not check_for_version_mismatch or "@" not in action or action.startswith("docker://"):
                continue
            comment = item.ca.items.get("uses", [None, None, None, None])[2]
            version_match = _VERSION_COMMENT.match(comment.value.split("\n", 1)[0]) if comment else None
            if not version_match:
                continue
            version = version_match.group(1)
            sha = action.split("@", 1)[1]
            try:
                tags, shas, _ = _get_action_refs(action)
                if tags.get(version) != sha:
                    message = f"{prefix}: version comment {version} does not match pinned commit"
                    sha_tags = shas.get(sha)
                    if fix and sha_tags and _fix_line(lines, item, action, specific_tag := max(sha_tags, key=len)):
                        fixed = True
                        message += f" (fixed: # {specific_tag})"
                    problems.append(message)
            except (_RepoHasNoRefsError, _RepoNotFoundError) as ex:
                problems.append(f"{prefix}: {ex}")

    if fixed:
        with open(file, "w", encoding="utf-8", newline="") as f:
            f.writelines(lines)

    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--check-for-version-mismatch",
        action="store_true",
        help="verify inline version comments against tags for the pinned commit (requires network access)",
    )
    parser.add_argument(
        "--skip-git-check",
        action="store_true",
        help="skip looking up commit hashes for tag and branch pins",
    )
    parser.add_argument(
        "--fix",
        action="store_true",
        help="rewrite files to pin actions to the suggested commits (and fix mismatched version comments)",
    )
    parser.add_argument("paths", nargs="*")
    args = parser.parse_args()
    if args.fix and (args.skip_git_check or os.getenv("GHA_PINNING_SKIP_GIT_CHECK")):
        parser.error("--fix requires Git lookups; remove --skip-git-check and unset GHA_PINNING_SKIP_GIT_CHECK")
    if args.skip_git_check:
        os.environ["GHA_PINNING_SKIP_GIT_CHECK"] = "1"
    paths = args.paths or [".github/workflows"]

    files = []
    for path in paths:
        p = pathlib.Path(path)
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            files.extend(f for f in p.rglob("*") if f.is_file())
    files = list(set(files))

    if problems := sum(
        (
            check_pinning(file, check_for_version_mismatch=args.check_for_version_mismatch, fix=args.fix)
            for file in files
        ),
        [],
    ):
        print("\n".join(problems))
        return 1
    return os.EX_OK


if __name__ == "__main__":
    sys.exit(main())
