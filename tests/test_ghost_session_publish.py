"""Ghost 账号会话登录发布（#23，线上版并回）。全程假会话、假凭证，不联网。"""

import json
import logging
import runpy
import shlex
import subprocess
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import ghost_auto_publish as gp
import publish_blog

BASE = "https://ghost.test"
API = f"{BASE}/ghost/api/admin/"
BIG_IMAGE = "data:image/png;base64," + "A" * 60000


class Response:
    def __init__(self, status=200, body=None):
        self.status_code, self.ok, self.body = status, status < 400, body or {}
        self.text = json.dumps(self.body)

    def json(self):
        return self.body


@pytest.fixture
def ghost(monkeypatch):
    """假 Ghost：记录 (方法, 路径, 请求体)，replies 可按 (方法, 路径前缀) 换掉默认回应。"""
    state = types.SimpleNamespace(calls=[], replies={}, rows=[])

    class FakeSession:
        def __init__(self):
            self.headers, self.cookies = {}, {"ghost-admin-api-session": "fake-cookie"}

        def request(self, method, url, timeout=None, **kwargs):
            assert url.startswith(API) and timeout
            path = url[len(API):]
            state.calls.append((method, path, kwargs.get("json")))
            for (m, prefix), reply in state.replies.items():
                if m == method and path.startswith(prefix):
                    return reply
            if path.startswith("images/"):
                return Response(body={"images": [{"url": f"{BASE}/img.png"}]})
            return Response(body={"posts": [{"id": "G1", "slug": "post", "url": f"{BASE}/p/1", "status": "draft",
                                             "updated_at": "T0", "html": "<img>"}]})

        def post(self, url, **kwargs):
            return self.request("POST", url, **kwargs)

        def put(self, url, **kwargs):
            return self.request("PUT", url, **kwargs)

    monkeypatch.setattr(gp.requests, "Session", FakeSession)
    monkeypatch.setenv("GHOST_URL", BASE)
    monkeypatch.setenv("GHOST_EMAIL", "fake-user")
    monkeypatch.setenv("GHOST_PASSWORD", "fake-pass")
    monkeypatch.setitem(sys.modules, "supabase_writer", types.SimpleNamespace(write_content_post=state.rows.append))
    return state


@pytest.fixture
def article(tmp_path):
    f = tmp_path / "post.html"
    f.write_text(f'<html><body><h1>标题</h1><p>正文</p><img src="{BIG_IMAGE}"></body></html>', encoding="utf-8")
    return str(f)


def paths(ghost):
    return [(method, path.split("?")[0]) for method, path, _ in ghost.calls]


def test_create_draft(ghost, article, capsys):
    gp.publish(article, slug="post", do_publish=False)
    assert paths(ghost) == [("POST", "session/"), ("POST", "images/upload/"), ("POST", "posts/")]
    assert ghost.calls[0][2] == {"username": "fake-user", "password": "fake-pass"}
    post = ghost.calls[-1][2]["posts"][0]
    assert (post["title"], post["status"], post["slug"]) == ("标题", "draft", "post")
    html = json.loads(post["mobiledoc"])["cards"][0][1]["html"]
    assert f'{BASE}/img.png' in html and "data:image" not in html
    assert ghost.rows[0]["ghost_id"] == "G1"
    out = capsys.readouterr().out
    assert "GHOST_POST_ID=G1" in out.splitlines() and f"URL:    {BASE}/p/1" in out  # publish_blog 靠这两行取结果
    assert "fake-pass" not in out


@pytest.mark.parametrize("existing", ["lexical", "mobiledoc"])
def test_update_keeps_post_format(ghost, article, existing):
    ghost.replies["GET", "posts/OLD/"] = Response(body={"posts": [{"updated_at": "T0", existing: "{}"}]})
    gp.publish(article, do_publish=False, update_id="OLD")
    assert paths(ghost)[-2:] == [("GET", "posts/OLD/"), ("PUT", "posts/OLD/")]
    post = ghost.calls[-1][2]["posts"][0]
    assert post["updated_at"] == "T0" and post[existing]


