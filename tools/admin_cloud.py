"""Render 管理后台所需的认证与 GitHub 持久化工具。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass
from http.cookies import SimpleCookie
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


GITHUB_API = "https://api.github.com"
PASSWORD_SCHEME = "pbkdf2_sha256"
PASSWORD_ITERATIONS = 600_000
SESSION_SECONDS = 12 * 60 * 60


def _b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def create_password_hash(password: str, iterations: int = PASSWORD_ITERATIONS) -> str:
    if len(password) < 12:
        raise ValueError("管理员密码至少需要 12 个字符")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations
    )
    return "$".join(
        (
            PASSWORD_SCHEME,
            str(iterations),
            _b64url_encode(salt),
            _b64url_encode(digest),
        )
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, raw_iterations, raw_salt, raw_digest = encoded.split("$", 3)
        if scheme != PASSWORD_SCHEME:
            return False
        iterations = int(raw_iterations)
        if not 100_000 <= iterations <= 2_000_000:
            return False
        salt = _b64url_decode(raw_salt)
        expected = _b64url_decode(raw_digest)
    except (TypeError, ValueError):
        return False
    actual = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations
    )
    return hmac.compare_digest(actual, expected)


def password_hash_is_valid(encoded: str) -> bool:
    try:
        scheme, raw_iterations, raw_salt, raw_digest = encoded.split("$", 3)
        iterations = int(raw_iterations)
        salt = _b64url_decode(raw_salt)
        digest = _b64url_decode(raw_digest)
    except (TypeError, ValueError):
        return False
    return (
        scheme == PASSWORD_SCHEME
        and 100_000 <= iterations <= 2_000_000
        and len(salt) >= 16
        and len(digest) == 32
    )


@dataclass(frozen=True)
class CloudConfig:
    repository: str
    branch: str
    token: str
    username: str
    password_hash: str
    session_secret: str
    public_site_url: str

    @classmethod
    def from_environment(cls) -> "CloudConfig":
        values = {
            "repository": os.environ.get("ADMIN_GITHUB_REPOSITORY", "").strip(),
            "branch": os.environ.get("ADMIN_GITHUB_BRANCH", "main").strip(),
            "token": os.environ.get("ADMIN_GITHUB_TOKEN", "").strip(),
            "username": os.environ.get("ADMIN_USERNAME", "").strip(),
            "password_hash": os.environ.get("ADMIN_PASSWORD_HASH", "").strip(),
            "session_secret": os.environ.get("ADMIN_SESSION_SECRET", "").strip(),
            "public_site_url": os.environ.get("ADMIN_PUBLIC_SITE_URL", "").strip(),
        }
        missing = [key for key, value in values.items() if not value]
        if missing:
            raise ValueError("缺少 Render 环境变量：" + ", ".join(missing))
        if "/" not in values["repository"]:
            raise ValueError("ADMIN_GITHUB_REPOSITORY 应为 owner/repository")
        if len(values["session_secret"]) < 32:
            raise ValueError("ADMIN_SESSION_SECRET 至少需要 32 个字符")
        if not password_hash_is_valid(values["password_hash"]):
            raise ValueError("ADMIN_PASSWORD_HASH 格式不正确")
        values["public_site_url"] = values["public_site_url"].rstrip("/") + "/"
        return cls(**values)

    def public_url(self, path: str) -> str:
        return self.public_site_url + quote(path.lstrip("/"), safe="/")


class LoginRateLimiter:
    def __init__(self, limit: int = 5, window_seconds: int = 15 * 60) -> None:
        self.limit = limit
        self.window_seconds = window_seconds
        self._attempts: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def is_blocked(self, address: str) -> bool:
        now = time.time()
        with self._lock:
            recent = [
                item
                for item in self._attempts.get(address, [])
                if now - item < self.window_seconds
            ]
            self._attempts[address] = recent
            return len(recent) >= self.limit

    def record_failure(self, address: str) -> None:
        with self._lock:
            self._attempts.setdefault(address, []).append(time.time())

    def clear(self, address: str) -> None:
        with self._lock:
            self._attempts.pop(address, None)


def create_session_cookie(config: CloudConfig) -> str:
    payload = {
        "sub": config.username,
        "exp": int(time.time()) + SESSION_SECONDS,
        "nonce": secrets.token_urlsafe(12),
    }
    encoded = _b64url_encode(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    )
    signature = _b64url_encode(
        hmac.new(
            config.session_secret.encode("utf-8"),
            encoded.encode("ascii"),
            hashlib.sha256,
        ).digest()
    )
    return f"{encoded}.{signature}"


def session_username(cookie_header: str, config: CloudConfig) -> str:
    try:
        cookie = SimpleCookie()
        cookie.load(cookie_header or "")
        token = cookie["admin_session"].value
        encoded, supplied_signature = token.split(".", 1)
        expected_signature = _b64url_encode(
            hmac.new(
                config.session_secret.encode("utf-8"),
                encoded.encode("ascii"),
                hashlib.sha256,
            ).digest()
        )
        if not hmac.compare_digest(supplied_signature, expected_signature):
            return ""
        payload = json.loads(_b64url_decode(encoded))
        if int(payload.get("exp", 0)) < int(time.time()):
            return ""
        username = str(payload.get("sub", ""))
        return username if hmac.compare_digest(username, config.username) else ""
    except (KeyError, ValueError, TypeError, json.JSONDecodeError):
        return ""


class GitHubError(RuntimeError):
    pass


class GitHubRepository:
    """通过 Git Data API 读取并原子更新仓库中的多个文件。"""

    def __init__(self, config: CloudConfig) -> None:
        self.config = config
        self._write_lock = threading.Lock()

    def _request(
        self,
        method: str,
        endpoint: str,
        payload: dict[str, Any] | None = None,
    ) -> Any:
        body = None
        if payload is not None:
            body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        request = Request(
            GITHUB_API + endpoint,
            data=body,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.config.token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "research-group-render-admin",
                "Content-Type": "application/json",
            },
        )
        try:
            with urlopen(request, timeout=60) as response:
                raw = response.read()
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:800]
            raise GitHubError(f"GitHub API 返回 {exc.code}：{detail}") from exc
        except URLError as exc:
            raise GitHubError(f"无法连接 GitHub API：{exc.reason}") from exc
        if not raw:
            return None
        return json.loads(raw.decode("utf-8"))

    @property
    def _repo_path(self) -> str:
        return f"/repos/{self.config.repository}"

    def read_file(self, path: str) -> bytes:
        encoded_path = quote(path.strip("/"), safe="/")
        branch = quote(self.config.branch, safe="")
        result = self._request(
            "GET", f"{self._repo_path}/contents/{encoded_path}?ref={branch}"
        )
        if not isinstance(result, dict) or result.get("type") != "file":
            raise GitHubError(f"仓库文件不存在或不是普通文件：{path}")
        content = str(result.get("content", "")).replace("\n", "")
        try:
            return base64.b64decode(content, validate=True)
        except ValueError as exc:
            raise GitHubError(f"GitHub 文件内容无法解码：{path}") from exc

    def read_json_list(self, path: str) -> list[dict[str, Any]]:
        try:
            result = json.loads(self.read_file(path).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GitHubError(f"仓库 JSON 格式不正确：{path}") from exc
        if not isinstance(result, list):
            raise GitHubError(f"仓库 JSON 顶层不是数组：{path}")
        return result

    def commit_files(self, files: dict[str, bytes], message: str) -> str:
        with self._write_lock:
            return self._commit_files_locked(files, message)

    def _commit_files_locked(self, files: dict[str, bytes], message: str) -> str:
        branch_ref = quote(f"heads/{self.config.branch}", safe="/")
        for attempt in range(3):
            ref = self._request("GET", f"{self._repo_path}/git/ref/{branch_ref}")
            parent_sha = str(ref["object"]["sha"])
            parent = self._request(
                "GET", f"{self._repo_path}/git/commits/{parent_sha}"
            )
            tree_entries = []
            for path, content in files.items():
                blob = self._request(
                    "POST",
                    f"{self._repo_path}/git/blobs",
                    {
                        "content": base64.b64encode(content).decode("ascii"),
                        "encoding": "base64",
                    },
                )
                tree_entries.append(
                    {
                        "path": path,
                        "mode": "100644",
                        "type": "blob",
                        "sha": blob["sha"],
                    }
                )
            tree = self._request(
                "POST",
                f"{self._repo_path}/git/trees",
                {"base_tree": parent["tree"]["sha"], "tree": tree_entries},
            )
            commit = self._request(
                "POST",
                f"{self._repo_path}/git/commits",
                {
                    "message": message,
                    "tree": tree["sha"],
                    "parents": [parent_sha],
                },
            )
            try:
                self._request(
                    "PATCH",
                    f"{self._repo_path}/git/refs/{branch_ref}",
                    {"sha": commit["sha"], "force": False},
                )
                return str(commit["sha"])
            except GitHubError as exc:
                if attempt == 2 or "422" not in str(exc):
                    raise
        raise GitHubError("GitHub 分支更新冲突，请稍后重试")
