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


@pytest.mark.parametrize("name", ["post.md", "post.html", "post.htm", "post.wechat.html"])
def test_record_name_for_files(tmp_path, name):
    assert pw.confirm_path(tmp_path / name) == tmp_path.resolve() / "post.confirm.json"


def test_record_name_for_card_directory(tmp_path):
    cards = tmp_path / "2027-01-01-cards"
    cards.mkdir()
    assert pw.confirm_path(cards) == tmp_path.resolve() / "2027-01-01-cards.confirm.json"


def test_help_states_record_rule(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["publish_wechat.py", "--help"])
    with pytest.raises(SystemExit):
        pw.main()
    out = capsys.readouterr().out
    assert ".confirm.json" in out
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


@pytest.fixture
def outbound(monkeypatch):
    """拦下包装脚本的所有子进程和联网，按顺序记录。"""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(Path(cmd[1]).name)
        return subprocess.CompletedProcess(cmd, 0, stdout="ID: G1\nURL: u\nDraft created: W1\n", stderr="")

    def fake_urlopen(*args, **kwargs):
        calls.append("urlopen")
        return FakeResponse({})

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(pw.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(publish_blog, "ensure_ghost_browser", lambda: calls.append("ghost_browser"))
    monkeypatch.setattr(publish_blog, "qc_ghost", lambda html: True)
    monkeypatch.setattr(publish_blog, "qc_wechat", lambda html: True)
    return calls


@pytest.fixture
def source(tmp_path):
    f = tmp_path / "new.html"
    f.write_text('<html><body><div class="page"><h1>标题</h1><p>正文</p></div></body></html>', encoding="utf-8")
    return f


def run_blog(monkeypatch, source, *targets):
    monkeypatch.setattr(publish_blog, "generate_ghost_html", lambda html: html)
    monkeypatch.setattr(sys, "argv", ["publish_blog.py", str(source), "--slug", "new", *targets])
    publish_blog.main()


@pytest.mark.parametrize("targets", [["--all"], ["--wechat"], ["--ghost", "--wechat"]])
def test_blog_with_wechat_stops_before_anything(monkeypatch, capsys, outbound, source, targets):
    with pytest.raises(SystemExit) as e:
        run_blog(monkeypatch, source, *targets)
    assert e.value.code == 1
    assert outbound == []
    assert list(source.parent.iterdir()) == [source]
    assert "new.confirm.json" in capsys.readouterr().err


def test_blog_all_with_record_pushes_both(monkeypatch, outbound, source):
    write_record(source.parent / "new.confirm.json")
    run_blog(monkeypatch, source, "--all")
    assert outbound == ["ghost_browser", "ghost_auto_publish.py", "publish_wechat.py"]


def test_blog_ghost_only_needs_no_record(monkeypatch, outbound, source):
    run_blog(monkeypatch, source, "--ghost")
    assert outbound == ["ghost_browser", "ghost_auto_publish.py"]


def run_convert(monkeypatch, source, *extra):
    monkeypatch.setattr(sys, "argv", ["ghost_to_wechat.py", str(source), *extra])
    ghost_to_wechat.main()


def test_convert_publish_checks_source_before_converting(monkeypatch, capsys, outbound, source):
    write_record(source.parent / "old.confirm.json")
    out = source.parent / "old.wechat.html"
    with pytest.raises(SystemExit) as e:
        run_convert(monkeypatch, source, "--publish", "-o", str(out))
    assert e.value.code == 1
    assert outbound == [] and not out.exists()
    assert "new.confirm.json" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["old.wechat.html", "new.html", "new-v2.wechat.html"])
def test_convert_publish_rejects_other_output_name(monkeypatch, outbound, source, name):
    write_record(source.parent / "new.confirm.json")
    write_record(source.parent / "old.confirm.json")
    before = source.read_text(encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        run_convert(monkeypatch, source, "--publish", "-o", str(source.parent / name))
    assert e.value.code not in (0, None)
    assert outbound == []
    assert source.read_text(encoding="utf-8") == before
    assert not (source.parent / "old.wechat.html").exists()


@pytest.mark.parametrize("extra", [[], ["-o", "new.wechat.html"]])
def test_convert_publish_with_record_reaches_push(monkeypatch, outbound, source, extra):
    monkeypatch.chdir(source.parent)
    write_record(source.parent / "new.confirm.json")
    with pytest.raises(SystemExit) as e:
        run_convert(monkeypatch, source, "--publish", *extra)
    assert e.value.code == 0
    assert outbound == ["publish_wechat.py"]


def test_convert_without_publish_needs_no_record(monkeypatch, outbound, source):
    out = source.parent / "anything.html"
    run_convert(monkeypatch, source, "-o", str(out))
    assert out.exists() and outbound == []