def test_image_failure_makes_no_post(ghost, article):
    ghost.replies["POST", "images/"] = Response(500)
    with pytest.raises(RuntimeError, match="image upload"):
        gp.publish(article, do_publish=False)
    assert paths(ghost) == [("POST", "session/"), ("POST", "images/upload/")]


def test_login_failure_stops(ghost, article):
    ghost.replies["POST", "session/"] = Response(401)
    with pytest.raises(RuntimeError, match="login failed"):
        gp.publish(article)
    assert paths(ghost) == [("POST", "session/")]


def test_two_factor_needs_otp(ghost, article):
    ghost.replies["POST", "session/"] = Response(403, {"errors": [{"code": "2FA"}]})
    with pytest.raises(RuntimeError, match="--otp"):
        gp.publish(article, do_publish=False)
    assert paths(ghost) == [("POST", "session/")]
    gp.publish(article, do_publish=False, otp="000000")
    assert paths(ghost)[1:3] == [("POST", "session/"), ("PUT", "session/verify/")]


@pytest.mark.parametrize("replies,otp,expected", [
    ({"session/": (401, "")}, "", ["401 Unauthorized"]),
    ({"session/": (403, "")}, "", ["403 Forbidden"]),
    ({"session/": (403, "2FA")}, "", ["403 Forbidden", "--otp 6位验证码"]),
    ({"session/verify/": (401, ""), "session/": (403, "2FA")}, "000000", ["401 Unauthorized", "--otp 6位验证码", "最新"]),
])
def test_login_errors_omit_server_body(ghost, article, replies, otp, expected):
    for path, (status, code) in replies.items():
        for method in ("POST", "PUT"):
            ghost.replies[method, path] = Response(status, {"errors": [{"code": code, "message": "server-detail"}]})
    with pytest.raises(RuntimeError) as e:
        gp.publish(article, do_publish=False, otp=otp)
    assert all(text in str(e.value) for text in expected)
    assert "server-detail" not in str(e.value) and '"errors"' not in str(e.value)


@pytest.mark.parametrize("name", ["GHOST_EMAIL", "GHOST_PASSWORD"])
def test_missing_credentials_stop_before_request(ghost, article, monkeypatch, name):
    monkeypatch.delenv(name)
    with pytest.raises(RuntimeError, match="未配置"):
        gp.publish(article)
    assert ghost.calls == []


def test_database_failure_surfaces(ghost, article, monkeypatch):
    def fail(row):
        raise RuntimeError("db down")

    monkeypatch.setitem(sys.modules, "supabase_writer", types.SimpleNamespace(write_content_post=fail))
    with pytest.raises(RuntimeError, match="db down"):
        gp.publish(article, do_publish=False)


def test_login_log_has_no_account(ghost, article):
    records = []
    handler = logging.Handler()
    handler.emit = lambda record: records.append(record.getMessage())
    gp.log.addHandler(handler)
    try:
        gp.publish(article, do_publish=False)
    finally:
        gp.log.removeHandler(handler)
    assert any("auth OK" in message for message in records)
    assert not any("fake-user" in message or "fake-pass" in message for message in records)


def test_help_describes_session_login(tmp_path):
    r = subprocess.run([sys.executable, gp.__file__, "--help"], capture_output=True, text=True, timeout=60,
                       env={"HOME": str(tmp_path), "COLUMNS": "200"})
    assert r.returncode == 0
    assert "JWT" not in r.stdout
    assert "GHOST_EMAIL" in r.stdout and "GHOST_PASSWORD" in r.stdout


def cli(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["ghost_auto_publish.py", *args])
    runpy.run_path(gp.__file__, run_name="__main__")


