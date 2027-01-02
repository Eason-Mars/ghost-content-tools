"""publish_blog.py --all 中途失败时的提示，以及推 Ghost 不再启动浏览器（#25）。子进程全部是替身。"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import publish_blog

GHOST_OUT = "📋 Draft created\n   ID:     G1\n   URL:    https://ghost.test/p/1\n"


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
            code, out = {"ghost_auto_publish.py": ghost, "publish_wechat.py": wechat}[name]
            return subprocess.CompletedProcess(cmd, code, stdout=out, stderr="")

        monkeypatch.setattr(subprocess, "run", fake_run)
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("不该启动浏览器"))
        monkeypatch.setattr(sys, "argv", ["publish_blog.py", str(source), "--slug", "post", *args])
        publish_blog.main()

    go.calls = []
    return go


def test_all_runs_only_the_two_publishers(blog):
    blog("--all")
    assert blog.calls == ["ghost_auto_publish.py", "publish_wechat.py"]


@pytest.mark.parametrize("args,verb", [(["--all"], "已建"), (["--ghost"], "已建"),
                                       (["--all", "--update-ghost", "G1"], "已更新")])
def test_db_failure_after_draft_stops(blog, args, verb):
    with pytest.raises(SystemExit) as e:
        blog(*args, ghost=(1, GHOST_OUT + "\n❌ db down\n"))
    assert f"Ghost 草稿{verb}（G1）、写库失败" in e.value.code
    assert "--update-ghost G1" in e.value.code  # 重跑更新同一篇，不重复建草稿
    assert ("微信未推送" in e.value.code) == ("--all" in args)
    assert blog.calls == ["ghost_auto_publish.py"]


def test_failure_before_draft_is_not_reported_as_draft(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(
        cmd, 1, stdout="📝 Title: 谈谈 ID: abc\n❌ Ghost image upload failed\n", stderr=""))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("不该启动浏览器"))
    assert publish_blog.publish_ghost(tmp_path / "x.html", "post") == {}


def test_wechat_failure_after_ghost_says_rerun_wechat_only(blog):
    with pytest.raises(SystemExit) as e:
        blog("--all", wechat=(1, ""))
    assert "微信草稿未推送" in e.value.code
    assert "G1" in e.value.code and "--wechat 单独重跑" in e.value.code


@pytest.mark.parametrize("name,value", [("generate_wechat_html", None), ("qc_wechat", lambda html: False)])
def test_wechat_stop_before_push_says_rerun_wechat_only(blog, monkeypatch, name, value):
    monkeypatch.setattr(publish_blog, name, value)
    with pytest.raises(SystemExit) as e:
        blog("--all")
    assert "--wechat 单独重跑" in e.value.code
    assert blog.calls == ["ghost_auto_publish.py"]


def test_wechat_only_failure_has_no_ghost_hint(blog):
    with pytest.raises(SystemExit) as e:
        blog("--wechat", wechat=(1, ""))
    assert e.value.code == "❌ 微信草稿未推送，中止"
