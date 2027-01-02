"""贴图草稿脚本（#20 收进本仓库）。两处目录结构都跑，全程假接口。"""

import json
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import publish_wechat as pw

RECORD = {
    "thesis": "一句话主旨",
    "opening": "开头样稿",
    "approved_message_id": "12345",
    "approved_at": "2027-01-01T12:00:00+09:00",
}
# 本仓库：两个脚本同目录；线上：贴图脚本在 skill 目录里，publish_wechat.py 在 workspace/scripts
LAYOUTS = ["scripts", "personal-brand/skills/wechat-article/scripts"]


@pytest.fixture
def cards(tmp_path):
    d = tmp_path / "cards"
    d.mkdir()
    for n in (2, 1):
        (d / f"card-{n}.png").write_bytes(b"fake %d" % n)
    (tmp_path / "caption.txt").write_text("配文\n", encoding="utf-8")
    return d


@pytest.fixture
def api(monkeypatch):
    calls = []

    class Response:
        def read(self):
            return json.dumps({"media_id": "DRAFT"}).encode()

    def fake_urlopen(req, timeout=None):
        assert timeout
        calls.append((req.full_url.split("/cgi-bin/")[1].split("?")[0], json.loads(req.data)))
        return Response()

    def fake_upload(url, path, field_name="media"):
        calls.append(("upload", path.name))
        return {"media_id": f"M-{path.name}"}

    monkeypatch.setattr(pw.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(pw, "multipart_upload", fake_upload)
    monkeypatch.setattr(pw, "load_env", lambda: ("fake-id", "fake-secret"))
    monkeypatch.setattr(pw, "get_access_token", lambda *a: "fake-token")
    return calls


def forbid(monkeypatch, *names):
    """这些函数一被调用就直接失败。"""
    for name in names:
        monkeypatch.setattr(pw, name, lambda *a, name=name, **k: pytest.fail(f"不该调用 {name}"))


def run(monkeypatch, cards, *extra):
    monkeypatch.setattr(sys, "argv", ["publish_newspic.py", str(cards), "--title", "标题",
                                      "--caption-file", str(cards.parent / "caption.txt"), *extra])
    monkeypatch.setattr(sys, "path", list(sys.path))
    runpy.run_path(str(SCRIPTS / "publish_newspic.py"), run_name="__main__")


def write_record(cards, record):
    (cards.parent / "cards.confirm.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")


@pytest.mark.parametrize("missing", [None, *RECORD])
def test_blocked_before_any_request(monkeypatch, capsys, api, cards, missing):
    forbid(monkeypatch, "load_env", "get_access_token")
    if missing:
        write_record(cards, {k: v for k, v in RECORD.items() if k != missing})
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, cards)
    assert e.value.code == 1
    assert api == []
    assert (missing or "cards.confirm.json") in capsys.readouterr().err.splitlines()[0]


@pytest.mark.parametrize("env", [(None, None), (None, "fake-secret"), ("fake-id", ""), ("", "fake-secret")])
def test_missing_credentials_stop_before_token(monkeypatch, capsys, api, cards, env):
    write_record(cards, RECORD)
    monkeypatch.setattr(pw, "load_env", lambda: env)
    forbid(monkeypatch, "get_access_token")
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, cards)
    assert e.value.code == 1
    assert api == []
    assert "Missing WECHAT_APP_ID/WECHAT_APP_SECRET" in capsys.readouterr().err


@pytest.mark.parametrize("extra,endpoint,draft", [([], "draft/add", "DRAFT"), (["--update", "OLD"], "draft/update", "DRAFT")])
def test_creates_or_updates_newspic_draft(monkeypatch, api, cards, extra, endpoint, draft):
    write_record(cards, RECORD)
    run(monkeypatch, cards, "--source-url", "https://x.test/a", *extra)
    assert api[:2] == [("upload", "card-1.png"), ("upload", "card-2.png")]
    path, payload = api[2]
    article = payload["articles"] if extra else payload["articles"][0]
    assert path == endpoint
    assert article["article_type"] == "newspic"
    assert article["content"] == "配文"
    assert article["content_source_url"] == "https://x.test/a"
    assert article["image_info"]["image_list"] == [{"image_media_id": "M-card-1.png"}, {"image_media_id": "M-card-2.png"}]
    assert json.loads((cards / ".newspic_cache.json").read_text())["draft_media_id"] == draft


@pytest.mark.parametrize("layout", LAYOUTS)
def test_imports_publish_wechat_in_both_layouts(tmp_path, cards, layout):
    root = tmp_path / "workspace"
    (root / "scripts").mkdir(parents=True)
    (root / layout).mkdir(parents=True, exist_ok=True)
    shutil.copy(SCRIPTS / "publish_wechat.py", root / "scripts")
    script = shutil.copy(SCRIPTS / "publish_newspic.py", root / layout)
    r = subprocess.run([sys.executable, script, str(cards), "--title", "t", "--caption-file", "none"],
                       capture_output=True, text=True, timeout=60, cwd=tmp_path, env={"HOME": str(tmp_path)})
    assert r.returncode == 1
    assert "缺确认记录" in r.stderr and "cards.confirm.json" in r.stderr
