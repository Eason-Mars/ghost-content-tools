"""publish_blog.py --all 中途失败时的提示，以及推 Ghost 不再启动浏览器（#25）。子进程全部是替身。"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import publish_blog

GHOST_OUT = "📋 Draft created\nGHOST_POST_ID=G1\n   ID:     G1\n   URL:    https://ghost.test/p/1\n"


@pytest.fixture
def blog(monkeypatch, tmp_path):
    """跑 publish_blog：ghost / wechat 是各自子进程的 (退出码, stdout)，calls 记录所有子进程。"""
    source = tmp_path / "post.html"
    source.write_text('<div class="hero"><h1>标题</h1></div><div class="page"><p>我叫 Eason</p></div>', encoding="utf-8")
    (tmp_path / "post.confirm.json").write_text(json.dumps({
        "thesis": "主旨", "opening": "开头", "approved_message_id": "1",
        "approved_at": "2027-01-01T12:00:00+09:00"}), encoding="utf-8")

    def go(*args, ghost=(0, GHOST_OUT), wechat=(0, "Draft created: W1\n")):
        def fake_run(cmd, **kwargs):
            name = Path(cmd[1]).name
            go.calls.append(name)
            reply = {"ghost_auto_publish.py": ghost, "publish_wechat.py": wechat}[name]
            if isinstance(reply, Exception):
                raise reply
            code, out, err = (*reply, "")[:3]
            return subprocess.CompletedProcess(cmd, code, stdout=out, stderr=err)

        monkeypatch.setattr(subprocess, "run", fake_run)
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("不该启动浏览器"))
        monkeypatch.setattr(sys, "argv", ["publish_blog.py", str(source), "--slug", "post", *args])
        publish_blog.main()

    go.calls = []
    return go


def test_all_runs_only_the_two_publishers(blog):
    blog("--all")
    assert blog.calls == ["ghost_auto_publish.py", "publish_wechat.py"]


@pytest.mark.parametrize("args,verb", [(["--all"], "草稿已建"), (["--ghost"], "草稿已建"),
                                       (["--all", "--update-ghost", "G1"], "文章已更新")])
def test_db_failure_after_draft_stops(blog, args, verb):
    with pytest.raises(SystemExit) as e:
        blog(*args, ghost=(1, GHOST_OUT + "\n❌ db down\n"))
    assert f"Ghost {verb}（G1）、写库失败" in e.value.code
    assert "--update-ghost G1" in e.value.code  # 重跑更新同一篇，不重复建草稿
    assert ("微信未推送" in e.value.code) == ("--all" in args)
    assert blog.calls == ["ghost_auto_publish.py"]


@pytest.mark.parametrize("args,verb", [(["--all"], "草稿没建成"), (["--ghost"], "草稿没建成"),
                                       (["--all", "--update-ghost", "G1"], "文章没更新成")])
@pytest.mark.parametrize("ghost", [
    (1, "❌ Ghost login failed (401 Unauthorized)\n"),
    (1, "📝 Title: 谈谈\n   ID:     abc\n❌ Ghost image upload failed\n"),  # 给人看的 ID 行不算数
    (1, "📝 Title: GHOST_POST_ID=abc\n❌ Ghost image upload failed\n"),
    (0, "没有机器标记\n"),
    PermissionError("fake"),
], ids=["login", "human-id", "title-marker", "no-marker", "cannot-start"])
def test_ghost_failure_without_draft_stops(blog, args, verb, ghost):
    with pytest.raises(SystemExit) as e:
        blog(*args, ghost=ghost)
    assert f"Ghost {verb}" in e.value.code and "写库失败" not in e.value.code
    assert ("微信未推送" in e.value.code) == ("--all" in args)
    assert blog.calls == ["ghost_auto_publish.py"]


@pytest.mark.parametrize("wechat", [(1, ""), PermissionError("fake")], ids=["exit-1", "cannot-start"])
def test_wechat_failure_after_ghost_says_rerun_wechat_only(blog, wechat):
    with pytest.raises(SystemExit) as e:
        blog("--all", wechat=wechat)
    assert "微信草稿未推送" in e.value.code
    assert "G1" in e.value.code and "--wechat 单独重跑" in e.value.code


@pytest.mark.parametrize("name,value", [("generate_wechat_html", None), ("qc_wechat", lambda html: False)])
def test_wechat_stop_before_push_says_rerun_wechat_only(blog, monkeypatch, name, value):
    monkeypatch.setattr(publish_blog, name, value)
    with pytest.raises(SystemExit) as e:
        blog("--all")
    assert "--wechat 单独重跑" in e.value.code
    assert blog.calls == ["ghost_auto_publish.py"]


def test_wechat_file_write_failure_says_rerun_wechat_only(blog, monkeypatch):
    real = Path.write_text

    def write_text(path, *args, **kwargs):
        if path.name == "post.wechat.html":
            raise PermissionError("fake")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", write_text)
    with pytest.raises(SystemExit) as e:
        blog("--all")
    assert "写入失败" in e.value.code and "G1" in e.value.code and "--wechat 单独重跑" in e.value.code
    assert blog.calls == ["ghost_auto_publish.py"]


def test_wechat_only_failure_has_no_ghost_hint(blog):
    with pytest.raises(SystemExit) as e:
        blog("--wechat", wechat=(1, ""))
    assert e.value.code == "❌ 微信草稿未推送，中止"


@pytest.mark.parametrize("code", [0, 1])
def test_ghost_stderr_is_forwarded(blog, capsys, code):
    try:
        blog("--ghost", ghost=(code, GHOST_OUT, "[WARN] .env 读取凭证失败：PermissionError\n"))
    except SystemExit:
        assert code == 1
    assert capsys.readouterr().out.count("[WARN] .env 读取凭证失败：PermissionError") == 1
