"""历史文章补录按「写库失败会抛异常」计数（#25）。假浏览器、假数据库。"""

import contextlib
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import ghost_backfill_posts as backfill
import supabase_writer


@pytest.fixture
def run(monkeypatch):
    """跑一次补录：fail 里的 slug 写库时抛异常，返回实际尝试写入的 slug。"""
    chromium = types.SimpleNamespace(connect_over_cdp=lambda url: None)
    fake = types.SimpleNamespace(sync_playwright=lambda: contextlib.nullcontext(types.SimpleNamespace(chromium=chromium)))
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake)
    monkeypatch.setattr(backfill, "find_ghost_page", lambda browser: types.SimpleNamespace(url="fake"))
    monkeypatch.setattr(backfill, "fetch_posts_via_cdp", lambda page: [
        {"id": f"G{i}", "slug": f"post-{i}", "title": f"文章{i}"} for i in (1, 2, 3)])
    monkeypatch.setattr(sys, "argv", ["ghost_backfill_posts.py"])
    tried = []

    def go(fail=()):
        def write(post):
            tried.append(post["ghost_slug"])
            if post["ghost_slug"] in fail:
                raise RuntimeError("db down")

        monkeypatch.setattr(supabase_writer, "write_content_post", write)
        backfill.main()

    go.tried = tried
    return go


def test_no_exception_counts_as_written(run, capsys):
    run()
    assert "写入/跳过=3，失败=0" in capsys.readouterr().out


def test_failure_continues_then_exits_nonzero(run, capsys, monkeypatch):
    logged = []
    monkeypatch.setattr(backfill.log, "error", lambda msg, *args: logged.append(msg % args))
    with pytest.raises(SystemExit) as e:
        run(fail=["post-1", "post-3"])
    assert e.value.code == 1
    assert all("RuntimeError" in line and "db down" not in line for line in logged) and len(logged) == 2
    assert run.tried == ["post-1", "post-2", "post-3"]
    summary = capsys.readouterr().out.split("写入/跳过=1，失败=2")[1]
    assert "post-1" in summary and "post-3" in summary and "post-2" not in summary
