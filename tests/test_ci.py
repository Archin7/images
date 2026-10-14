# SPDX-License-Identifier: GPL-3.0-or-later

"""Fast tests for the CI runner orchestration scripts.

These do not boot anything: they exercise argument handling and the
generated commands/requests via the scripts' --dry-run/--help paths, plus
the invariants that keep secrets and isolation intact. The real boot path
is covered by the image smoke suite and docs/ci.md.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def run(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(ROOT / args[0]), *args[1:]],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def test_ci_jit_dry_run_builds_request(tmp_path: Path) -> None:
    result = run("scripts/ci-jit", "--repo", "acme/images", "--name", "r1", "--dry-run")
    assert result.returncode == 0, result.stderr
    combined = result.stdout + result.stderr
    # Hits the repo endpoint and asks for an ephemeral, work-foldered runner.
    assert "/repos/acme/images/actions/runners/generate-jitconfig" in combined
    assert '"work_folder":"_work"' in combined
    assert '"self-hosted"' in combined
    assert '"ci-vm"' in combined


def test_ci_jit_requires_a_target() -> None:
    result = run("scripts/ci-jit", "--name", "r1", "--dry-run")
    assert result.returncode != 0
    assert "repo" in result.stderr.lower() or "org" in result.stderr.lower()


def test_ci_jit_rejects_repo_and_org_together() -> None:
    result = run("scripts/ci-jit", "--repo", "a/b", "--org", "a", "--name", "r1", "--dry-run")
    assert result.returncode != 0


class _CapturingHandler(BaseHTTPRequestHandler):
    captured: dict = {}

    def do_POST(self) -> None:  # noqa: N802 (http.server API)
        length = int(self.headers["Content-Length"])
        _CapturingHandler.captured = {
            "path": self.path,
            "auth": self.headers.get("Authorization"),
            "body": json.loads(self.rfile.read(length)),
        }
        payload = json.dumps(
            {"runner": {"id": 42}, "encoded_jit_config": "JIT-TOKEN-XYZ"}
        ).encode()
        self.send_response(201)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args: object) -> None:
        pass


def test_ci_jit_posts_and_writes_single_use_config(tmp_path: Path) -> None:
    server = HTTPServer(("127.0.0.1", 0), _CapturingHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        token = tmp_path / "tok"
        token.write_text("s3cr3t")
        out = tmp_path / "jit"
        env = dict(os.environ)
        env["GITHUB_API_URL"] = f"http://127.0.0.1:{server.server_address[1]}"
        result = run(
            "scripts/ci-jit", "--repo", "acme/images", "--name", "r1",
            "--token-file", str(token), "--out", str(out), env=env,
        )
        assert result.returncode == 0, result.stderr

        cap = _CapturingHandler.captured
        assert cap["path"] == "/repos/acme/images/actions/runners/generate-jitconfig"
        assert cap["auth"].startswith("Bearer ")
        assert cap["body"]["work_folder"] == "_work"
        assert "ci-vm" in cap["body"]["labels"]
        assert cap["body"]["name"] == "r1"

        # The single-use config lands in the file, and only there.
        assert out.read_text() == "JIT-TOKEN-XYZ"
    finally:
        server.shutdown()
        thread.join()


def test_ci_boot_dry_run_injects_jit_as_credential(tmp_path: Path) -> None:
    image = tmp_path / "Operator-CI_1.raw"
    image.write_bytes(b"\0")
    jit = tmp_path / "jit"
    jit.write_text("encoded-jit")

    result = run(
        "scripts/ci-boot",
        "--jit", str(jit),
        "--image", str(image),
        "--name", "t1",
        "--dry-run",
    )
    assert result.returncode == 0, result.stderr
    # KVM is used, and the single-use JIT config arrives as the systemd
    # credential the guest service imports -- not as a disk or env var.
    assert "-enable-kvm" in result.stdout
    assert "name=opt/io.systemd.credentials/ci.jitconfig" in result.stdout
    assert str(jit) in result.stdout
    # The shared package cache is exposed to the guest as a 9p share.
    assert "mount_tag=operator-ci-cache" in result.stdout


def test_ci_boot_requires_jit() -> None:
    result = run("scripts/ci-boot", "--dry-run")
    assert result.returncode != 0
    assert "--jit" in result.stderr


def test_ci_boot_missing_image_fails(tmp_path: Path) -> None:
    jit = tmp_path / "jit"
    jit.write_text("x")
    result = run("scripts/ci-boot", "--jit", str(jit), "--image", "/nonexistent.raw", "--dry-run")
    assert result.returncode != 0


def test_ci_pool_requires_a_token_file(tmp_path: Path) -> None:
    result = run(
        "scripts/ci-pool", "--repo", "acme/images",
        "--token-file", str(tmp_path / "missing"), "--once",
    )
    assert result.returncode != 0
    assert "token" in result.stderr.lower()


def test_ci_pool_requires_a_target(tmp_path: Path) -> None:
    token = tmp_path / "tok"
    token.write_text("x")
    env = dict(os.environ)
    for var in ("OPERATOR_CI_REPO", "OPERATOR_CI_ORG"):
        env.pop(var, None)
    result = run("scripts/ci-pool", "--token-file", str(token), "--once", env=env)
    assert result.returncode != 0


def test_sign_image_help() -> None:
    result = run("scripts/sign-image", "--help")
    assert result.returncode == 0
    assert "signs the UKI" in result.stdout


def test_sign_image_missing_key_fails(tmp_path: Path) -> None:
    result = run("scripts/sign-image", "--key", str(tmp_path / "nope.key"), "--cert", str(tmp_path / "nope.crt"))
    assert result.returncode != 0
    assert "not found" in result.stderr
