import hashlib
import hmac
import json
import logging
import os
import re
import subprocess
import tempfile
import urllib.request

from concurrent.futures import ThreadPoolExecutor
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path

WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "")
REPOS_CONFIG = "/app/repos.json"
# Fetch the latest branch in order so a slow download can't undo a newer one.
STATIC_DEPLOYS = ThreadPoolExecutor(max_workers=1)

SKIP_TYPES = {"docs", "chore", "style", "test", "ci"}
SKIP_MARKER_RE = re.compile(r"\[skip (?:deploy|ci)\]", re.IGNORECASE)
CC_PREFIX_RE = re.compile(r"^(\w+)(?:\([^)]*\))?!?:")


def should_skip_deploy(commit_messages, *, static_index=False):
    if not commit_messages:
        return False, "no commits in payload"

    for msg in commit_messages:
        if SKIP_MARKER_RE.search(msg):
            return True, "[skip deploy] / [skip ci] marker found"

    if static_index:
        return False, "static content update"

    types = []
    for msg in commit_messages:
        first_line = msg.splitlines()[0] if msg else ""
        m = CC_PREFIX_RE.match(first_line)
        if not m:
            return False, f"non-conventional commit: {first_line!r}"
        types.append(m.group(1).lower())

    if all(t in SKIP_TYPES for t in types):
        return True, f"all commits are non-code types: {types}"
    return False, f"code-affecting types present: {types}"


def verify_signature(payload: bytes, signature: str) -> bool:
    if not WEBHOOK_SECRET:
        return False
    expected = "sha256=" + hmac.new(
        WEBHOOK_SECRET.encode(), payload, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


def load_repos():
    with open(REPOS_CONFIG) as f:
        return json.load(f)


def deploy_static_index(config, token):
    repo = config["full_name"]
    directory = Path(config["path"])
    try:
        request = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/contents/index.html?ref={config['branch']}",
            headers={
                "Accept": "application/vnd.github.raw+json",
                "Authorization": f"Bearer {token}",
            },
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            html = response.read()
        if html.rstrip()[-7:].lower() != b"</html>":
            raise ValueError("Expected a complete index.html")

        # Keep Caddy's bind mount in place and replace only the finished page.
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=directory) as staging:
            page = Path(staging) / "index.html"
            page.write_bytes(html)
            page.chmod(0o644)
            page.replace(directory / "index.html")
        print(f"Published {repo} to {directory}/index.html")
    except Exception:
        logging.exception("Failed to publish %s", repo)


class WebhookHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        try:
            content_length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b"Invalid Content-Length")
            return
        payload = self.rfile.read(content_length)

        signature = self.headers.get("X-Hub-Signature-256", "")
        if not verify_signature(payload, signature):
            self.send_response(403)
            self.end_headers()
            self.wfile.write(b"Invalid signature")
            return

        event = self.headers.get("X-GitHub-Event", "")
        if event != "push":
            self.send_response(204)
            self.end_headers()
            return

        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b"Invalid JSON payload")
            return
        ref = data.get("ref", "")
        repository = data.get("repository", {})
        repo_name = repository.get("name", "unknown")

        print(f"Push to {repo_name} on {ref}")

        try:
            repos = load_repos()
        except (OSError, json.JSONDecodeError) as e:
            print(f"Failed to load {REPOS_CONFIG}: {e}")
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b"Server config error")
            return
        if repo_name not in repos:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(f"No config for repo: {repo_name}".encode())
            return

        config = repos[repo_name]
        branch = config.get("branch", "main")

        if config.get("full_name") and repository.get("full_name") != config["full_name"]:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Ignored repository")
            return

        if ref != f"refs/heads/{branch}" or data.get("deleted"):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(f"Ignored branch: {ref}".encode())
            return

        commit_messages = [c.get("message", "") for c in data.get("commits", [])]
        static_index = config.get("static_index", False)
        skip, reason = should_skip_deploy(commit_messages, static_index=static_index)
        if skip:
            print(f"Skipping deploy for {repo_name}: {reason}")
            self.send_response(200)
            self.end_headers()
            self.wfile.write(f"Skipped: {reason}".encode())
            return
        print(f"Proceeding with deploy for {repo_name}: {reason}")

        if static_index:
            token = os.environ.get("EXAMS_GITHUB_TOKEN")
            if not token:
                self.send_response(503)
                self.end_headers()
                self.wfile.write(b"EXAMS_GITHUB_TOKEN is not configured")
                return
            STATIC_DEPLOYS.submit(deploy_static_index, config, token)
        else:
            subprocess.Popen(
                [
                    "/bin/sh", "/app/deploy.sh",
                    repo_name,
                    config["clone_url"],
                    config["path"],
                    config["service"],
                    branch,
                ],
                cwd="/app/repo",
            )

        self.send_response(200)
        self.end_headers()
        self.wfile.write(f"Deploying {repo_name}...".encode())

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Webhook listener is running")


if __name__ == "__main__":
    server = HTTPServer(("0.0.0.0", 9000), WebhookHandler)
    print("Webhook listener running on port 9000")
    server.serve_forever()
