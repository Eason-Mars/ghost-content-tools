"""supabase_writer 的返回约定（#25，线上版并回）。全程假客户端、假凭证，不连库、不读真实配置。"""

import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import supabase_writer as sw


class FakeDB:
    """假客户端：记录写操作；rows 是查询返回的已有记录，error 非空时每次执行都抛它。"""

    def __init__(self, rows=(), error=None):
        self.rows, self.error, self.writes = list(rows), error, []

    def table(self, name):
        self.name = name
        return self

    def insert(self, row):
        self.writes.append(("insert", self.name, row))
        return self

    def update(self, row):
        self.writes.append(("update", self.name, row))
        return self

    def select(self, *args):
        return self

    eq = limit = select

    def execute(self):
        if self.error:
            raise self.error
        return types.SimpleNamespace(data=self.rows)


@pytest.fixture
def db(monkeypatch):
    fake = FakeDB()
    monkeypatch.setattr(sw, "_get_client", lambda: fake)
    return fake


@pytest.fixture
def score(tmp_path):
    f = tmp_path / "score.json"
    f.write_text(json.dumps({"report_file": "r", "total_score": 8}), encoding="utf-8")
    return str(f)


POST = {"ghost_id": "G1", "ghost_slug": "post", "title": "标题", "status": "draft"}
RAISING = ["write_content_post", "upsert_content_post_by_slug", "write_eval_score"]


def call(name, score):
    return getattr(sw, name)(score if name == "write_eval_score" else POST)


@pytest.mark.parametrize("name", RAISING)
def test_key_writes_raise_on_db_error(db, score, name):
    db.error = RuntimeError("db down")
    with pytest.raises(RuntimeError, match="db down"):
        call(name, score)


@pytest.mark.parametrize("name", RAISING)
def test_key_writes_raise_without_client(monkeypatch, score, name):
    monkeypatch.setattr(sw, "_get_client", lambda: None)
    with pytest.raises(RuntimeError, match="连接失败"):
        call(name, score)


@pytest.mark.parametrize("rows,action", [([], "insert"), ([{"id": 1}], "update")])
def test_content_post_returns_none_on_success(db, rows, action):
    db.rows = rows
    assert sw.write_content_post(POST) is None
    assert [w[:2] for w in db.writes] == [(action, "content_posts")]


def test_eval_score_returns_true_on_success(db, score):
    assert sw.write_eval_score(score) is True


def test_telemetry_writes_still_return_false(db):
    db.error = RuntimeError("db down")
    assert sw.write_skill_usage("skill") is False
    assert sw.write_arti_requirement({"title": "t"}) is False


def test_upsert_by_slug(db):
    with pytest.raises(ValueError, match="ghost_slug"):
        sw.upsert_content_post_by_slug({"title": "t"})
    sw.upsert_content_post_by_slug({"ghost_slug": "post"})
    db.rows = [{"id": 1, "ghost_id": "G1"}]
    sw.upsert_content_post_by_slug({"ghost_slug": "post", "ghost_id": "manual-post", "title": "新"})
    sw.upsert_content_post_by_slug({"ghost_slug": "post", "ghost_id": "G2"})
    assert [(action, row) for action, _, row in db.writes] == [
        ("insert", {"ghost_slug": "post", "ghost_id": "manual-post"}),
        ("update", {"title": "新"}),  # 手工轨不能把真实 ghost_id 改回 manual-*
        ("update", {"ghost_id": "G2"}),
    ]


def test_credential_fallback_warns_type_only(monkeypatch, capsys):
    class FakeVault:
        def get(self, key):
            raise LookupError("fake-vault-detail")

    def fake_open(*args, **kwargs):
        raise PermissionError("fake-env-detail")

    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setitem(sys.modules, "supabase", types.SimpleNamespace(
        create_client=lambda *a: pytest.fail("没有凭证不该建连接")))
    monkeypatch.setitem(sys.modules, "scripts", types.ModuleType("scripts"))
    monkeypatch.setitem(sys.modules, "scripts.vault_api", types.SimpleNamespace(vault=FakeVault()))
    monkeypatch.setattr(sw, "open", fake_open, raising=False)
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    assert sw._get_client() is None
    err = capsys.readouterr().err
    assert "LookupError" in err and "PermissionError" in err
    assert "fake-vault-detail" not in err and "fake-env-detail" not in err
