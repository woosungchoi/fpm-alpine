# CI and publication operations

Lifecycle policy: [SUPPORT.md](../SUPPORT.md) is canonical. `build/versions.json`
and `build/automation-policy.json` define the canonical build and matrix inputs
and the allowed-bump boundaries. GitHub Actions is the sole publisher.

## Required status check

`smoke-test` builds PHP 8.2–8.6 on native amd64 and arm64 runners. The aggregate required check is `docker-smoke`; it passes only when the `dependency-safety` job and all `docker-smoke-matrix` jobs pass.

Protected `main` must require `docker-smoke`.

PR checks are the **pre-merge** gate. The separate `main` push verification starts
**after** merging; it cannot be a prerequisite for the merge that triggers it.
The Actions run titles distinguish these phases without renaming `smoke-test`
or the required `docker-smoke` check.

The updater additionally waits for **all** checks and commit statuses on the
exact PR head, not just required checks. Queued workflow runs are checked even
before their jobs appear. Only the latest run of each workflow/event is used,
so a successful retry supersedes an older failed run. Success must remain stable
across two observations. Failure, cancellation, skipped/neutral checks, missing
smoke evidence, API errors, changed PR heads, or a ten-minute timeout prevent
merging. The read-only gate is repeated immediately before the exact-SHA squash
merge; no future native auto-merge request is left behind. Protected-branch
strict/up-to-date checks and admin enforcement must remain enabled. New mandatory
CI workflows must also be added to branch protection, since no client-side check
can atomically guard a future check that has not yet been registered.
If a separate check recovers after the merge controller times out, rerun the
failed `dependency-auto-merge` job; it revalidates the current PR and all checks.

## Automatic PHP patch flow

The active automation has one path:

1. `dependency-update-pr` checks the existing PHP 8.2, 8.3, 8.4, 8.5, and 8.6 lines.
2. A newer same-minor PHP patch or refreshed digest creates one scoped PR.
3. `smoke-test` runs the required CI matrix.
4. `dependency-auto-merge` waits for all PR checks, then squash-merges the validated exact head.
5. The merged `build/versions.json` change triggers `dependency-auto-publish` on protected `main`.
6. One Buildx invocation per affected minor pushes the same multi-platform image to:
   - `docker.io/woosungchoi/fpm-alpine:<minor>`
   - `ghcr.io/woosungchoi/fpm-alpine:<minor>`
7. The publisher reads both registries back, requires the same top-level digest, and requires linux/amd64 and linux/arm64 manifests.
8. A successful automatic publisher run with an actually completed publish job triggers the next updater discovery pass. A skipped publication does not continue the updater chain.

There is no automatic new-minor onboarding. PHP 8.7 or any later minor requires a reviewed policy change. The updater selects only newer releases from the PECL stable channel. Each extension update passes PR checks before publication across all maintained PHP minors. There is intentionally no `latest` tag.

### Skipped publication versus failure

Automatic publication only accepts a `build/versions.json`-only change for one
same-minor PHP patch or digest. Keep test, source, and workflow fixes in separate
PRs when an update should use this automatic path.

