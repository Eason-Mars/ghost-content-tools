"""Ghost 账号会话登录发布（#23，线上版并回）。全程假会话、假凭证，不联网。"""

import contextlib
import io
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
    """假 Ghost：记录 (方法, 路径, 请求体)，replies 可按 (方法, 路径前缀) 换掉默认回应。

    status 是文章现在的状态；写请求带 status 才会改它，不带就保持原样（同 Ghost 的部分更新）。"""
    state = types.SimpleNamespace(calls=[], replies={}, rows=[], status="draft")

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
            if method in ("POST", "PUT") and path.startswith("posts/"):
                state.status = kwargs["json"]["posts"][0].get("status", state.status)
            return Response(body={"posts": [{"id": "G1", "slug": "post", "url": f"{BASE}/p/1", "status": state.status,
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
    ghost.replies["GET", "posts/OLD/"] = Response(body={"posts": [{"updated_at": "T0", "status": "draft", existing: "{}"}]})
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
def test_cli_new_post_is_draft_unless_publish(ghost, article, monkeypatch, extra, status):
    ghost.status = None
    cli(monkeypatch, article, *extra)
    assert ghost.status == status


@pytest.mark.parametrize("original", ["published", "scheduled", "draft"])
@pytest.mark.parametrize("extra", [[], ["--draft"], ["--publish"]])
def test_cli_update_keeps_status_unless_publish(ghost, article, monkeypatch, capsys, original, extra):
    ghost.status = original
    cli(monkeypatch, article, *extra, "--update", "OLD")
    expected = "published" if extra == ["--publish"] else original
    assert paths(ghost)[-1 if extra != ["--publish"] else -2] == ("PUT", "posts/OLD/")
    assert ghost.status == expected and ghost.rows[0]["status"] == expected
    assert "Draft created" not in capsys.readouterr().out


@pytest.mark.parametrize("original", ["published", "scheduled", "draft"])
def test_publish_blog_update_keeps_status(ghost, tmp_path, monkeypatch, original):
    """从 publish_blog --update-ghost 走到底：子进程换成同进程真跑 ghost_auto_publish.py。"""
    source = tmp_path / "post.html"
    source.write_text('<div class="hero"><h1>标题</h1></div><div class="page"><p>我叫 Eason</p></div>', encoding="utf-8")

    def fake_run(cmd, **kwargs):
        out = io.StringIO()
        with monkeypatch.context() as m, contextlib.redirect_stdout(out):
            cli(m, *cmd[2:])
        return subprocess.CompletedProcess(cmd, 0, stdout=out.getvalue(), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("不该启动浏览器"))
    monkeypatch.setattr(sys, "argv", ["publish_blog.py", str(source), "--slug", "post", "--ghost", "--update-ghost", "OLD"])
    ghost.status = original
    publish_blog.main()
    assert paths(ghost)[-1] == ("PUT", "posts/OLD/")
    assert ghost.status == original


@pytest.mark.parametrize("do_publish", [False, True])
def test_update_stops_when_status_unknown(ghost, article, do_publish):
    ghost.replies["GET", "posts/OLD/"] = Response(body={"posts": [{"updated_at": "T0", "mobiledoc": "{}"}]})
    with pytest.raises(RuntimeError, match="原状态"):
        gp.publish(article, update_id="OLD", do_publish=do_publish)
    assert not [m for m, path in paths(ghost) if m == "PUT"]


@pytest.mark.parametrize("flag", ["--p", "--pub", "--publis"])
def test_cli_rejects_abbreviated_publish(ghost, article, monkeypatch, flag):
    with pytest.raises(SystemExit) as e:
        cli(monkeypatch, article, flag)
    assert e.value.code != 0
    assert ghost.calls == []


def test_missing_post_id_prints_no_marker(ghost, article, capsys):
    ghost.replies["POST", "posts/"] = Response(body={"posts": [{"status": "draft"}]})
    with pytest.raises(RuntimeError, match="文章 ID"):
        gp.publish(article)
    assert "GHOST_POST_ID=" not in capsys.readouterr().out and ghost.rows == []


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
    assert "下线" not in str(e.value) and "设为草稿" not in str(e.value)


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


@pytest.mark.parametrize("do_publish,expected", [(False, "scheduled"), (True, "published")])
def test_database_status_when_reply_has_none(ghost, article, do_publish, expected):
    ghost.status = "scheduled"
    ghost.replies["PUT", "posts/"] = Response(body={"posts": [{"id": "G1"}]})
    gp.publish(article, update_id="OLD", do_publish=do_publish)
    assert ghost.rows[0]["status"] == expected


def test_cli_unexpected_error_prints_type_only(ghost, article, monkeypatch, capsys):
    def fail(row):
        raise ConnectionError("fake-db-detail")

    monkeypatch.setitem(sys.modules, "supabase_writer", types.SimpleNamespace(write_content_post=fail))
    records = log_records(monkeypatch)
    with pytest.raises(SystemExit) as e:
        cli(monkeypatch, article)
    assert e.value.code == 1
    out, err = capsys.readouterr()
    assert "❌ ConnectionError" in out
    assert "GHOST_POST_ID=G1" in out.splitlines()  # publish_blog 靠它区分「草稿已建、写库失败」
    assert "fake-db-detail" not in out + err + "".join(records)


def test_cli_own_errors_keep_their_message(ghost, article, monkeypatch, capsys):
    """脚本自己写的提示（状态码、两步验证重跑命令）不是异常原文，要照常打印。"""
    ghost.replies["POST", "session/"] = Response(403, {"errors": [{"code": "2FA", "message": "server-detail"}]})
    with pytest.raises(SystemExit):
        cli(monkeypatch, article)
    out, err = capsys.readouterr()
    assert "403 Forbidden" in out and "--draft --otp 6位验证码" in out
    assert "server-detail" not in out + err


def log_records(monkeypatch):
    """收集日志全文（含异常堆栈）。"""
    records = []
    handler = logging.Handler()
    handler.emit = lambda record: records.append(logging.Formatter().format(record))
    monkeypatch.setattr(gp.log, "handlers", [*gp.log.handlers, handler])
    return records


@pytest.mark.parametrize("reply,reason", [
    (Response(404, {"errors": [{"message": "server-detail"}]}), "404 Not Found"),
    (Response(body={"posts": []}), "not found"),
    (None, "AttributeError"),  # 意外错误只写类型
])
def test_verification_failure_says_why(ghost, article, monkeypatch, reply, reason):
    ghost.replies["GET", "posts/G1/"] = reply
    records = log_records(monkeypatch)
    assert gp.publish(article, do_publish=True)["status"] == "published"  # 文章已发布，核对失败不算发布失败
    message, = [r for r in records if "核对" in r]
    assert "已发布" in message and reason in message
    assert "server-detail" not in message and "NoneType" not in message
