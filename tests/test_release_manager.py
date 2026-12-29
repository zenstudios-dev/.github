"""Isolated integration and unit tests for scripts/release_manager.py.

Exercises draft release atomicity, JAR integrity rejections, immutable ZenLib ref enforcement,
upload failure recovery, published-release non-overwrite protection, and Modrinth idempotency
against local loopback mock HTTP servers (zero public GitHub or Modrinth calls).
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import struct
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import release_manager as rm  # noqa: E402


def make_plugin_jar(
    directory: Path,
    filename: str,
    paper_yml: str,
    *,
    class_major: int = 65,
    extra_entries: dict[str, bytes] | None = None,
) -> Path:
    jar_path = directory / filename
    class_bytes = struct.pack(">IHH", 0xCAFEBABE, 0, class_major) + b"\x00\x00"
    with zipfile.ZipFile(jar_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("paper-plugin.yml", paper_yml)
        zf.writestr("com/zenstudios/demo/DemoPlugin.class", class_bytes)
        if extra_entries:
            for name, payload in extra_entries.items():
                zf.writestr(name, payload)
    return jar_path


class MockState:
    def __init__(self) -> None:
        self.releases: dict[int, dict] = {}
        self.assets: dict[int, tuple[str, bytes]] = {}
        self.next_asset_id = 100
        self.fail_next_upload = False
        self.corrupt_next_download = False
        self.fail_modrinth = False
        self.modrinth_versions: list[dict] = []
        self.modrinth_uploads: list[bytes] = []


def start_mock_server(state: MockState) -> tuple[HTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            pass

        def _send_json(self, code: int, payload: object) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path.endswith("/releases"):
                self._send_json(200, list(state.releases.values()))
                return
            if "/releases/assets/" in path:
                aid = int(path.rsplit("/", 1)[1])
                _, data = state.assets[aid]
                if state.corrupt_next_download:
                    state.corrupt_next_download = False
                    data = data + b"CORRUPTED"
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if "/releases/" in path:
                rid = int(path.rsplit("/", 1)[1])
                self._send_json(200, state.releases[rid])
                return
            if path.endswith("/version"):
                self._send_json(200, state.modrinth_versions)
                return
            self.send_response(404)
            self.end_headers()

        def do_DELETE(self):
            aid = int(self.path.rsplit("/", 1)[1])
            state.assets.pop(aid, None)
            for rel in state.releases.values():
                rel["assets"] = [a for a in rel["assets"] if a["id"] != aid]
            self.send_response(204)
            self.end_headers()

        def do_POST(self):
            parsed = urllib.parse.urlparse(self.path)
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)

            if "/assets" in parsed.path:
                if state.fail_next_upload:
                    state.fail_next_upload = False
                    self._send_json(502, {"message": "transient upload error"})
                    return
                rid = int(parsed.path.split("/releases/")[1].split("/")[0])
                name = urllib.parse.parse_qs(parsed.query)["name"][0]
                aid = state.next_asset_id
                state.next_asset_id += 1
                state.assets[aid] = (name, body)
                asset_obj = {"id": aid, "name": name, "size": len(body)}
                state.releases[rid]["assets"].append(asset_obj)
                self._send_json(201, asset_obj)
                return

            if parsed.path.endswith("/v2/version"):
                if state.fail_modrinth:
                    self._send_json(503, {"error": "modrinth unavailable"})
                    return
                # Extract metadata JSON and JAR bytes from multipart body.
                ct = self.headers.get("Content-Type", "")
                boundary = ct.split("boundary=")[1].encode("utf-8")
                parts = body.split(b"--" + boundary)
                meta = None
                jar_bytes = None
                for part in parts:
                    if b'name="data"' in part:
                        meta = json.loads(part.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n", 1)[0])
                    elif b'name="primary_jar"' in part:
                        jar_bytes = part.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n", 1)[0]
                assert meta is not None and jar_bytes is not None
                vid = f"mr-{len(state.modrinth_versions) + 1}"
                state.modrinth_versions.append(
                    {"id": vid, "version_number": meta["version_number"]}
                )
                state.modrinth_uploads.append(jar_bytes)
                self._send_json(200, {"id": vid})
                return

            self.send_response(404)
            self.end_headers()

        def do_PATCH(self):
            rid = int(self.path.rsplit("/", 1)[1])
            length = int(self.headers.get("Content-Length", "0"))
            patch = json.loads(self.rfile.read(length).decode("utf-8"))
            state.releases[rid].update(patch)
            self._send_json(200, state.releases[rid])

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


class ReleaseManagerTests(unittest.TestCase):
    def test_validate_immutable_ref_rejects_floating_branches(self):
        for bad in ("main", "master", "HEAD", "develop", "feature/foo", ""):
            with self.assertRaises(ValueError):
                rm.validate_immutable_ref(bad)
        self.assertEqual("v1.0.0", rm.validate_immutable_ref("v1.0.0"))
        self.assertEqual("v0.2.0-alpha.1", rm.validate_immutable_ref("v0.2.0-alpha.1"))
        sha = "50a2181234567890abcdef1234567890abcdef12"
        self.assertEqual(sha, rm.validate_immutable_ref(sha))

    def test_verify_jar_enforces_integrity_and_boundaries(self):
        valid_yml = (
            'name: Demo\nversion: "1.0.0"\napi-version: "1.21"\n'
            "dependencies:\n  server:\n    ZenLib:\n      required: true\n      join-classpath: true\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            libs = Path(tmp)
            jar, sha_file, digest = rm.verify_plugin_jar(
                libs_dir=make_plugin_jar(libs, "Demo-1.0.0.jar", valid_yml).parent,
                plugin_name="Demo",
                needs_zenlib=True,
                expected_version="1.0.0",
            )
            self.assertTrue(sha_file.is_file())
            self.assertEqual(digest, rm.sha256_file(jar))

        # Reject shaded ZenLib
        with tempfile.TemporaryDirectory() as tmp:
            libs = Path(tmp)
            make_plugin_jar(
                libs,
                "Demo-1.0.0.jar",
                valid_yml,
                extra_entries={"com/zenstudios/zenlib/api/ZenLibApi.class": b"bad"},
            )
            with self.assertRaisesRegex(ValueError, "ZenLib must not be shaded"):
                rm.verify_plugin_jar(libs, "Demo", needs_zenlib=True, expected_version="1.0.0")

        # Reject shaded Paper API
        with tempfile.TemporaryDirectory() as tmp:
            libs = Path(tmp)
            make_plugin_jar(
                libs,
                "Demo-1.0.0.jar",
                valid_yml,
                extra_entries={"io/papermc/paper/Fake.class": b"bad"},
            )
            with self.assertRaisesRegex(ValueError, "Paper/Bukkit API"):
                rm.verify_plugin_jar(libs, "Demo", needs_zenlib=True, expected_version="1.0.0")

        # Reject version mismatch
        with tempfile.TemporaryDirectory() as tmp:
            libs = Path(tmp)
            make_plugin_jar(libs, "Demo-1.0.0.jar", valid_yml)
            with self.assertRaisesRegex(ValueError, "does not match expected release version"):
                rm.verify_plugin_jar(libs, "Demo", needs_zenlib=True, expected_version="2.0.0")

        # Reject non-Java-21 bytecode
        with tempfile.TemporaryDirectory() as tmp:
            libs = Path(tmp)
            make_plugin_jar(libs, "Demo-1.0.0.jar", valid_yml, class_major=69)
            with self.assertRaisesRegex(ValueError, "expected 65"):
                rm.verify_plugin_jar(libs, "Demo", needs_zenlib=True, expected_version="1.0.0")

    def test_atomic_draft_publish_and_checksum_parity_with_modrinth(self):
        state = MockState()
        state.releases[1] = {
            "id": 1,
            "tag_name": "v1.0.0",
            "target_commitish": "a" * 40,
            "draft": True,
            "prerelease": False,
            "body": "Release notes",
            "assets": [],
        }
        server, base_url = start_mock_server(state)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                libs = Path(tmp)
                yml = 'name: ZenLib\nversion: "1.0.0"\napi-version: "1.21"\n'
                make_plugin_jar(libs, "ZenLib-1.0.0.jar", yml)
                jar, sha_file, digest = rm.verify_plugin_jar(libs, "ZenLib", False, "1.0.0")

                client = rm.GitHubReleaseClient("zenstudios-dev/ZenLib", "tok", base_url, base_url)
                gh_res = rm.publish_github_atomic(
                    client, "1", "v1.0.0", jar, sha_file, digest, libs / "rec", prerelease=False
                )
                self.assertFalse(state.releases[1]["draft"])
                self.assertFalse(gh_res["already_published"])

                mr_res = rm.publish_modrinth_idempotent(
                    api_base=base_url,
                    token="mr-tok",
                    project_id="proj123",
                    plugin_name="ZenLib",
                    version="1.0.0",
                    channel="release",
                    changelog=gh_res["body"],
                    game_versions=["1.21", "26.4.1"],
                    loaders=["paper", "purpur", "folia"],
                    jar_path=Path(gh_res["jar_path"]),
                    needs_zenlib=False,
                )
                self.assertEqual("published", mr_res["status"])
                # Identical bytes published to GitHub and Modrinth!
                self.assertEqual(digest, mr_res["sha256"])
                self.assertEqual(jar.read_bytes(), state.modrinth_uploads[0])

                # Duplicate retry is idempotent: never overwrites GitHub, skips Modrinth duplicate.
                gh_retry = rm.publish_github_atomic(
                    client, None, "v1.0.0", None, None, None, libs / "rec2", prerelease=False
                )
                self.assertTrue(gh_retry["already_published"])
                self.assertEqual(digest, gh_retry["sha256"])

                mr_retry = rm.publish_modrinth_idempotent(
                    api_base=base_url,
                    token="mr-tok",
                    project_id="proj123",
                    plugin_name="ZenLib",
                    version="1.0.0",
                    channel="release",
                    changelog=gh_retry["body"],
                    game_versions=["1.21", "26.4.1"],
                    loaders=["paper", "purpur", "folia"],
                    jar_path=Path(gh_retry["jar_path"]),
                    needs_zenlib=False,
                )
                self.assertEqual("skipped_duplicate", mr_retry["status"])
                self.assertEqual(1, len(state.modrinth_versions))
        finally:
            server.shutdown()
            server.server_close()

    def test_upload_or_verification_failure_keeps_draft_unpublished_and_recoverable(self):
        state = MockState()
        state.releases[2] = {
            "id": 2,
            "tag_name": "v1.0.0-alpha.1",
            "target_commitish": "b" * 40,
            "draft": True,
            "prerelease": True,
            "body": "Alpha notes",
            "assets": [],
        }
        server, base_url = start_mock_server(state)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                libs = Path(tmp)
                yml = 'name: ZenLib\nversion: "1.0.0-alpha.1"\napi-version: "1.21"\n'
                make_plugin_jar(libs, "ZenLib-1.0.0-alpha.1.jar", yml)
                jar, sha_file, digest = rm.verify_plugin_jar(libs, "ZenLib", False, "1.0.0-alpha.1")
                client = rm.GitHubReleaseClient("zenstudios-dev/ZenLib", "tok", base_url, base_url)

                # 1. Transient upload failure preserves draft.
                state.fail_next_upload = True
                with self.assertRaises(urllib.error.HTTPError):
                    rm.publish_github_atomic(
                        client, "2", "v1.0.0-alpha.1", jar, sha_file, digest, libs / "rec", True
                    )
                self.assertTrue(state.releases[2]["draft"])

                # 2. Corrupted download verification preserves draft.
                state.corrupt_next_download = True
                with self.assertRaisesRegex(RuntimeError, "keeping release as draft"):
                    rm.publish_github_atomic(
                        client, "2", "v1.0.0-alpha.1", jar, sha_file, digest, libs / "rec", True
                    )
                self.assertTrue(state.releases[2]["draft"])

                # 3. Retry succeeds cleanly and publishes draft.
                res = rm.publish_github_atomic(
                    client, None, "v1.0.0-alpha.1", jar, sha_file, digest, libs / "rec", True
                )
                self.assertFalse(state.releases[2]["draft"])
                self.assertEqual(digest, res["sha256"])
        finally:
            server.shutdown()
            server.server_close()

    def test_modrinth_failure_recovery_reuses_published_github_bytes_without_overwrite(self):
        state = MockState()
        state.releases[3] = {
            "id": 3,
            "tag_name": "v1.1.0",
            "target_commitish": "c" * 40,
            "draft": True,
            "prerelease": False,
            "body": "v1.1.0 notes",
            "assets": [],
        }
        server, base_url = start_mock_server(state)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                libs = Path(tmp)
                yml = 'name: ZenLib\nversion: "1.1.0"\napi-version: "1.21"\n'
                make_plugin_jar(libs, "ZenLib-1.1.0.jar", yml)
                jar, sha_file, digest = rm.verify_plugin_jar(libs, "ZenLib", False, "1.1.0")
                client = rm.GitHubReleaseClient("zenstudios-dev/ZenLib", "tok", base_url, base_url)

                # GitHub succeeds, Modrinth fails.
                gh_res = rm.publish_github_atomic(
                    client, "3", "v1.1.0", jar, sha_file, digest, libs / "rec", False
                )
                self.assertFalse(state.releases[3]["draft"])
                original_asset_ids = [a["id"] for a in state.releases[3]["assets"]]

                state.fail_modrinth = True
                with self.assertRaises(urllib.error.HTTPError):
                    rm.publish_modrinth_idempotent(
                        api_base=base_url,
                        token="mr-tok",
                        project_id="proj123",
                        plugin_name="ZenLib",
                        version="1.1.0",
                        channel="release",
                        changelog=gh_res["body"],
                        game_versions=["1.21"],
                        loaders=["paper"],
                        jar_path=Path(gh_res["jar_path"]),
                        needs_zenlib=False,
                    )

                # Retry after Modrinth recovers: GitHub assets are NOT touched, exact bytes uploaded.
                state.fail_modrinth = False
                gh_recover = rm.publish_github_atomic(
                    client, None, "v1.1.0", None, None, None, libs / "rec-after", False
                )
                self.assertTrue(gh_recover["already_published"])
                self.assertEqual(
                    original_asset_ids, [a["id"] for a in state.releases[3]["assets"]]
                )
                mr_recover = rm.publish_modrinth_idempotent(
                    api_base=base_url,
                    token="mr-tok",
                    project_id="proj123",
                    plugin_name="ZenLib",
                    version="1.1.0",
                    channel="release",
                    changelog=gh_recover["body"],
                    game_versions=["1.21"],
                    loaders=["paper"],
                    jar_path=Path(gh_recover["jar_path"]),
                    needs_zenlib=False,
                )
                self.assertEqual("published", mr_recover["status"])
                self.assertEqual(digest, mr_recover["sha256"])
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
