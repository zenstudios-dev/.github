# Zen Studios — Release Management, CI/CD, and Reliability Architecture

This document describes the hardened GitHub Actions, Release Please, ZenLib reproducibility, and Modrinth release infrastructure across the [`zenstudios-dev`](https://github.com/zenstudios-dev) organization.

---

## 1. Branching, Permissions & Security Model

- **`main`** is protected on all 11 repositories via active GitHub Repository Rulesets blocking branch deletion and force-pushes and requiring all CI jobs to pass.
- **Least-Privilege Defaults:** All repositories use `default_workflow_permissions: read` with `can_approve_pull_request_reviews: true`.
- **Untrusted PR Isolation:** CI workflows (`reusable-plugin-ci.yml`) declare `permissions: { contents: read }` and receive no publication secrets. Release workflows (`reusable-release.yml`) run exclusively on `push` to `main` or manual `workflow_dispatch` — never on `pull_request`.
- **SHA-Pinned Node 24 Actions:** All third-party actions are pinned to verified commit SHAs with human-readable version comments (`actions/checkout@v7.0.1`, `actions/setup-java@v6.3.0`, `actions/upload-artifact@v7.0.2`, `gradle/actions@v6.5.0`, `googleapis/release-please-action@v5.0.4`, `actions/create-github-app-token@v3.5.0`).

---

## 2. Atomic Draft-Release Lifecycle (`reusable-release.yml`)

Every repository's `release-please-config.json` sets `"draft": true` so a broken build or validation error **can never publish an incomplete public release**:

1. **Release PR Review & Merge:** Conventional Commits on `main` cause Release Please to open/update a Release PR updating `build.gradle.kts`, `.release-please-manifest.json`, and `CHANGELOG.md`.
2. **Draft Release Creation:** Merging the Release PR causes Release Please to create a **draft** GitHub Release targeting the exact release commit SHA.
3. **Immutable Dependency Gate:** If `needs-zenlib: true`, `release_manager.py validate-ref` rejects any floating `zenlib-ref` (`main`, `master`, `HEAD`, mutable branch names); production release builds require an immutable `vX.Y.Z` tag or 40-character commit SHA.
4. **Immutable Source Build & Validation:** `publish-artifacts` (explicitly connected via `needs: release-please`, overcoming the `GITHUB_TOKEN` workflow-trigger limit) checks out the draft's exact `target_commitish` SHA, runs `./gradlew clean check build`, validates the single universal JAR (`paper-plugin.yml`, exact version match, Java 21 bytecode classfile `65`, zero shaded Paper/ZenLib/test classes), and writes `<Plugin>-<Version>.jar.sha256`.
5. **Upload & Download-Back Verification:** Uploads both JAR and `.sha256` to the **draft** release, downloads both assets back from GitHub, and verifies byte-for-byte SHA-256 equality against the local build.
6. **Atomic GitHub Publication:** Only after download-back verification succeeds does `release_manager.py publish-github` transition the release from `draft: true` to `draft: false` (materializing the public GitHub Release and Git tag atomically).
7. **Modrinth Publication (Same Verified Bytes):** If `MODRINTH_ENABLED=true`, `release_manager.py publish-modrinth` uploads the exact same verified JAR bytes via the official Modrinth v2 API (never rebuilding independently).

---

## 3. Authentication Strategy for Release PR CI Checks

Pull requests opened by GitHub's default `GITHUB_TOKEN` do **not** trigger `on: pull_request` CI workflows, which would leave required status checks pending on Release Please PRs.

**Recommended Least-Privilege Solution — Dedicated Release Please GitHub App:**

1. Create a private GitHub App owned by `zenstudios-dev` (e.g., `zenstudios-release-bot`) with **only** two repository permissions:
   - `Contents`: Read and write
   - `Pull requests`: Read and write
2. Install the App on the `zenstudios-dev` repositories that use Release Please.
3. Configure at the organization (or repository) level:
   - Variable: `RELEASE_PLEASE_APP_ID` = `<App ID>`
   - Secret: `RELEASE_PLEASE_APP_PRIVATE_KEY` = `<PEM private key>`
4. When `RELEASE_PLEASE_APP_ID` is set, `reusable-release.yml` mints a short-lived scoped installation token via `actions/create-github-app-token` so Release Please PRs automatically trigger all required CI checks without needing a long-lived PAT or bypassing branch rulesets.
5. When `RELEASE_PLEASE_APP_ID` is unset, the workflow safely falls back to `GITHUB_TOKEN`.

---

## 4. Failure Scenarios & Recovery Runbook

Concurrency (`release-<repo>-<retry_tag|ref>`) prevents overlapping release runs. Every failure mode is recoverable via `Actions -> Release -> Run workflow` with `retry_tag` set to the release tag (e.g. `v1.0.0`):

| Failure Scenario | Resulting State | Recovery Procedure |
|---|---|---|
| Compilation, unit test, or JAR validation fails | Draft GitHub Release remains **unpublished** (`draft: true`); zero Modrinth upload. | Fix the issue on `main` (or delete the draft release to cut a new patch/release PR). Never manually publish a draft without verified assets. |
| Transient GitHub asset upload or download-back checksum check fails | Draft GitHub Release remains **unpublished** (`draft: true`). | Re-run **Release** workflow with `retry_tag=vX.Y.Z`. Stale partial draft assets with matching names are replaced cleanly before re-verifying and publishing. |
| Workflow interrupted mid-build or mid-upload | Draft remains `draft: true`. | Re-run **Release** workflow with `retry_tag=vX.Y.Z`. |
| Modrinth API failure after GitHub Release published | Public GitHub Release is intact and verified; Modrinth has no version yet. | Re-run **Release** workflow with `retry_tag=vX.Y.Z`. `release_manager.py` detects `draft: false`, **refuses to overwrite GitHub assets**, downloads the published GitHub JAR + `.sha256`, verifies its checksum, and retries Modrinth with those exact bytes. |
| Duplicate publication attempt on completed release | Already published on GitHub and Modrinth. | Re-running `retry_tag=vX.Y.Z` leaves GitHub assets untouched and skips Modrinth upload (`skipped_duplicate`) because `version_number` already exists. |

---

## 5. Reproducible Dependencies & Workflow Pinning

- **Local Development:** Sibling composite builds (`includeBuild("../ZenLib")`) continue working unchanged.
- **Foundation CI (`reusable-plugin-ci.yml`):** Checks out `zenstudios-dev/ZenLib` at `zenlib-ref` (`main` during Phase 0/1).
- **Production Releases (`reusable-release.yml`):** Dependent plugins **must** pin `zenlib-ref` to an immutable `ZenLib` release tag (`vX.Y.Z`) or 40-char commit SHA. Floating refs (`main`, `master`, `HEAD`) are rejected by `release_manager.py validate-ref`.
- **Reusable Workflow Pinning:** Once `zenstudios-dev/.github` tags or commits a verified release infrastructure revision, plugin repositories should pin `uses: zenstudios-dev/.github/.github/workflows/reusable-release.yml@<40-char-SHA>` for reproducible release builds.
- **Maven Hosting Evaluation (Approval Pending):** Maven Central (Sonatype Central Portal) remains the recommended long-term host for immutable `com.zenstudios:zenlib` API artifacts (with sources & Javadoc). No external account has been registered.

---

## 6. Repository Variables & Secrets Reference

| Name | Kind | Default | Purpose |
|---|---|---|---|
| `RELEASE_ENABLED` | Repo Variable | unset (`false`) | Must be `true` to activate Release Please & artifact publication. |
| `MODRINTH_ENABLED` | Repo Variable | unset (`false`) | Must be `true` to upload verified JARs to Modrinth. |
| `MODRINTH_PROJECT_ID` | Repo Variable | unset | Target Modrinth project ID. |
| `MODRINTH_ZENLIB_PROJECT_ID` | Org Variable | unset | Modrinth project ID of `ZenLib` for required dependency linking. |
| `RELEASE_PLEASE_APP_ID` | Org/Repo Variable | unset | Optional GitHub App ID so Release PRs trigger required CI checks. |
| `MODRINTH_TOKEN` | Org/Repo Secret | unset | Modrinth PAT scoped to `CREATE_VERSION`. |
| `RELEASE_PLEASE_APP_PRIVATE_KEY` | Org/Repo Secret | unset | Private key for the optional Release Please GitHub App. |
