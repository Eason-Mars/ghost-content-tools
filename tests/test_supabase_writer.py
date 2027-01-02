"""supabase_writer 的返回约定（#25，线上版并回）。全程假客户端、假凭证，不连库、不读真实配置。"""

import io
import json
import os
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import supabase_writer as sw


class FakeDB:
    """假客户端：记录写操作；rows 是查询返回的已有记录，error 非空时每次执行都抛它。

    update 返回改到的行，默认同 rows；lost=True 模拟查到之后记录没了，更新 0 行。"""

    def __init__(self, rows=(), error=None):
        self.rows, self.error, self.writes, self.lost = list(rows), error, [], False

    def table(self, name):
        self.name, self.updating = name, False
        return self

    def insert(self, row):
        self.writes.append(("insert", self.name, row))
        return self

    def update(self, row):
        self.writes.append(("update", self.name, row))
        self.updating = True
        return self

    def select(self, *args):
        return self

    eq = limit = select

    def order(self, *args, **kwargs):
        return self

    def execute(self):
        if self.error:
            raise self.error
        return types.SimpleNamespace(data=[] if self.updating and self.lost else self.rows)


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


@pytest.mark.parametrize("name", ["write_content_post", "upsert_content_post_by_slug"])
def test_zero_row_update_raises(db, capsys, name):
    db.rows, db.lost = [{"id": 1, "ghost_id": "G1"}], True
    with pytest.raises(RuntimeError, match="0 行"):
        getattr(sw, name)(POST)
    out, err = capsys.readouterr()
    assert "已更新" not in out
    assert "0 行" in err  # 外层只打印错误类型，原因要在这里说


def test_picks_update_returns_true_or_false(db, capsys):
    db.rows = [{"id": 1}]
    assert sw.update_picks_tracking("600000", {"status": "closed"}) is True
    capsys.readouterr()
    db.lost = True
    assert sw.update_picks_tracking("600000", {"status": "closed"}) is False
    out, err = capsys.readouterr()
    assert "更新成功" not in out and "0 行" in err


def test_insert_without_returned_rows_still_succeeds(db, score):
    """只有更新看行数；vc 的测试替身 insert 后 execute() 返回 None。"""
    db.execute = lambda: None
    assert sw.write_eval_score(score) is True


TELEMETRY = {
    "write_hypothesis_verification": ({},),
    "write_picks_tracking": ({},),
    "update_picks_tracking": ("600000", {}),
    "write_mistake_log": ("s", "r", "c", "f"),
    "write_skill_usage": ("skill",),
    "write_improvement_log": ("a", "v1", "v2", [], {}, ""),
    "write_arti_requirement": ({"title": "t"},),
    "write_arti_delivery": ({},),
}


@pytest.mark.parametrize("name", TELEMETRY)
def test_telemetry_failure_returns_false_with_type_only(db, capsys, name):
    """连接在第一次请求时才真正建立，断网也是在这里报出来。"""
    db.error = ConnectionError("fake-db-detail")
    assert getattr(sw, name)(*TELEMETRY[name]) is False
    err = capsys.readouterr().err
    assert "ConnectionError" in err and "fake-db-detail" not in err


@pytest.fixture
def sources(monkeypatch):
    """三个凭证来源都换成替身：vault、env 是 (url, key)，dotenv 是文件内容；返回 create_client 收到的参数。"""
    def setup(vault=(None, None), env=(None, None), dotenv="", create=None):
        used = []
        values = dict(zip(("supabase_url", "supabase_key"), vault))

        def get(name):
            if isinstance(values[name], Exception):
                raise values[name]
            return values[name]

        monkeypatch.setattr(sys, "path", list(sys.path))
        monkeypatch.setitem(sys.modules, "supabase", types.SimpleNamespace(
            create_client=create or (lambda *a: used.append(a) or "client")))
        monkeypatch.setitem(sys.modules, "scripts", types.ModuleType("scripts"))
        monkeypatch.setitem(sys.modules, "scripts.vault_api", types.SimpleNamespace(vault=types.SimpleNamespace(get=get)))
        monkeypatch.setattr(sw, "open", lambda *a, **k: io.StringIO(dotenv), raising=False)
        for name, value in zip(("SUPABASE_URL", "SUPABASE_KEY"), env):
            monkeypatch.delenv(name, raising=False)
            if value:
                monkeypatch.setenv(name, value)
        return used
    return setup


DOTENV = "# c\nSUPABASE_URL='file-url'\nSUPABASE_KEY=\"file-key\"\n"
ENV, FILE = ("env-url", "env-key"), ("file-url", "file-key")


@pytest.mark.parametrize("vault,env,dotenv,expected", [
    (("v-url", "v-key"), ENV, DOTENV, ("v-url", "v-key")),
    (("v-url", None), ENV, DOTENV, FILE),
    ((None, "v-key"), ENV, DOTENV, FILE),
    (("v-url", LookupError("x")), ENV, DOTENV, FILE),
    ((None, None), ENV, "", ENV),
    (("v-url", None), ENV, "SUPABASE_URL=file-url\n", ENV),
    ((None, "v-key"), ENV, "SUPABASE_KEY=file-key\n", ENV),
    ((None, None), (None, "env-key"), DOTENV, FILE),
])
def test_url_and_key_come_from_one_source(sources, vault, env, dotenv, expected):
    used = sources(vault, env, dotenv)
    assert sw._get_client() == "client"
    assert used == [expected]


def test_env_mixed_by_load_dotenv_loses_to_file(sources, tmp_path):
    """别的脚本先 load_dotenv，把 .env 的 Key 补进只有 URL 的环境；替身 vault 是空的（真实 vault 读的就是环境变量）。"""
    from dotenv import load_dotenv

    used = sources(env=("env-url", None), dotenv=DOTENV)
    env_file = tmp_path / ".env"
    env_file.write_text(DOTENV, encoding="utf-8")
    try:
        load_dotenv(env_file, override=False)
        assert (os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"]) == ("env-url", "file-key")
        assert sw._get_client() == "client"
    finally:
        os.environ.pop("SUPABASE_KEY", None)
    assert used == [FILE]


def test_halves_from_different_sources_never_connect(sources, capsys):
    used = sources((None, "v-key"), ("env-url", None), "SUPABASE_URL=file-url\n")
    assert sw._get_client() is None and used == []
    err = capsys.readouterr().err
    assert "SUPABASE_URL" in err and "SUPABASE_KEY" in err  # 说明缺什么
    assert not any(value in err for value in ("v-key", "env-url", "file-url"))


def test_connection_failure_prints_type_only(sources, capsys):
    def create(*args):
        raise ConnectionError("fake-db-detail")

    sources(ENV, create=create)
    assert sw._get_client() is None
    err = capsys.readouterr().err
    assert "ConnectionError" in err and "fake-db-detail" not in err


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
