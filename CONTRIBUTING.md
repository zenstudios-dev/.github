# Contributing to Zen Studios

Thank you for contributing to **Zen Studios**! These shared guidelines apply across all repositories under [`zenstudios-dev`](https://github.com/zenstudios-dev). Individual repositories may also include project-specific build or test instructions in their own `CONTRIBUTING.md`.

## Branching & Pull Request Workflow

1. Fork or branch from `main` using a descriptive branch name (e.g., `feat/vein-traversal`, `fix/reload-rollback`).
2. Keep pull requests focused on one logical change.
3. Follow [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/) for commit messages and PR titles (`feat:`, `fix:`, `perf:`, `refactor:`, `docs:`, `test:`, `build:`, `ci:`, `chore:`, with `!` or `BREAKING CHANGE:` for breaking API changes).
4. Ensure all local checks pass before opening a pull request (`./gradlew clean check build --no-daemon`).
5. Never push directly to `main` once branch protection is active; all changes merge via pull requests with passing CI checks.

## Engineering Standards

- **Java & Bytecode:** Target Java 21 bytecode (`--release 21`) with `-Xlint:all -Werror`.
- **Formatting:** Run `./gradlew spotlessApply` (Google Java Format + ktfmt) before committing.
- **ZenLib Boundaries:** Use `ZenLib` for shared infrastructure. Never shade `ZenLib` or `paper-api` into dependent plugin JARs.
- **Folia Safety:** Route entity state to entity schedulers, block/chunk work to region schedulers, global server state to the global scheduler, and blocking I/O asynchronously. Do not add `folia-supported: true` until Folia behavior is implemented and live-verified.
- **Honest Documentation:** Distinguish implemented functionality from planned functionality, and unit-tested behavior from live-server-verified compatibility.
