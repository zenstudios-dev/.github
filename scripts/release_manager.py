#!/usr/bin/env python3
"""Atomic, idempotent release manager for Zen Studios plugins.

Handles:
- Immutable ZenLib reference validation (rejects floating branches such as main/master/HEAD)
- Universal plugin JAR validation (metadata, version, Java 21 bytecode, dependency boundaries)
- Draft GitHub Release resolution, upload, download-back SHA-256 verification, and atomic publish
- Safe recovery when GitHub Release is already published (never overwrites published assets;
  downloads verified published bytes for Modrinth retry)
- Idempotent Modrinth v2 API publication using identical verified artifact bytes
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile

IMMUTABLE_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
IMMUTABLE_TAG_RE = re.compile(
    r"^v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def detect_channel(version: str) -> str:
    if "-alpha" in version:
        return "alpha"
    if "-beta" in version or "-rc" in version:
        return "beta"
    return "release"


def validate_immutable_ref(ref: str) -> str:
    cleaned = (ref or "").strip()
    if not cleaned:
        raise ValueError("zenlib-ref must not be empty for release builds")
    if cleaned.lower() in {"main", "master", "head", "develop", "dev"}:
        raise ValueError(
            f"Floating ref '{cleaned}' is forbidden for production release builds; "
            "pin zenlib-ref to an immutable release tag (vX.Y.Z) or 40-character commit SHA."
        )
    if not (IMMUTABLE_SHA_RE.match(cleaned) or IMMUTABLE_TAG_RE.match(cleaned)):
        raise ValueError(
            f"Invalid zenlib-ref '{cleaned}': must be an immutable SemVer tag (vX.Y.Z) "
            "or a full 40-character lowercase commit SHA."
        )
    return cleaned


def verify_plugin_jar(
    libs_dir: Path,
    plugin_name: str,
    needs_zenlib: bool,
    expected_version: str | None = None,
) -> tuple[Path, Path, str]:
    jars = [
        p
        for p in sorted(libs_dir.glob(f"{plugin_name}-*.jar"))
        if not p.name.endswith(("-sources.jar", "-javadoc.jar", "-plain.jar"))
    ]
    if len(jars) != 1:
        raise ValueError(f"Expected exactly 1 distributable JAR in {libs_dir}, found: {jars}")
    jar = jars[0]

    with zipfile.ZipFile(jar) as zf:
        names = zf.namelist()
        if "paper-plugin.yml" not in names:
            raise ValueError(f"{jar.name}: missing paper-plugin.yml")
        if "plugin.yml" in names:
            raise ValueError(f"{jar.name}: legacy plugin.yml must not be packaged")
        if any(n.startswith(("org/bukkit/", "io/papermc/")) for n in names):
            raise ValueError(f"{jar.name}: Paper/Bukkit API classes must not be shaded")
        if any(n.startswith("com/zenstudios/zenlib/verify/") for n in names):
            raise ValueError(f"{jar.name}: serverTest verification classes leaked into release JAR")

        meta = zf.read("paper-plugin.yml").decode("utf-8")
        if 'api-version: "1.21"' not in meta and "api-version: '1.21'" not in meta:
            raise ValueError(f"{jar.name}: unexpected api-version in paper-plugin.yml")

        if expected_version:
            ver_match = re.search(r'(?m)^version:\s*["\']?([^"\'\r\n]+)["\']?\s*$', meta)
            actual_version = ver_match.group(1).strip() if ver_match else ""
            if actual_version != expected_version and actual_version != f"v{expected_version}":
                raise ValueError(
                    f"{jar.name}: paper-plugin.yml version '{actual_version}' does not match "
                    f"expected release version '{expected_version}'"
                )

        if needs_zenlib:
            if not ("ZenLib:" in meta and "required: true" in meta and "join-classpath: true" in meta):
                raise ValueError(
                    f"{jar.name}: missing required ZenLib dependency with join-classpath: true"
                )
            if any(n.startswith("com/zenstudios/zenlib/") for n in names):
                raise ValueError(f"{jar.name}: ZenLib must not be shaded into dependent plugins")

        own_classes = [
            n
            for n in names
            if n.endswith(".class")
            and (n.startswith("com/zenstudios/") or n.startswith("me/maybeizen/"))
        ]
        if not own_classes:
            raise ValueError(f"{jar.name}: no compiled plugin classes found")
        for cls in own_classes:
            header = zf.read(cls)
            major = struct.unpack(">H", header[6:8])[0]
            if major != 65:
                raise ValueError(
                    f"{jar.name}: {cls} targets classfile major {major}, expected 65 (Java 21)"
                )

    digest = sha256_file(jar)
    sha_file = jar.with_suffix(".jar.sha256")
    sha_file.write_text(f"{digest}  {jar.name}\n", encoding="utf-8")
    return jar, sha_file, digest


class GitHubReleaseClient:
    def __init__(
        self,
        repo: str,
        token: str,
        api_base: str = "https://api.github.com",
        upload_base: str = "https://uploads.github.com",
    ):
        self.repo = repo
        self.token = token
        self.api_base = api_base.rstrip("/")
        self.upload_base = upload_base.rstrip("/")

    def _request(
        self,
        method: str,
        url: str,
        *,
        data: bytes | None = None,
        content_type: str | None = None,
        accept: str = "application/vnd.github+json",
    ) -> bytes:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": accept,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "zenstudios-release-manager/1.0",
        }
        if content_type:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.read()

    def _json(self, method: str, path: str, body: dict | None = None) -> dict | list:
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        raw = self._request(
            method,
            f"{self.api_base}{path}",
            data=payload,
            content_type="application/json" if payload is not None else None,
        )
        return json.loads(raw.decode("utf-8")) if raw else {}

    def find_release(self, *, release_id: str | None = None, tag_name: str | None = None) -> dict:
        if release_id:
            return self._json("GET", f"/repos/{self.repo}/releases/{release_id}")
        if not tag_name:
            raise ValueError("Either release_id or tag_name is required")
        releases = self._json("GET", f"/repos/{self.repo}/releases?per_page=100")
        for rel in releases:
            if rel.get("tag_name") == tag_name:
                return rel
        raise LookupError(f"GitHub release not found for tag '{tag_name}' in {self.repo}")

    def delete_asset(self, asset_id: int) -> None:
        self._request("DELETE", f"{self.api_base}/repos/{self.repo}/releases/assets/{asset_id}")

    def upload_asset(self, release_id: int, file_path: Path, content_type: str) -> dict:
        name = urllib.parse.quote(file_path.name)
        url = f"{self.upload_base}/repos/{self.repo}/releases/{release_id}/assets?name={name}"
        raw = self._request("POST", url, data=file_path.read_bytes(), content_type=content_type)
        return json.loads(raw.decode("utf-8"))

    def download_asset(self, asset_id: int) -> bytes:
        url = f"{self.api_base}/repos/{self.repo}/releases/assets/{asset_id}"
        return self._request("GET", url, accept="application/octet-stream")

    def publish_draft(self, release_id: int, prerelease: bool) -> dict:
        return self._json(
            "PATCH",
            f"/repos/{self.repo}/releases/{release_id}",
            {"draft": False, "prerelease": prerelease},
        )


def publish_github_atomic(
    client: GitHubReleaseClient,
    release_id: str | None,
    tag_name: str | None,
    jar_path: Path | None,
    sha_path: Path | None,
    expected_sha256: str | None,
    recovery_dir: Path,
    prerelease: bool,
) -> dict:
    """Atomically uploads, verifies, and publishes a draft GitHub Release.

    If the release is ALREADY published (draft == False), this function NEVER overwrites
    its assets; instead it downloads the published JAR and .sha256 assets, verifies their
    checksum, and returns the verified published JAR path for downstream Modrinth recovery.
    """
    release = client.find_release(release_id=release_id, tag_name=tag_name)
    rid = int(release["id"])
    assets = release.get("assets", [])

    if not release.get("draft", False):
        jar_assets = [a for a in assets if a["name"].endswith(".jar")]
        sha_assets = [a for a in assets if a["name"].endswith(".jar.sha256")]
        if len(jar_assets) != 1 or len(sha_assets) != 1:
            raise RuntimeError(
                f"Published release {release.get('tag_name')} has unexpected assets: "
                f"{[a['name'] for a in assets]}"
            )
        recovery_dir.mkdir(parents=True, exist_ok=True)
        jar_bytes = client.download_asset(int(jar_assets[0]["id"]))
        sha_text = client.download_asset(int(sha_assets[0]["id"])).decode("utf-8").strip()
        published_digest = sha_text.split()[0]
        actual_digest = sha256_bytes(jar_bytes)
        if actual_digest != published_digest:
            raise RuntimeError(
                f"Published GitHub asset checksum mismatch: {actual_digest} != {published_digest}"
            )
        out_jar = recovery_dir / jar_assets[0]["name"]
        out_jar.write_bytes(jar_bytes)
        return {
            "release_id": rid,
            "already_published": True,
            "jar_path": str(out_jar.resolve()),
            "jar_name": out_jar.name,
            "sha256": actual_digest,
            "body": release.get("body") or "",
        }

    # Draft release path: require freshly built & validated local artifacts.
    if not jar_path or not sha_path or not expected_sha256:
        raise ValueError("Draft release publication requires jar_path, sha_path, and expected_sha256")

    # Remove any partial assets with the same names from an earlier failed draft upload.
    target_names = {jar_path.name, sha_path.name}
    for existing in assets:
        if existing["name"] in target_names:
            client.delete_asset(int(existing["id"]))

    uploaded_jar = client.upload_asset(rid, jar_path, "application/java-archive")
    uploaded_sha = client.upload_asset(rid, sha_path, "text/plain")

    # Download uploaded assets back from GitHub and verify byte-for-byte SHA-256 before publishing!
    remote_jar_bytes = client.download_asset(int(uploaded_jar["id"]))
    remote_sha_text = client.download_asset(int(uploaded_sha["id"])).decode("utf-8").strip()
    remote_jar_digest = sha256_bytes(remote_jar_bytes)
    remote_declared_digest = remote_sha_text.split()[0] if remote_sha_text else ""

    if remote_jar_digest != expected_sha256 or remote_declared_digest != expected_sha256:
        raise RuntimeError(
            "Uploaded draft asset verification failed; keeping release as draft. "
            f"local={expected_sha256}, remote_jar={remote_jar_digest}, remote_sha={remote_declared_digest}"
        )

    published = client.publish_draft(rid, prerelease=prerelease)
    if published.get("draft", True):
        raise RuntimeError(f"Failed to transition release {rid} out of draft state")

    return {
        "release_id": rid,
        "already_published": False,
        "jar_path": str(jar_path.resolve()),
        "jar_name": jar_path.name,
        "sha256": expected_sha256,
        "body": published.get("body") or release.get("body") or "",
    }


def publish_modrinth_idempotent(
    *,
    api_base: str,
    token: str,
    project_id: str,
    plugin_name: str,
    version: str,
    channel: str,
    changelog: str,
    game_versions: list[str],
    loaders: list[str],
    jar_path: Path,
    needs_zenlib: bool,
    zenlib_project_id: str = "",
) -> dict:
    base = api_base.rstrip("/")
    list_req = urllib.request.Request(
        f"{base}/v2/project/{project_id}/version",
        headers={"Authorization": token, "User-Agent": f"zenstudios-dev/{plugin_name}"},
    )
    with urllib.request.urlopen(list_req, timeout=30) as resp:
        existing = json.loads(resp.read().decode("utf-8"))

    for entry in existing:
        if entry.get("version_number") == version:
            return {"status": "skipped_duplicate", "version_id": entry.get("id", "")}

    deps = []
    if needs_zenlib and zenlib_project_id.strip():
        deps.append({"project_id": zenlib_project_id.strip(), "dependency_type": "required"})

    metadata = {
        "name": f"{plugin_name} {version}",
        "version_number": version,
        "changelog": changelog or f"Release {version}",
        "dependencies": deps,
        "game_versions": game_versions,
        "version_type": channel,
        "loaders": loaders,
        "featured": channel == "release",
        "project_id": project_id,
        "file_parts": ["primary_jar"],
        "primary_file": "primary_jar",
    }

    jar_bytes = jar_path.read_bytes()
    boundary = f"----ZenStudios{uuid.uuid4().hex}"
    body = b"".join(
        [
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="data"\r\n'
                f"Content-Type: application/json\r\n\r\n"
                f"{json.dumps(metadata)}\r\n"
            ).encode("utf-8"),
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="primary_jar"; filename="{jar_path.name}"\r\n'
                f"Content-Type: application/java-archive\r\n\r\n"
            ).encode("utf-8"),
            jar_bytes,
            f"\r\n--{boundary}--\r\n".encode("utf-8"),
        ]
    )

    upload_req = urllib.request.Request(
        f"{base}/v2/version",
        data=body,
        method="POST",
        headers={
            "Authorization": token,
            "User-Agent": f"zenstudios-dev/{plugin_name}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
    )
    with urllib.request.urlopen(upload_req, timeout=120) as resp:
        created = json.loads(resp.read().decode("utf-8"))
        return {
            "status": "published",
            "version_id": created.get("id", ""),
            "sha256": sha256_bytes(jar_bytes),
        }


def write_github_output(values: dict[str, str]) -> None:
    out_file = os.environ.get("GITHUB_OUTPUT")
    if not out_file:
        return
    with open(out_file, "a", encoding="utf-8") as fh:
        for key, value in values.items():
            if "\n" in str(value):
                delim = f"EOF_{uuid.uuid4().hex}"
                fh.write(f"{key}<<{delim}\n{value}\n{delim}\n")
            else:
                fh.write(f"{key}={value}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ref = sub.add_parser("validate-ref")
    p_ref.add_argument("--ref", required=True)

    p_jar = sub.add_parser("verify-jar")
    p_jar.add_argument("--libs-dir", type=Path, required=True)
    p_jar.add_argument("--plugin-name", required=True)
    p_jar.add_argument("--needs-zenlib", required=True)
    p_jar.add_argument("--expected-version", default="")

    p_res = sub.add_parser("resolve-release")
    p_res.add_argument("--repo", required=True)
    p_res.add_argument("--release-id", default="")
    p_res.add_argument("--tag-name", default="")

    p_gh = sub.add_parser("publish-github")
    p_gh.add_argument("--repo", required=True)
    p_gh.add_argument("--release-id", default="")
    p_gh.add_argument("--tag-name", default="")
    p_gh.add_argument("--jar-path", default="")
    p_gh.add_argument("--sha-path", default="")
    p_gh.add_argument("--expected-sha256", default="")
    p_gh.add_argument("--recovery-dir", type=Path, default=Path("build/recovery"))
    p_gh.add_argument("--channel", required=True)

    p_mr = sub.add_parser("publish-modrinth")
    p_mr.add_argument("--project-id", required=True)
    p_mr.add_argument("--plugin-name", required=True)
    p_mr.add_argument("--version", required=True)
    p_mr.add_argument("--channel", required=True)
    p_mr.add_argument("--game-versions", required=True)
    p_mr.add_argument("--loaders", required=True)
    p_mr.add_argument("--jar-path", type=Path, required=True)
    p_mr.add_argument("--needs-zenlib", required=True)
    p_mr.add_argument("--zenlib-project-id", default="")

    args = parser.parse_args(argv)

    if args.cmd == "validate-ref":
        validated = validate_immutable_ref(args.ref)
        print(f"Immutable zenlib-ref verified: {validated}")
        return 0

    if args.cmd == "verify-jar":
        jar, sha_file, digest = verify_plugin_jar(
            args.libs_dir,
            args.plugin_name,
            args.needs_zenlib.lower() == "true",
            args.expected_version or None,
        )
        write_github_output(
            {
                "jar_path": str(jar.resolve()),
                "sha_path": str(sha_file.resolve()),
                "jar_name": jar.name,
                "sha256": digest,
            }
        )
        print(f"Verified {jar.name} (sha256={digest})")
        return 0

    if args.cmd == "resolve-release":
        token = os.environ["GH_TOKEN"]
        client = GitHubReleaseClient(
            args.repo,
            token,
            api_base=os.environ.get("GITHUB_API_URL", "https://api.github.com"),
        )
        rel = client.find_release(
            release_id=args.release_id or None, tag_name=args.tag_name or None
        )
        tag = rel["tag_name"]
        version = tag[1:] if tag.startswith("v") else tag
        channel = detect_channel(version)
        is_draft = bool(rel.get("draft", False))
        commitish = rel.get("target_commitish") or tag
        write_github_output(
            {
                "release_id": str(rel["id"]),
                "tag_name": tag,
                "version": version,
                "channel": channel,
                "is_draft": "true" if is_draft else "false",
                "target_commitish": commitish,
                "body": rel.get("body") or "",
            }
        )
        print(
            f"Resolved release id={rel['id']} tag={tag} draft={is_draft} "
            f"commitish={commitish} channel={channel}"
        )
        return 0

    if args.cmd == "publish-github":
        token = os.environ["GH_TOKEN"]
        client = GitHubReleaseClient(
            args.repo,
            token,
            api_base=os.environ.get("GITHUB_API_URL", "https://api.github.com"),
        )
        res = publish_github_atomic(
            client=client,
            release_id=args.release_id or None,
            tag_name=args.tag_name or None,
            jar_path=Path(args.jar_path) if args.jar_path else None,
            sha_path=Path(args.sha_path) if args.sha_path else None,
            expected_sha256=args.expected_sha256 or None,
            recovery_dir=args.recovery_dir,
            prerelease=args.channel != "release",
        )
        write_github_output(
            {
                "jar_path": res["jar_path"],
                "jar_name": res["jar_name"],
                "sha256": res["sha256"],
                "already_published": "true" if res["already_published"] else "false",
                "body": res["body"],
            }
        )
        print(json.dumps({k: v for k, v in res.items() if k != "body"}))
        return 0

    if args.cmd == "publish-modrinth":
        token = os.environ.get("MODRINTH_TOKEN", "").strip()
        if not token:
            print("MODRINTH_TOKEN secret is not configured; skipping Modrinth publication.")
            return 0
        res = publish_modrinth_idempotent(
            api_base=os.environ.get("MODRINTH_API_URL", "https://api.modrinth.com"),
            token=token,
            project_id=args.project_id,
            plugin_name=args.plugin_name,
            version=args.version,
            channel=args.channel,
            changelog=os.environ.get("RELEASE_BODY", ""),
            game_versions=json.loads(args.game_versions),
            loaders=json.loads(args.loaders),
            jar_path=args.jar_path,
            needs_zenlib=args.needs_zenlib.lower() == "true",
            zenlib_project_id=args.zenlib_project_id,
        )
        print(json.dumps(res))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
