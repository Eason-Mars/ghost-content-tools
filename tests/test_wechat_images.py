"""正文图片上传（#20，从线上版并入）。全程假上传，不联网。"""

import base64
import contextlib
import io
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import publish_blog
import publish_wechat as pw

B64 = base64.b64encode(b"fake image").decode()
DATA = f"data:image/png;base64,{B64}"
CDN = "http://mmbiz.qpic.cn/fake/0"
HTTPS = "https://mmbiz.qpic.cn/fake/0"


@pytest.fixture
def uploads(monkeypatch):
    """假上传接口：记录每次上传的文件内容和临时文件路径。"""
    calls = []

    def fake_upload(url, file_path, field_name="media"):
        calls.append((Path(file_path), Path(file_path).read_bytes()))
        return {"url": CDN}

    monkeypatch.setattr(pw, "multipart_upload", fake_upload)
    return calls


def process(content, article_dir, cache=None):
    return pw.process_content_images("fake-token", content, article_dir, {"images": {}} if cache is None else cache)


@pytest.mark.parametrize("template", [
    '<p>前</p><img alt="a" src="{}" width="1"><p>后</p>',
    "<img src='{}'>",
    '<IMG SRC="{}">',
    '<picture><source src="{}"></picture>',
    '<img\n  src="{}">',
])
def test_base64_replaced_with_https_url(tmp_path, uploads, template):
    assert process(template.format(DATA), tmp_path) == template.format(HTTPS)
    assert [data for _, data in uploads] == [b"fake image"]
    assert not uploads[0][0].exists()  # 临时文件已清理


@pytest.mark.parametrize("html", [
    f'<pre><code>&lt;img src="{DATA}"&gt;</code></pre>',
    f'<p>写法： src="{DATA}"</p>',
    f'&lt;img src="{DATA}"&gt;',
    f'<img data-src="{DATA}">',
    f'<div data-src="{DATA}"></div>',
])
def test_base64_outside_real_src_untouched(tmp_path, uploads, html):
    assert process(html, tmp_path) == html
    assert uploads == []


def test_real_image_next_to_code_example_and_data_src(tmp_path, uploads):
    html = f'<code>&lt;img src="{DATA}"&gt;</code><img data-src="{DATA}" src="{{}}">'
    assert process(html.format(DATA), tmp_path) == html.format(HTTPS)
    assert len(uploads) == 1


def test_base64_cached_url_is_https_without_upload(tmp_path, uploads):
    cache = {"images": {}}
    process(f'<img src="{DATA}">', tmp_path, cache)
    uploads.clear()
    assert process(f'<img src="{DATA}">', tmp_path, cache) == f'<img src="{HTTPS}">'
    assert uploads == []


def timeout(*args, **kwargs):
    raise OSError("timed out")


def reject(*args, **kwargs):
    return {"errcode": 40005, "errmsg": "invalid file type"}


@pytest.fixture(params=[timeout, reject])
def broken_upload(request, monkeypatch):
    """上传接口坏了：抛异常，或微信返回错误码。"""
    monkeypatch.setattr(pw, "multipart_upload", request.param)
    return {timeout: "timed out", reject: "40005"}[request.param]


@pytest.mark.parametrize("src,name", [(DATA, "第 1 张内嵌图"), ("a.png", "a.png")])
def test_any_upload_failure_stops(capsys, tmp_path, broken_upload, src, name):
    (tmp_path / "a.png").write_bytes(b"local")
    with pytest.raises(SystemExit) as e:
        process(f'<img src="{src}">', tmp_path)
    assert e.value.code == 1
    err = capsys.readouterr().err
    assert name in err and broken_upload in err
    assert "1 张正文图片" in err