A valid change requiring manual review (including a versions update mixed with
test fixes, as in PR #111), or a change with no image update, completes preparation
successfully but **skips** the publish job. The job summary records the classifier
reason and manual synchronization instructions. Neither registry tags nor the
next updater PR are changed by this skipped run. After review, use the manual
entry point below for each affected minor, or `all` for shared changes.

Invalid manifests, source commits, classification errors, and unsupported manual
inputs still **fail**. This distinction does not expand the automatic publishing
allowlist or bypass the protected production environment.

Likewise, `dependency-auto-merge` preselects open dependency automation PRs before
deep validation or creating an App token. An ordinary source/test/workflow fix,
a closed PR, or another non-candidate is an expected skip, not a failed merge.
Eligible candidates still undergo the full dependency, identity, and exact-head
checks; API or validation errors remain failures.

## Configuration

Repository variables:

- `DEPENDENCY_AUTOMATION_ENABLED=true` enables automatic PR creation.
- `DEPENDENCY_AUTO_MERGE_ENABLED=true` enables exact-head merging after all PR CI succeeds.
- `DEPENDENCY_UPDATE_APP_ID` identifies the repository-scoped updater GitHub App.

Repository secrets:

- `DEPENDENCY_UPDATE_APP_PRIVATE_KEY`
- `DOCKERHUB_USERNAME`
- `DOCKERHUB_TOKEN`

The updater App needs only repository Contents and Pull requests read/write permissions. Registry secrets are used only by the protected `fpm-auto-production` environment after a trusted `main` merge.

## Manual synchronization

Use the same publisher workflow to republish one minor or all active minors. This is a retry/synchronization entry point, not a separate publication implementation.

```bash
HOME=/home/openclaw XDG_CONFIG_HOME= gh workflow run dependency-auto-publish.yml \
  --repo woosungchoi/fpm-alpine --ref main -f version=8.5

HOME=/home/openclaw XDG_CONFIG_HOME= gh workflow run dependency-auto-publish.yml \
  --repo woosungchoi/fpm-alpine --ref main -f version=all
```

## Pause and resume

To stop new update PRs:

```bash
HOME=/home/openclaw XDG_CONFIG_HOME= gh variable set DEPENDENCY_AUTOMATION_ENABLED \
  --repo woosungchoi/fpm-alpine --body false
```

To stop automatic merges:

```bash
HOME=/home/openclaw XDG_CONFIG_HOME= gh variable set DEPENDENCY_AUTO_MERGE_ENABLED \
  --repo woosungchoi/fpm-alpine --body false
```

Disabling these variables does not cancel an already running publisher. Check active runs before operational changes:

```bash
HOME=/home/openclaw XDG_CONFIG_HOME= gh run list \
  --repo woosungchoi/fpm-alpine --workflow dependency-auto-publish.yml --limit 10
```

Rollback is a normal retry of the same `dependency-auto-publish` workflow for
the selected minor after correcting `main`; there is no separate recovery or
registry transaction workflow.

## Other workflows

- `publish.yml`: owner-only immutable GHCR canary publisher; it does not move production tags.
- `verify-published-manifest.yml`: manual/scheduled public manifest verification.
- `sync-dockerhub-metadata.yml`: owner-only Docker Hub description synchronization.
- `prune-dockerhub-tags.yml`: owner-only read-only pruning plan; it does not delete tags.
- `php-lifecycle.yml`: lifecycle/EOL reporting.

`dependency-freshness.yml` opens or updates a `dependency-freshness` issue when
the checked source state needs attention. `verify-published-manifest.yml` opens or updates a `manifest-failure` issue after a failed public manifest check.

## External Snyk webhook

The external Snyk webhook is a non-required external advisory signal. The
repository maintainer owns the integration. It is not a publisher or required
check and does not replace the exact-subject Trivy fixable-CRITICAL gate.
If that integration reports a PR check/status, automatic merging still waits
for its success under the all-checks policy above.

## Verification scope and source improvements

`verify-published-manifest` is a daily/post-push platform inventory, with one frozen
digest per moving tag. Its green result does not verify runtime or supply-chain
attestations. `published-runtime-smoke` runs weekly/manual and for PRs changing its verification path and anonymously reuses
the Docker Hub exact-subject verifier, registry parity script and scanner. It checks
the published source manifest from protected main history instead of assuming that
every existing image was built from today's HEAD. Verification reports and APK
version/architecture evidence are uploaded even on failure.

The current dependency publisher does not create Cosign signatures. The weekly
workflow states this limitation and leaves existing signed-subject gates unchanged.
Restoring signed publication or expanding mutation/controller policy is a separate
reviewed decision; a missing signature is never reported as verified.

The local `scripts/build-local-image.py` selects the same validated inputs as CI.
Dockerfile has no independent mutable source defaults. Source/test/workflow changes
without a versions manifest diff do not trigger dependency-auto-publish. Main smoke
and manifest CI run after their merge; deploying a newly built image requires a
separately authorized publication. No runtime verifier updates application servers.

## Maintenance reliability

Dependency discovery runs daily at 05:15 UTC and still serializes one eligible
candidate at a time. Idempotent upstream reads retry transient transport/HTTP
failures at most three times; redirects, size limits and invalid metadata still
fail closed. Dependabot remains the owner of GitHub Actions pins.

The runtime contract defaults to rejecting every unreviewed APK change. CI opts
into native `apk version -t` comparison using a frozen local candidate image ID,
without network, writable filesystem or capabilities. This permits forward
package versions only on the same stable Alpine major/minor branch. Package
names, architectures, PHP modules, iconv and FPM configuration remain protected;
PHP downgrades and unknown/changed Alpine branches fail. Accepted transitions are
printed alongside the baseline/candidate evidence. The subsequent vulnerability
scan, runtime mutations and reproducibility checks remain mandatory.

Cache exports are optional accelerators with bounded timeouts, not release gates.
Trusted default-branch recovery retries only current same-repository dependency
PR smoke runs with exclusively recognized transient failures, at most three total
attempts. Publication workflows are never automatically replayed by this recovery
job; existing digest-bound transaction reconciliation remains authoritative.

A separate daily health job at 08:43 UTC fails visibly if no scheduled dependency
check has succeeded in 48 hours. It does not send messages, change pins, merge PRs
or replay publication. This is a GitHub-side liveness check, not an independent
external scheduler; a GitHub-wide scheduler outage still requires external monitoring.

PECL archive downloads inside every Docker build retry transient curl failures
(up to three retries, 15-second connect timeout, 45-second per-attempt timeout,
120-second retry window). A final in-flight attempt can extend beyond that window.
HTTP 404 and checksum mismatches fail immediately; pinned URLs and SHA-256
verification remain mandatory before extraction. Dependency CI recovery also
recognizes curl HTTP 429/500/502/503/504 failures, while checksum failures block it.
