# Zen Studios — Release Management, CI/CD, and Dependency Infrastructure

This document describes the active GitHub Actions, Release Please, ZenLib publication, and Modrinth release infrastructure across the [`zenstudios-dev`](https://github.com/zenstudios-dev) organization.

---

## 1. Branching & Contribution Workflow

- **`main`** is the default branch for every repository.
- Feature work, bug fixes, and refactors are developed on topic branches and merged into `main` via pull requests.
- Commits and PR titles follow [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/):
  - `feat:` — minor version bump (or patch during `0.x` when configured)
  - `fix:`, `perf:` — patch version bump
  - `feat!:` or `BREAKING CHANGE:` — major version bump
  - `docs:`, `test:`, `refactor:`, `build:`, `ci:`, `chore:` — recorded per Release Please configuration without unnecessary version bumps.

---

## 2. Continuous Integration (`reusable-plugin-ci.yml`)

All newly standardized repositories invoke [`zenstudios-dev/.github/.github/workflows/reusable-plugin-ci.yml`](../.github/workflows/reusable-plugin-ci.yml) on pushes to `main`, pull requests targeting `main`, and manual `workflow_dispatch`:

1. **Gradle Wrapper Validation:** Runs `gradle/actions/wrapper-validation` (SHA-pinned) before executing any Gradle task.
2. **Build & Test Matrix (JDK 21 and JDK 25):**
   - Checks out the plugin repository (and `zenstudios-dev/ZenLib` into sibling `ZenLib/` when `needs-zenlib: true`).
   - Runs `./gradlew clean check build --no-daemon --console=plain -PbuildJava=<21|25>` (enforcing Spotless formatting, `-Xlint:all -Werror`, Java 21 bytecode `--release 21`, and JUnit 5 unit tests).
   - Verifies the built distributable JAR:
     - Contains `paper-plugin.yml` and omits legacy `plugin.yml`.
     - Contains zero shaded `org.bukkit` / `io.papermc` classes.
     - Contains zero shaded `com.zenstudios.zenlib` classes in dependent plugins and zero test fixtures in `ZenLib`.
     - Confirms every compiled plugin `.class` targets Java 21 bytecode (major version `65`).
   - Generates `<Plugin>-<Version>.jar.sha256` and uploads artifacts + JUnit reports.

`ZenRTP` and `ZenTPA` retain their specialized CI workflows (`verify_jar.py`, `verifyApiLinkage`, `api-matrix.py`) with least-privilege permissions, Gradle wrapper validation, and SHA-pinned actions.

### Separating Unit Tests from Live Server Verification

- Standard PR/push CI runs fast, deterministic JUnit 5 unit tests and JAR validation.
- Live Minecraft server verification (Paper 1.21, 1.21.11, 26.3, 26.4.1; Purpur 26.4.1; Folia 26.3) is executed via `ZenLib/scripts/runtime_verify.py` (and `ZenRTP`/`ZenTPA`'s matrix scripts) with explicit EULA acceptance and documented separately in each repository's verification docs.

---

## 3. Automated Release Management (`reusable-release.yml` + Release Please)

Every repository includes `release-please-config.json`, `.release-please-manifest.json`, and `.github/workflows/release.yml` calling [`reusable-release.yml`](../.github/workflows/reusable-release.yml).

### Safety Gate (Disabled by Default)

- Release automation is **disabled by default** on every repository until the repository variable `RELEASE_ENABLED` is explicitly set to `true` (`Settings -> Secrets and variables -> Actions -> Variables`).
- Unfinished foundation plugins will **never** open release PRs or publish public releases while `RELEASE_ENABLED` is unset or `false`.

### Release Approval & Connected Publishing Flow

1. When `RELEASE_ENABLED=true`, pushes to `main` run Release Please (`googleapis/release-please-action`, SHA-pinned).
2. Release Please analyzes Conventional Commits and opens or updates a **Release Pull Request** updating `build.gradle.kts` (`x-release-please-version`), `.release-please-manifest.json`, and `CHANGELOG.md`.
3. Merging the Release PR causes Release Please to create the Git tag (`vX.Y.Z`) and GitHub Release.
4. **Overcoming the `GITHUB_TOKEN` Trigger Restriction:** Events created with `GITHUB_TOKEN` do not trigger separate `on: release` workflows. Instead, `publish-artifacts` runs as an explicitly connected downstream job (`needs: release-please`) inside the same workflow whenever `needs.release-please.outputs.release_created == 'true'`.
5. `publish-artifacts` checks out the exact tag (`vX.Y.Z`), builds and tests on JDK 21, verifies the universal JAR and generates `<Plugin>-<Version>.jar.sha256`, attaches both files to the GitHub Release via `gh release upload --clobber`, and (if enabled) uploads the exact same JAR to Modrinth.

### Alpha, Beta, and Stable Versioning Strategy

- **Alpha (`0.1.0-alpha.1`, `1.0.0-alpha.1`):** Set `"prerelease": true` and `"prerelease-type": "alpha"` in `release-please-config.json` -> maps to Modrinth `alpha` channel.
- **Beta (`1.0.0-beta.1`):** Set `"prerelease-type": "beta"` -> maps to Modrinth `beta` channel.
- **Stable (`1.0.0`):** Set `"prerelease": false` -> maps to Modrinth `release` channel and marks version as featured.

### Recovering from Partial Publication Failures

If GitHub Release upload or Modrinth upload fails after the tag/release was created:

1. Fix the transient issue (e.g., update `MODRINTH_TOKEN` or fix network/config).
2. Trigger the repository's **Release** workflow manually via `Actions -> Release -> Run workflow` with `retry_tag` set to the existing tag (e.g. `v1.0.0`).
3. The workflow skips Release Please, checks out `v1.0.0`, rebuilds and verifies the JAR, replaces assets idempotently (`gh release upload --clobber`), and skips Modrinth upload if that `version_number` already exists on Modrinth.

---

## 4. Universal Artifact Naming Standards

- Standard distributable filename: `<PluginName>-<Version>.jar` (e.g. `ZenLib-1.0.0.jar`, `ZenVeinMine-1.0.0.jar`) alongside `<PluginName>-<Version>.jar.sha256`.
- Development artifacts (`-plain.jar`, `-sources.jar`, `-javadoc.jar`) are never attached as primary server plugin downloads.
- One universal Java 21 bytecode JAR is built and associated with all verified Minecraft versions rather than producing duplicate per-version JARs.

---

## 5. ZenLib Dependency & Maven Publication Strategy

- **Local Development:** Preserves Gradle composite builds (`includeBuild("../ZenLib")`) with `-PzenLibDir=...` override and `publishToMavenLocal` fallback.
- **Foundation-Stage CI:** Dependent plugins check out `zenstudios-dev/ZenLib` at a pinned `zenlib-ref` (`main` during Phase 0/1, pinned release tag such as `v1.0.0` for stable plugin releases).
- **Evaluated Maven Hosting Options for Immutable `com.zenstudios:zenlib` API Artifacts (Approval Required Before Enabling):**
  1. **Maven Central (Sonatype Central Portal) — Recommended for Public Ecosystem:** Zero authentication required for downstream developers/CI, immutable releases, GPG-signed with sources & Javadoc JARs. Requires verifying domain ownership (`zenstudios.dev` or `io.github.zenstudios-dev`) and creating a Central Portal account.
  2. **Self-Hosted Reposilite (e.g., `repo.zenstudios.dev`) — Good Alternative:** Full control over snapshots and releases without auth for readers, requires hosting/maintenance.
  3. **GitHub Packages (`maven.pkg.github.com/zenstudios-dev/ZenLib`) — Secondary Option:** Integrated with `GITHUB_TOKEN` in CI, but requires GitHub authentication even for public reads (less ergonomic for third-party contributors).

---

## 6. Modrinth Release Automation

The reusable release workflow uploads the exact SHA-256-verified JAR to Modrinth via the official Modrinth v2 API (`POST /v2/version`) when all three conditions hold:

1. Repository variable `RELEASE_ENABLED` = `true`
2. Repository variable `MODRINTH_ENABLED` = `true` and `MODRINTH_PROJECT_ID` = `<your-modrinth-project-id>`
3. Secret `MODRINTH_TOKEN` is configured (organization or repository Actions secret with `CREATE_VERSION` scope)

Optional variable `MODRINTH_ZENLIB_PROJECT_ID` (can be set once at the organization level) automatically attaches `ZenLib` as a `required` Modrinth dependency for every dependent plugin.

---

## 7. Required Repository / Organization Settings & Secrets

### Secrets (Never Commit Values)

- `MODRINTH_TOKEN` — Modrinth personal access token scoped to version publishing (only required when `MODRINTH_ENABLED=true`).
- *(Default `GITHUB_TOKEN` is used for Release Please and GitHub Release uploads; enable "Allow GitHub Actions to create and approve pull requests" in Organization/Repository `Settings -> Actions -> General` so Release Please can open Release PRs.)*

### Repository Variables

| Variable | Default | Purpose |
|---|---|---|
| `RELEASE_ENABLED` | unset (`false`) | Set to `true` when a plugin is ready for Release Please PRs and releases. |
| `MODRINTH_ENABLED` | unset (`false`) | Set to `true` to enable Modrinth uploads on release. |
| `MODRINTH_PROJECT_ID` | unset | Target Modrinth project ID for this repository. |
| `MODRINTH_ZENLIB_PROJECT_ID` | unset (org-level) | Modrinth project ID of `ZenLib` for automatic required dependency linking. |