def test_lists_every_failure_and_still_uploads_the_rest(monkeypatch, capsys, tmp_path):
    def only_second_ok(url, file_path, field_name="media"):
        if Path(file_path).read_bytes() == b"second":
            return {"url": CDN}
        raise OSError("timed out")

    monkeypatch.setattr(pw, "multipart_upload", only_second_ok)
    (tmp_path / "a.png").write_bytes(b"local")
    other = "data:image/jpeg;base64," + base64.b64encode(b"second").decode()
    cache = {"images": {}}
    with pytest.raises(SystemExit) as e:
        process(f'<img src="{DATA}"><img src="{other}"><img src="a.png"><img src="none.png">', tmp_path, cache)
    assert e.value.code == 1
    err = capsys.readouterr().err
    assert "3 张正文图片" in err
    assert "第 1 张内嵌图" in err and "a.png" in err and "none.png" in err
    assert "第 2 张内嵌图" not in err
    assert [v["url"] for v in cache["images"].values()][:1] == [CDN]  # 传成的已进缓存，重跑不重传


@pytest.mark.parametrize("html", [
    '<img src="data:image/svg+xml;utf8,x">',   # 微信不收、传不上去的格式
    f'<p>x</p><img src="{DATA}',                # src 引号没闭合
    '<img src="none.png">',
    '<img src="none.png" data-src="https://x.test/a.png">',
])
def test_image_that_cannot_be_uploaded_stops(capsys, tmp_path, uploads, html):
    with pytest.raises(SystemExit) as e:
        process(html, tmp_path)
    assert e.value.code == 1
    assert uploads == []
    assert "1 张正文图片" in capsys.readouterr().err


@pytest.mark.parametrize("html", [
    '<img src="https://x.test/a.png">',
    '<img src="//x.test/a.png">',
    '<img src="https://x.test/a.png" data-src="none.png">',
    "<p>没有图</p>",
])
def test_remote_images_untouched(tmp_path, uploads, html):
    assert process(html, tmp_path) == html
    assert uploads == []


