# check-gha-pinning

[![CI status](https://img.shields.io/github/actions/workflow/status/lalten/check-gha-pinning/ci.yml?branch=main)](https://github.com/lalten/check-gha-pinning/actions)
[![MIT License](https://img.shields.io/github/license/lalten/check-gha-pinning)](https://github.com/lalten/check-gha-pinning/blob/main/LICENSE)

Tool and [pre-commit](https://pre-commit.com) hook to check if a GitHub Actions workflow file is pinned to a specific commit hash of an action.

## Usage

Add the following to your `.pre-commit-config.yaml`:

```yaml
- repo: https://github.com/lalten/check-gha-pinning
  rev: v1.2.0 # or whatever is the latest version
  hooks:
    - id: check-gha-pinning
```

If a GitHub Actions Workflow is `using` an action without a commit hash, the hook will fail like this:

```
.github/workflows/ci.yml:11: actions/checkout@v4.1.1 is not pinned to commit (should be b4ffde65f46336ab88eb53be808477a3936bae11)
```

The whole action ref must be a 40-character commit SHA. A `docker://` action must use an `@sha256:` digest with exactly 64 hexadecimal digits; an image tag alone is not a pin.

## GitHub-native enforcement

GitHub also supports pinning requirements as an organization or enterprise policy. Enable **Require actions to be pinned to a full-length commit SHA** under the organization or enterprise Actions policy to prevent workflows from using unpinned actions.

- [Disabling or limiting GitHub Actions for an organization](https://docs.github.com/en/organizations/managing-organization-settings/disabling-or-limiting-github-actions-for-your-organization)
- [Enforcing GitHub Actions policies for an enterprise](https://docs.github.com/en/enterprise-cloud@latest/admin/enforcing-policies/enforcing-policies-for-your-enterprise/enforcing-policies-for-github-actions-in-your-enterprise)
- [GitHub Actions security guidance for pinning third-party actions](https://docs.github.com/en/actions/reference/security/secure-use#using-third-party-actions)

The native policy is the central enforcement layer for repositories in your organization or enterprise. This hook also provides fast local feedback, version-mismatch checks, and autofixes before a pull request reaches GitHub.

## Configuration

You can ignore the pinning of some actions by adding a `noqa: gha-pinning` comment on the uses line.
Example:

```yaml
jobs:
  ci:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4.1.1 # noqa: gha-pinning
      - uses: actions/setup-python@0a5c61591373683505ea898e09a3ea4f39ef2b9c # v5.0.0
```

By default the hook will check yaml files in `.github/workflows` (see [.pre-commit-hooks.yaml](.pre-commit-hooks.yaml)).
You can override this by setting the `files` parameter of the hook.

To verify that inline `# vX.Y.Z` comments on SHA-pinned actions match a tag for that commit,
enable the optional check in your hook configuration (requires a release containing this feature):

```yaml
hooks:
  - id: check-gha-pinning
    args: [--check-for-version-mismatch]
```

Version suffixes such as `-rc.1` and `+build.1` are compared exactly. Actions without an inline version comment are unchanged.
This opt-in check requires network access, even when `GHA_PINNING_SKIP_GIT_CHECK` is set.
By default, SHA-pinned actions do not trigger network lookups.

Commit suggestions resolve tags first, then branch heads. If a tag and branch share a name, the tag takes precedence, matching GitHub Actions. Branch suggestions omit the inline version comment and must be fixed by hand.
To disable the suggestion for the commit hashes of tag and branch pins, set the `GHA_PINNING_SKIP_GIT_CHECK` environment variable or pass `--skip-git-check` to the CLI.

### Autofix

Pass `--fix` to rewrite the workflow files in place instead of only suggesting the commit hash (requires a release containing this feature):

```yaml
hooks:
  - id: check-gha-pinning
    args: [--fix]
```

```diff
-      - uses: actions/checkout@v4.1.1
+      - uses: actions/checkout@b4ffde65f46336ab88eb53be808477a3936bae11 # v4.1.1
```

Combined with `--check-for-version-mismatch`, mismatched version comments are updated to the most specific tag of the pinned commit (the pinned commit itself is never changed).
Unpinned containers, branch pins and actions whose tag can't be resolved still have to be fixed by hand.
`--fix` requires Git lookups and exits with an error before checking any files if `--skip-git-check` is passed or `GHA_PINNING_SKIP_GIT_CHECK` is nonempty.

### Private repositories and GitHub Enterprise

Commit hash suggestions are looked up with `git ls-remote`, so authentication is handled by your usual git credentials (e.g. a credential helper).
Actions are looked up the way GitHub Actions resolves them: first on the host in the `GITHUB_SERVER_URL` environment variable (GitHub Actions sets it automatically), then on `https://github.com` if the repository isn't there.
To check against GitHub Enterprise Server or ghe.com outside of GitHub Actions, set it yourself, e.g. `GITHUB_SERVER_URL=https://github.example.com`.
Note that the repository name is sent to `https://github.com` whenever it can't be found (or accessed) on your instance.

If an unpinned action's repository cannot be found (or accessed), it is still reported as not pinned to commit, just without the suggested hash.

## References

This pre-commit hook was inspired by https://github.com/zgosalvez/github-actions-ensure-sha-pinned-actions.

Alternatives:

- https://github.com/zgosalvez/github-actions-ensure-sha-pinned-actions
- https://github.com/mheap/pin-github-action
- https://github.com/renovatebot/renovate/blob/main/docs/usage/configuration-options.md#pindigests
- https://github.com/rhysd/actionlint (does not check action pinning as of 2023-02-11)
