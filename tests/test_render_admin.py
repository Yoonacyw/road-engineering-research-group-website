from __future__ import annotations

import json
import http.client
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import achievement_manager as manager
from admin_cloud import (
    CloudConfig,
    GitHubRepository,
    create_password_hash,
    create_session_cookie,
    password_hash_is_valid,
    session_username,
    verify_password,
)


class FakeRepository:
    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = files
        self.commits: list[tuple[dict[str, bytes], str]] = []

    def read_file(self, path: str) -> bytes:
        return self.files[path]

    def read_json_list(self, path: str) -> list[dict[str, object]]:
        return json.loads(self.files[path].decode("utf-8"))

    def commit_files(self, files: dict[str, bytes], message: str) -> str:
        self.commits.append((files, message))
        self.files.update(files)
        return "a" * 40


class DummyHandler:
    def __init__(self, repository: FakeRepository) -> None:
        self.repository = repository
        self.response = None

    def cloud_repository(self) -> FakeRepository:
        return self.repository

    def records_for_response(self, records, path_field):
        return records

    def send_json(self, payload, status=None):
        self.response = (payload, status)


class ScriptedGitHubRepository(GitHubRepository):
    def __init__(self, config: CloudConfig) -> None:
        super().__init__(config)
        self.calls = []
        self.blob_number = 0

    def _request(self, method, endpoint, payload=None):
        self.calls.append((method, endpoint, payload))
        if method == "GET" and "/git/ref/" in endpoint:
            return {"object": {"sha": "parent"}}
        if method == "GET" and "/git/commits/" in endpoint:
            return {"tree": {"sha": "base-tree"}}
        if endpoint.endswith("/git/blobs"):
            self.blob_number += 1
            return {"sha": f"blob-{self.blob_number}"}
        if endpoint.endswith("/git/trees"):
            return {"sha": "new-tree"}
        if endpoint.endswith("/git/commits"):
            return {"sha": "new-commit"}
        if method == "PATCH" and "/git/refs/" in endpoint:
            return {}
        raise AssertionError((method, endpoint, payload))


def config(password_hash: str) -> CloudConfig:
    return CloudConfig(
        repository="owner/repo",
        branch="main",
        token="token",
        username="admin",
        password_hash=password_hash,
        session_secret="s" * 48,
        public_site_url="https://example.test/",
    )


class RenderAdminTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.password = "correct horse battery staple"
        cls.password_hash = create_password_hash(cls.password, iterations=100_000)

    def test_password_and_signed_session(self) -> None:
        self.assertTrue(password_hash_is_valid(self.password_hash))
        self.assertTrue(verify_password(self.password, self.password_hash))
        self.assertFalse(verify_password("wrong password", self.password_hash))
        cloud = config(self.password_hash)
        token = create_session_cookie(cloud)
        self.assertEqual(session_username(f"admin_session={token}", cloud), "admin")
        self.assertEqual(session_username(f"admin_session={token}x", cloud), "")

    def test_renderers_preserve_current_public_pages(self) -> None:
        achievements = json.loads(
            (ROOT / "data" / "achievements.json").read_text(encoding="utf-8")
        )
        publications = (ROOT / "publications.html").read_text(encoding="utf-8")
        self.assertEqual(
            manager.render_achievements_page(publications, achievements),
            publications,
        )
        news = json.loads((ROOT / "data" / "news.json").read_text(encoding="utf-8"))
        news_page = (ROOT / "news.html").read_text(encoding="utf-8")
        self.assertEqual(manager.render_news_page(news_page, news), news_page)
        members = json.loads((ROOT / "data" / "members.json").read_text(encoding="utf-8"))
        members_page = (ROOT / "members.html").read_text(encoding="utf-8")
        self.assertEqual(manager.render_members_page(members_page, members), members_page)

    def test_git_data_api_builds_one_multi_file_commit(self) -> None:
        repository = ScriptedGitHubRepository(config(self.password_hash))
        commit = repository.commit_files(
            {"data/a.json": b"[]\n", "files/a.pdf": b"%PDF"}, "test commit"
        )
        self.assertEqual(commit, "new-commit")
        blob_calls = [call for call in repository.calls if call[1].endswith("/git/blobs")]
        self.assertEqual(len(blob_calls), 2)
        patch_call = next(call for call in repository.calls if call[0] == "PATCH")
        self.assertEqual(patch_call[2], {"sha": "new-commit", "force": False})

    def test_confirmed_achievement_prepares_pdf_json_and_page(self) -> None:
        repository = FakeRepository(
            {
                "data/achievements.json": (ROOT / "data" / "achievements.json").read_bytes(),
                "publications.html": (ROOT / "publications.html").read_bytes(),
            }
        )
        handler = DummyHandler(repository)
        manager.AchievementRequestHandler.save_new_achievement_cloud(
            handler,
            {
                "type": "paper",
                "year": "2026",
                "title": "Render 管理后台测试成果",
                "authors": "Ma, Feng",
                "authorLine": "Ma, Feng",
                "journal": "Test Journal",
                "citation": "1, 1-2",
                "doi": "10.1000/test",
            },
            "test.pdf",
            b"%PDF-1.4\nunit-test",
        )
        self.assertEqual(len(repository.commits), 1)
        committed_files = repository.commits[0][0]
        self.assertIn("data/achievements.json", committed_files)
        self.assertIn("publications.html", committed_files)
        self.assertEqual(
            len([path for path in committed_files if path.endswith(".pdf")]), 1
        )
        self.assertIn("Render 管理后台测试成果", committed_files["publications.html"].decode("utf-8"))

    def test_confirmed_news_prepares_attachment_json_and_page(self) -> None:
        repository = FakeRepository(
            {
                "data/news.json": (ROOT / "data" / "news.json").read_bytes(),
                "news.html": (ROOT / "news.html").read_bytes(),
            }
        )
        handler = DummyHandler(repository)
        manager.AchievementRequestHandler.save_new_news_cloud(
            handler,
            {
                "category": "meeting",
                "date": "2026-08-05",
                "title": "Render 管理后台测试动态",
                "summary": "这是一条只用于自动测试的动态。",
            },
            "meeting.txt",
            "2026年8月5日 Render 测试动态".encode("utf-8"),
        )
        self.assertEqual(len(repository.commits), 1)
        committed_files = repository.commits[0][0]
        self.assertIn("data/news.json", committed_files)
        self.assertIn("news.html", committed_files)
        self.assertEqual(
            len([path for path in committed_files if path.endswith(".txt")]), 1
        )
        self.assertIn("Render 管理后台测试动态", committed_files["news.html"].decode("utf-8"))

    def test_member_upload_and_three_content_edits_prepare_commits(self) -> None:
        repository = FakeRepository(
            {
                "data/achievements.json": (ROOT / "data" / "achievements.json").read_bytes(),
                "data/news.json": (ROOT / "data" / "news.json").read_bytes(),
                "data/members.json": (ROOT / "data" / "members.json").read_bytes(),
                "publications.html": (ROOT / "publications.html").read_bytes(),
                "news.html": (ROOT / "news.html").read_bytes(),
                "members.html": (ROOT / "members.html").read_bytes(),
            }
        )
        handler = DummyHandler(repository)
        previous_config = manager.CLOUD_CONFIG
        manager.CLOUD_CONFIG = config(self.password_hash)
        try:
            manager.AchievementRequestHandler.save_new_member(
                handler,
                {
                    "category": "student",
                    "year": "2026",
                    "name": "测试成员",
                    "role": "硕士研究生 · 2026级",
                    "affiliation": "测试大学交通学院",
                    "title": "道路材料方向",
                    "summary": "仅用于自动测试的成员简介。",
                    "tags": "道路材料，功能路面",
                    "order": "30",
                },
                ("member.png", b"\x89PNG\r\n\x1a\nunit-test"),
            )
            member_files = repository.commits[-1][0]
            self.assertIn("data/members.json", member_files)
            self.assertIn("members.html", member_files)
            self.assertEqual(len([path for path in member_files if path.endswith(".png")]), 1)
            self.assertIn("测试成员", member_files["members.html"].decode("utf-8"))
            self.assertIn("测试大学交通学院", member_files["members.html"].decode("utf-8"))

            achievement = json.loads(repository.files["data/achievements.json"].decode("utf-8"))[0]
            manager.AchievementRequestHandler.update_achievement(
                handler,
                str(achievement["id"]),
                {
                    "type": str(achievement["type"]),
                    "year": str(achievement["year"]),
                    "title": str(achievement["title"]) + "（编辑测试）",
                    "authorLine": str(achievement.get("authorLine", "")),
                    "authors": str(achievement.get("authors", "")),
                    "journal": str(achievement.get("journal", "")),
                    "citation": str(achievement.get("citation", "")),
                    "doi": str(achievement.get("doi", "")),
                },
            )
            self.assertIn("（编辑测试）", repository.commits[-1][0]["publications.html"].decode("utf-8"))

            members = json.loads(repository.files["data/members.json"].decode("utf-8"))
            created = next(item for item in members if item["name"] == "测试成员")
            manager.AchievementRequestHandler.update_member(
                handler,
                str(created["id"]),
                {
                    "category": "student",
                    "year": "2026",
                    "name": "测试成员（已修改）",
                    "role": "硕士研究生 · 2026级",
                    "affiliation": "另一所大学道路学院",
                    "title": "道路材料方向",
                    "summary": "修改后的成员简介。",
                    "tags": "道路材料",
                    "order": "30",
                },
                None,
            )
            self.assertIn("测试成员（已修改）", repository.commits[-1][0]["members.html"].decode("utf-8"))
            self.assertIn("另一所大学道路学院", repository.commits[-1][0]["members.html"].decode("utf-8"))

            manager.AchievementRequestHandler.save_new_news_cloud(
                handler,
                {
                    "category": "meeting",
                    "date": "2026-08-05",
                    "title": "待修改动态",
                    "summary": "修改前的动态摘要。",
                },
                "meeting.txt",
                "2026年8月5日 组会".encode("utf-8"),
            )
            news = json.loads(repository.files["data/news.json"].decode("utf-8"))[-1]
            manager.AchievementRequestHandler.update_news(
                handler,
                str(news["id"]),
                {
                    "category": "meeting",
                    "date": "2026-08-06",
                    "title": "已修改动态",
                    "summary": "修改后的动态摘要。",
                },
            )
            self.assertIn("已修改动态", repository.commits[-1][0]["news.html"].decode("utf-8"))
        finally:
            manager.CLOUD_CONFIG = previous_config

    def test_cloud_routes_require_login_and_hide_repository_files(self) -> None:
        repository = FakeRepository(
            {
                "data/achievements.json": (ROOT / "data" / "achievements.json").read_bytes(),
                "data/news.json": (ROOT / "data" / "news.json").read_bytes(),
                "data/members.json": (ROOT / "data" / "members.json").read_bytes(),
            }
        )
        previous_config = manager.CLOUD_CONFIG
        previous_repository = manager.CLOUD_REPOSITORY
        manager.CLOUD_CONFIG = config(self.password_hash)
        manager.CLOUD_REPOSITORY = repository
        server = ThreadingHTTPServer(("127.0.0.1", 0), manager.AchievementRequestHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port)
        try:
            connection.request("GET", "/healthz")
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            response.read()

            connection.request("GET", "/achievement-manager.html")
            response = connection.getresponse()
            self.assertEqual(response.status, 302)
            self.assertEqual(response.getheader("Location"), "/admin-login.html")
            response.read()

            body = json.dumps(
                {"username": "admin", "password": self.password}
            ).encode("utf-8")
            origin = f"http://127.0.0.1:{server.server_port}"
            connection.request(
                "POST",
                "/api/login",
                body=body,
                headers={
                    "Content-Type": "application/json",
                    "Content-Length": str(len(body)),
                    "Origin": origin,
                    "X-Forwarded-Proto": "http",
                },
            )
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            cookie = response.getheader("Set-Cookie").split(";", 1)[0]
            response.read()

            connection.request(
                "GET", "/achievement-manager.html", headers={"Cookie": cookie}
            )
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertIn("科研成果管理", response.read().decode("utf-8"))

            connection.request("GET", "/admin-dashboard.html", headers={"Cookie": cookie})
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertIn("网站内容管理后台", response.read().decode("utf-8"))

            connection.request("GET", "/api/members", headers={"Cookie": cookie})
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            member_payload = json.loads(response.read().decode("utf-8"))
            self.assertGreaterEqual(len(member_payload["records"]), 3)

            connection.request("GET", "/README.md", headers={"Cookie": cookie})
            response = connection.getresponse()
            self.assertEqual(response.status, 404)
            response.read()

            connection.request("GET", "/api/session", headers={"Cookie": cookie})
            response = connection.getresponse()
            session = json.loads(response.read().decode("utf-8"))
            self.assertTrue(session["authenticated"])
        finally:
            connection.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
            manager.CLOUD_CONFIG = previous_config
            manager.CLOUD_REPOSITORY = previous_repository


if __name__ == "__main__":
    unittest.main()