@pytest.fixture
def api(monkeypatch, tmp_path):
    """假微信接口（图片上传除外）：记录被请求的路径。"""
    calls = []

    class Response:
        def read(self):
            return json.dumps({"media_id": "FAKE_MEDIA", "errcode": 0}).encode()

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url.split("/cgi-bin/")[1].split("?")[0])
        return Response()

    monkeypatch.setattr(pw.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(pw, "load_env", lambda: ("fake-id", "fake-secret"))
    monkeypatch.setattr(pw, "require_confirmation", lambda path: None)
    monkeypatch.setattr(pw, "generate_default_cover", lambda title: tmp_path / "cover.jpg")
    monkeypatch.setattr(pw, "upload_thumb", lambda *a: "THUMB")  # 封面照常成功，只看正文图片
    return calls


@pytest.mark.parametrize("src", [DATA, "a.png", "none.png"])
@pytest.mark.parametrize("extra", [["--title", "t"], ["--title", "t", "--update", "OLD"],
                                   ["--title", "t", "--publish"], ["--mode", "multi"]])
def test_main_makes_no_draft_when_image_fails(monkeypatch, capsys, tmp_path, api, broken_upload, src, extra):
    (tmp_path / "a.png").write_bytes(b"local")
    (tmp_path / "post.html").write_text(f'<h1>t</h1><img src="{src}">', encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["publish_wechat.py", str(tmp_path / "post.html"), "--token", "fake", *extra])
    code = 0
    try:
        pw.main()
    except SystemExit as e:
        code = e.code
    assert (code, api) == (1, [])  # draft/add、draft/update、freepublish 都没有请求
    assert "没有新建或更新微信草稿" in capsys.readouterr().err


def test_main_still_creates_draft_when_images_upload(monkeypatch, tmp_path, api, uploads):
    (tmp_path / "a.png").write_bytes(b"local")
    (tmp_path / "post.html").write_text(f'<img src="{DATA}"><img src="a.png">', encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["publish_wechat.py", str(tmp_path / "post.html"), "--token", "fake", "--title", "t"])
    pw.main()
    assert api == ["draft/add"]


def run_main(monkeypatch, tmp_path, html, *extra, cache=None):
    """真跑 main()，返回退出码。"""
    (tmp_path / "post.html").write_text(html, encoding="utf-8")
    if cache is not None:
        (tmp_path / ".wechat_cache.json").write_text(json.dumps(cache), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["publish_wechat.py", str(tmp_path / "post.html"), "--token", "fake",
                                      "--title", "t", *extra])
    try:
        pw.main()
    except SystemExit as e:
        return e.code
    return 0


NEW_OR_UPDATE = pytest.mark.parametrize("extra,endpoint", [([], "draft/add"), (["--update", "OLD"], "draft/update")])


@NEW_OR_UPDATE
@pytest.mark.parametrize("img", [
    '<img src = "a.png">',
    f'<img src = "{DATA}">',
    '<IMG SRC = "a.png">',
    '<img src=a.png>',
    '<img src="">',
    "<img src>",
    '<img alt="x">',
    '<img data-src="https://x.test/a.png">',
    '<img src="//x.test/a.png">',
    '<img src="https://">',
    '<img src="" src="https://x.test/a.png">',   # 重复属性以第一个为准
])
def test_final_check_stops_bad_src(monkeypatch, capsys, tmp_path, api, uploads, img, extra, endpoint):
    (tmp_path / "a.png").write_bytes(b"local")
    html = f'<img src="https://x.test/ok.png">{img}'
    assert (run_main(monkeypatch, tmp_path, html, *extra), api) == (1, [])
    err = capsys.readouterr().err
    assert "1 个 <img>" in err and "第 2 个" in err and "没有新建或更新微信草稿" in err
    assert len(err) < 500  # 不把整段 base64 打出来


@NEW_OR_UPDATE
def test_final_check_passes_good_src(monkeypatch, tmp_path, api, uploads, extra, endpoint):
    (tmp_path / "a.png").write_bytes(b"local")
    html = (f'<IMG SRC="{DATA}"><img src="a.png"><img src = "https://x.test/a.png"/>'
            '<!-- <img src=""> --><code>&lt;img src=""&gt;</code><p title=\'<img src="">\'>x</p>')
    assert (run_main(monkeypatch, tmp_path, html, *extra), api) == (0, [endpoint])


def test_final_check_runs_when_cache_file_is_empty(monkeypatch, tmp_path, api, uploads):
    """缓存文件是 {} 时图片处理会被跳过，最终检查仍要拦住。"""
    assert (run_main(monkeypatch, tmp_path, f'<img src="{DATA}">', cache={}), api) == (1, [])


@NEW_OR_UPDATE
@pytest.mark.parametrize("url", ["", None, 1, "ftp://x.test/a", "https://"])
@pytest.mark.parametrize("src", [DATA, "a.png"])
def test_bad_upload_url_stops_and_is_not_cached(monkeypatch, tmp_path, api, src, url, extra, endpoint):
    monkeypatch.setattr(pw, "multipart_upload", lambda *a, **k: {"url": url})
    (tmp_path / "a.png").write_bytes(b"local")
    assert (run_main(monkeypatch, tmp_path, f'<img src="{src}">', *extra), api) == (1, [])
    assert not (tmp_path / ".wechat_cache.json").exists()


@NEW_OR_UPDATE
@pytest.mark.parametrize("url", ["", None, "ftp://x.test/a"])
@pytest.mark.parametrize("src", [DATA, "a.png"])
def test_bad_cached_url_is_uploaded_again(monkeypatch, tmp_path, api, uploads, src, url, extra, endpoint):
    (tmp_path / "a.png").write_bytes(b"local")
    html, cache_file = f'<img src="{src}">', tmp_path / ".wechat_cache.json"
    assert run_main(monkeypatch, tmp_path, html) == 0
    cache = json.loads(cache_file.read_text(encoding="utf-8"))
    del cache["draft_media_id"]
    good = json.loads(json.dumps(cache["images"]))
    for entry in cache["images"].values():
        entry["url"] = url
    uploads.clear()
    api.clear()
    assert (run_main(monkeypatch, tmp_path, html, *extra, cache=cache), api) == (0, [endpoint])
    assert len(uploads) == 1
    images = json.loads(cache_file.read_text(encoding="utf-8"))["images"]
    assert all(images[key] == good[key] for key in good if not key.startswith("tmp"))


def test_final_check_is_fast_on_4mb_image(monkeypatch, tmp_path, api, uploads):
    data = "data:image/png;base64," + "A" * 4_000_000
    start = time.monotonic()
    assert run_main(monkeypatch, tmp_path, f'<img src = "{data}">') == 1  # 整段 base64 留到最终检查
    assert run_main(monkeypatch, tmp_path, f'<img src="{data}"><code>&lt;img src="{data}"&gt;</code>') == 0
    assert time.monotonic() - start < 5


def test_publish_blog_all_reports_ghost_pushed_then_wechat_stopped(monkeypatch, capsys, tmp_path, api):
    """--all：Ghost 先推成功，微信因图片失败停下；输出要能看出两边各到哪一步。"""
    monkeypatch.setattr(pw, "multipart_upload", timeout)
    monkeypatch.setattr(publish_blog, "require_confirmation", lambda path: None)
    monkeypatch.setattr(publish_blog, "ensure_ghost_browser", lambda: None)
    order = []

    def fake_run(cmd, **kwargs):
        order.append(Path(cmd[1]).name)
        if order[-1] == "ghost_auto_publish.py":
            return subprocess.CompletedProcess(cmd, 0, stdout="   ID:     G1\n   URL:    https://ghost.test/p/1\n", stderr="")
        out, err = io.StringIO(), io.StringIO()
        with monkeypatch.context() as m, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            m.setattr(sys, "argv", [*cmd[1:], "--token", "fake"])
            with pytest.raises(SystemExit) as e:
                pw.main()
        return subprocess.CompletedProcess(cmd, e.value.code, stdout=out.getvalue(), stderr=err.getvalue())

    monkeypatch.setattr(subprocess, "run", fake_run)
    (tmp_path / "post.html").write_text(
        f'<div class="hero"><h1>t</h1></div><div class="page"><p>我叫 Eason</p><p><img src="{DATA}"></p></div>',
        encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["publish_blog.py", str(tmp_path / "post.html"), "--slug", "post", "--all"])
    with pytest.raises(SystemExit) as e:
        publish_blog.main()
    assert e.value.code == "❌ 微信草稿未推送，中止"  # sys.exit(字符串) → 打到 stderr，退出码 1
    assert order == ["ghost_auto_publish.py", "publish_wechat.py"]
    assert api == []
    out = capsys.readouterr().out
    assert out.index("✅ Ghost 完成 → 预览: https://ghost.test/p/1") < out.index("第 1 张内嵌图")
    assert "没有新建或更新微信草稿" in out


def test_large_base64_images_and_local_image(tmp_path, uploads):
    (tmp_path / "a.png").write_bytes(b"local")
    big = [bytes([n]) * 4_000_000 for n in (1, 2)]
    imgs = "".join(f'<img src="data:image/jpeg;base64,{base64.b64encode(b).decode()}">' for b in big)
    sample = f'<code>&lt;img src="data:image/png;base64,{"A" * 4_000_000}"&gt;</code>'
    start = time.monotonic()
    out = process(f'{imgs}{sample}<img src="a.png"><img src="https://x.test/b.png">', tmp_path)
    assert time.monotonic() - start < 5
    assert [data for _, data in uploads] == [*big, b"local"]
    assert out == f'<img src="{HTTPS}">' * 2 + sample + f'<img src="{CDN}"><img src="https://x.test/b.png">'