@pytest.mark.parametrize("extra,status", [([], "draft"), (["--draft"], "draft"), (["--publish"], "published")])
@pytest.mark.parametrize("update", [[], ["--update", "OLD"]])
def test_cli_publishes_only_when_asked(ghost, article, monkeypatch, extra, status, update):
    cli(monkeypatch, article, *extra, *update)
    sent = [body for method, path, body in ghost.calls if path.startswith("posts/") and method in ("POST", "PUT")]
    assert [body["posts"][0]["status"] for body in sent] == [status]


def test_cli_rejects_draft_with_publish(ghost, article, monkeypatch):
    with pytest.raises(SystemExit) as e:
        cli(monkeypatch, article, "--draft", "--publish")
    assert e.value.code != 0
    assert ghost.calls == []


def test_function_defaults_to_draft(ghost, article):
    gp.publish(article)
    assert ghost.calls[-1][2]["posts"][0]["status"] == "draft"


@pytest.mark.parametrize("otp", ["", "000000"])
@pytest.mark.parametrize("update", [None, "OLD"])
def test_two_factor_hint_is_a_copyable_draft_command(ghost, tmp_path, otp, update):
    source = tmp_path / "有 空格.html"
    source.write_text("<h1>标题</h1>", encoding="utf-8")
    ghost.replies["PUT", "session/verify/"] = Response(401)
    ghost.replies["POST", "session/"] = Response(403, {"errors": [{"code": "2FA"}]})
    with pytest.raises(RuntimeError) as e:
        gp.publish(str(source), slug="my-post", do_publish=True, update_id=update, otp=otp)
    assert "--publish" not in str(e.value) and "000000" not in str(e.value)
    command, = [line for line in str(e.value).splitlines() if "ghost_auto_publish.py" in line]
    assert shlex.split(command) == ["python3", str(Path(gp.__file__).resolve()), str(source), "--slug", "my-post",
                                    *(["--update", update] if update else []), "--draft", "--otp", "6位验证码"]
    assert ("下线" in str(e.value)) == bool(update)


def test_title_cannot_forge_post_id(ghost, tmp_path, monkeypatch, capsys):
    """多行标题、标签里夹着机器标记，传图又失败：外层不能当成草稿已建。"""
    source = tmp_path / "post.html"
    source.write_text(f'<div class="hero-label">a\nGHOST_POST_ID=tag</div><h1>标题\nGHOST_POST_ID=abc\n</h1>'
                      f'<img src="{BIG_IMAGE}">', encoding="utf-8")
    ghost.replies["POST", "images/"] = Response(500)
    with pytest.raises(RuntimeError, match="image upload"):
        gp.publish(str(source))
    out = capsys.readouterr().out
    assert "GHOST_POST_ID=abc" in out
    monkeypatch.setattr(subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, stdout=out, stderr=""))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("不该启动浏览器"))
    assert not publish_blog.publish_ghost(source, "post").get("id")


@pytest.mark.parametrize("method,path,status,update", [
    ("POST", "images/", 500, None), ("POST", "images/", 200, None), ("POST", "posts/", 422, None),
    ("GET", "posts/", 404, "OLD"), ("PUT", "posts/", 409, "OLD"),
])
def test_api_errors_omit_server_body(ghost, article, method, path, status, update):
    ghost.replies[method, path] = Response(status, {"errors": [{"message": "server-detail"}]})
    with pytest.raises(RuntimeError) as e:
        gp.publish(article, update_id=update)
    assert str(status) in str(e.value)
    assert "server-detail" not in str(e.value)


def test_non_json_reply_omits_server_body(ghost, article):
    reply = Response(200)
    reply.text = "server-detail"
    reply.json = lambda: json.loads(reply.text)
    ghost.replies["POST", "posts/"] = reply
    with pytest.raises(RuntimeError, match="non-JSON") as e:
        gp.publish(article)
    assert "server-detail" not in str(e.value)
