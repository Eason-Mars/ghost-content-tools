"""推草稿前的「主旨和开头已确认」检查（#18）。全程假接口，不碰真实微信和凭证。"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import ghost_to_wechat
import publish_blog
import publish_wechat as pw

RECORD = {
    "thesis": "一句话主旨",
    "opening": "开头样稿",
    "approved_message_id": "12345",
    "approved_at": "2027-01-01T12:00:00+09:00",
}


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def read(self):
        return json.dumps(self.body).encode()


@pytest.fixture
def api(monkeypatch, tmp_path):
    """假微信接口：记录被请求的路径。"""
    calls = []

    def fake_urlopen(req, timeout=None):
        url = req if isinstance(req, str) else req.full_url
        path = url.split("/cgi-bin/")[1].split("?")[0]
        calls.append(path)
        return FakeResponse({"access_token": "fake-token", "media_id": "FAKE_MEDIA", "errcode": 0})

    monkeypatch.setattr(pw.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(pw, "load_env", lambda: ("fake-id", "fake-secret"))
    monkeypatch.setattr(pw, "TOKEN_CACHE", tmp_path / "token.json")
    return calls


@pytest.fixture
def article(tmp_path):
    f = tmp_path / "post.wechat.html"
    f.write_text("<h1>标题</h1><p>正文</p>", encoding="utf-8")
    (tmp_path / "cover.jpg").write_bytes(b"fake")
    return f


def write_record(path, **changes):
    path.write_text(json.dumps({**RECORD, **changes}, ensure_ascii=False), encoding="utf-8")


def run(monkeypatch, article, *extra):
    cover = article.parent / "cover.jpg"
    monkeypatch.setattr(sys, "argv", ["publish_wechat.py", str(article), "--title", "标题",
                                      "--cover", str(cover), *extra])
    pw.main()


@pytest.mark.parametrize("extra", [["--draft"], [], ["--update", "OLD"], ["--force-new"], ["--publish"],
                                   ["--token", "fake-token"]])
def test_missing_record_blocks_before_any_request(monkeypatch, capsys, api, article, extra):
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, article, *extra)
    assert e.value.code == 1
    assert api == []
    err = capsys.readouterr().err
    assert "post.confirm.json" in err and "先" in err and "确认" in err


@pytest.mark.parametrize("field", list(RECORD))
@pytest.mark.parametrize("value", [None, "", "  "])
def test_empty_field_blocks(monkeypatch, capsys, api, article, field, value):
    write_record(article.parent / "post.confirm.json", **{field: value})
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, article, "--draft")
    assert e.value.code == 1
    assert api == []
    assert field in capsys.readouterr().err


@pytest.mark.parametrize("field,value", [
    ("thesis", True), ("thesis", 1), ("opening", [None]), ("opening", {"a": 1}),
    ("approved_message_id", True), ("approved_message_id", 12345), ("approved_message_id", "msg-12345"),
    ("approved_message_id", "１２３"), ("approved_message_id", "123\n"),
    ("approved_at", True), ("approved_at", "昨天下午"), ("approved_at", "2027-01-01"),
    ("approved_at", "2027-01-01T12:00:00"), ("approved_at", "2027-13-01T12:00:00+09:00"),
])
def test_invalid_field_blocks(monkeypatch, capsys, api, article, field, value):
    write_record(article.parent / "post.confirm.json", **{field: value})
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, article, "--draft")
    assert e.value.code == 1
    assert api == []
    assert field in capsys.readouterr().err.splitlines()[0]


@pytest.mark.parametrize("value", ["2027-01-01T12:00:00+09:00", "2027-01-01 12:00+09:00", "2027-01-01T03:00:00Z"])
def test_time_with_timezone_passes(article, value):
    write_record(article.parent / "post.confirm.json", approved_at=value)
    pw.require_confirmation(article)


@pytest.mark.parametrize("raw", [b"{broken", b"[]", b"\xff\xfe"])
def test_unreadable_record_blocks(monkeypatch, api, article, raw):
    (article.parent / "post.confirm.json").write_bytes(raw)
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, article, "--draft")
    assert e.value.code == 1
    assert api == []


@pytest.mark.parametrize("env", [(None, None), (None, "fake-secret"), ("fake-id", "")])
def test_missing_credentials_stop_before_token(monkeypatch, capsys, api, article, env):
    write_record(article.parent / "post.confirm.json")
    monkeypatch.setattr(pw, "load_env", lambda: env)
    monkeypatch.setattr(pw, "get_access_token", lambda *a: pytest.fail("不该取 token"))
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, article, "--draft")
    assert e.value.code == 1
    assert api == []
    assert "Missing WECHAT_APP_ID/WECHAT_APP_SECRET" in capsys.readouterr().err


def test_complete_record_creates_draft(monkeypatch, api, article):
    write_record(article.parent / "post.confirm.json")
    run(monkeypatch, article, "--draft")
    assert api == ["token", "material/add_material", "draft/add"]


def test_complete_record_updates_draft(monkeypatch, api, article):
    write_record(article.parent / "post.confirm.json")
    run(monkeypatch, article, "--update", "OLD")
    assert api[-1] == "draft/update"


def test_multi_mode_checks_every_file(monkeypatch, capsys, api, article):
    second = article.parent / "second.html"
    second.write_text("<h1>二</h1>", encoding="utf-8")
    write_record(article.parent / "post.confirm.json")
    monkeypatch.setattr(sys, "argv", ["publish_wechat.py", "--mode", "multi", str(article), str(second)])
    with pytest.raises(SystemExit) as e:
        pw.main()
    assert e.value.code == 1
    assert api == []
    assert "second.confirm.json" in capsys.readouterr().err


@pytest.mark.parametrize("name,record", [
    ("post.html", "post"), ("post.htm", "post"), ("post.md", "post"), ("post.wechat.html", "post"),
    ("post.wechat.htm", "post.wechat"), ("post.wechat.md", "post.wechat"),
])
def test_record_name(tmp_path, name, record):
    assert pw.confirm_path(tmp_path / name) == tmp_path.resolve() / f"{record}.confirm.json"


def test_help_states_record_rule(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["publish_wechat.py", "--help"])
    with pytest.raises(SystemExit):
        pw.main()
    out = capsys.readouterr().out
    assert ".confirm.json" in out and "目录名" not in out
    assert all(field in out for field in RECORD)


@pytest.mark.parametrize("cmd", [
    ["publish_blog.py", "--slug", "post", "--wechat"],
    ["ghost_to_wechat.py", "--publish"],
])
def test_wrappers_exit_nonzero_when_blocked(tmp_path, cmd):
    src = tmp_path / "post.html"
    src.write_text("<html><body><div class=\"page\"><h1>标题</h1><p>我叫 Eason</p></div></body></html>", encoding="utf-8")
    env = {**os.environ, "HOME": str(tmp_path), "GHOST_ENV_FILE": str(tmp_path / "none")}
    r = subprocess.run([sys.executable, str(SCRIPTS / cmd[0]), str(src), *cmd[1:]],
                       capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode != 0
    assert "post.confirm.json" in r.stdout + r.stderr


class StopBeforeCredentials(Exception):
    pass


@pytest.fixture
def outbound(monkeypatch):
    """拦下包装脚本的所有子进程和联网，按顺序记录。"""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(Path(cmd[1]).name)
        if calls[-1] == "publish_wechat.py":  # 真跑它的参数解析和确认检查，停在读凭证之前
            monkeypatch.setattr(sys, "argv", cmd[1:])
            with pytest.raises(StopBeforeCredentials):
                pw.main()
        return subprocess.CompletedProcess(cmd, 0, stdout="ID: G1\nURL: u\nDraft created: W1\n", stderr="")

    def fake_urlopen(*args, **kwargs):
        calls.append("urlopen")
        return FakeResponse({})

    def stop():
        raise StopBeforeCredentials

    monkeypatch.setattr(pw, "load_env", stop)
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(pw.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(publish_blog, "ensure_ghost_browser", lambda: calls.append("ghost_browser"))
    monkeypatch.setattr(publish_blog, "qc_ghost", lambda html: True)
    monkeypatch.setattr(publish_blog, "qc_wechat", lambda html: True)
    return calls


PAGE = '<html><body><div class="page"><h1>标题</h1><p>正文</p></div></body></html>'


def forbid_credentials(monkeypatch):
    """取凭证、取 token 一被调用就直接失败。"""
    for name in ("load_env", "get_access_token"):
        monkeypatch.setattr(pw, name, lambda *a, name=name, **k: pytest.fail(f"不该调用 {name}"))


def run_wrapper(monkeypatch, tmp_path, tool, name, *extra):
    source = tmp_path / name
    source.write_text(PAGE, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(publish_blog, "generate_ghost_html", lambda html: html)
    slug = ["--slug", "post"] if tool is publish_blog else []
    monkeypatch.setattr(sys, "argv", [tool.__name__, str(source), *slug, *extra])
    tool.main()


# 包装入口交出去的文件是「源稿件换成 .wechat.html」或 -o 指定的路径，记录只按它来算
SOURCES = [("post.html", "post"), ("post.htm", "post"), ("post.md", "post"), ("post.wechat.html", "post.wechat"),
           ("post.wechat.htm", "post.wechat"), ("post.wechat.md", "post.wechat")]
WRAPPER_CASES = [(publish_blog, name, [target], record) for name, record in SOURCES for target in ("--all", "--wechat")]
WRAPPER_CASES += [(ghost_to_wechat, name, ["--publish"], record) for name, record in SOURCES]
WRAPPER_CASES += [(ghost_to_wechat, "post.html", ["--publish", "-o", out], record) for out, record in [
    ("out/post.wechat.html", "out/post"), ("out/other.wechat.html", "out/other"), ("other.wechat.htm", "other.wechat")]]


@pytest.mark.parametrize("tool,name,extra,record", WRAPPER_CASES)
def test_wrapper_without_record_does_nothing(monkeypatch, capsys, tmp_path, outbound, tool, name, extra, record):
    forbid_credentials(monkeypatch)
    (tmp_path / "out").mkdir()
    for decoy in {"post", "post.wechat", "unrelated"} - {record}:
        write_record(tmp_path / f"{decoy}.confirm.json")
    before = {*tmp_path.rglob("*"), tmp_path / name}
    with pytest.raises(SystemExit) as e:
        run_wrapper(monkeypatch, tmp_path, tool, name, *extra)
    assert e.value.code == 1
    assert outbound == []  # Ghost 和微信推送都是 0 次
    assert set(tmp_path.rglob("*")) == before
    assert f"{tmp_path.resolve() / record}.confirm.json" in capsys.readouterr().err


@pytest.mark.parametrize("field", list(RECORD))
@pytest.mark.parametrize("tool,extra", [(publish_blog, ["--all"]), (publish_blog, ["--wechat"]),
                                        (ghost_to_wechat, ["--publish"])])
def test_wrapper_with_missing_field_does_nothing(monkeypatch, capsys, tmp_path, outbound, tool, extra, field):
    forbid_credentials(monkeypatch)
    record = {k: v for k, v in RECORD.items() if k != field}
    (tmp_path / "post.confirm.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    before = {*tmp_path.rglob("*"), tmp_path / "post.html"}
    with pytest.raises(SystemExit) as e:
        run_wrapper(monkeypatch, tmp_path, tool, "post.html", *extra)
    assert e.value.code == 1
    assert outbound == []
    assert set(tmp_path.rglob("*")) == before
    assert field in capsys.readouterr().err.splitlines()[0]


@pytest.mark.parametrize("tool,name,extra,record", WRAPPER_CASES)
def test_wrapper_checks_same_record_as_publish_wechat(monkeypatch, tmp_path, outbound, tool, name, extra, record):
    (tmp_path / "out").mkdir()
    write_record(tmp_path / f"{record}.confirm.json")
    checked = []
    for module in (tool, pw):
        def spy(path, module=module, real=pw.require_confirmation):
            checked.append((module, pw.confirm_path(path)))
            real(path)
        monkeypatch.setattr(module, "require_confirmation", spy)
    try:
        run_wrapper(monkeypatch, tmp_path, tool, name, *extra)
    except SystemExit as e:
        assert e.code == 0
    expected = tmp_path.resolve() / f"{record}.confirm.json"
    assert checked == [(tool, expected), (pw, expected)]
    ghost = ["ghost_browser", "ghost_auto_publish.py"] if "--all" in extra else []
    assert outbound == [*ghost, "publish_wechat.py"]


@pytest.mark.parametrize("tool,extra,calls", [
    (publish_blog, ["--ghost"], ["ghost_browser", "ghost_auto_publish.py"]),
    (publish_blog, ["--all", "--dry-run"], []),
    (ghost_to_wechat, ["-o", "x.html"], []),
])
def test_wrapper_without_wechat_push_needs_no_record(monkeypatch, tmp_path, outbound, tool, extra, calls):
    run_wrapper(monkeypatch, tmp_path, tool, "post.html", *extra)
    assert outbound == calls
