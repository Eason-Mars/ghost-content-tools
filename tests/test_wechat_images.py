"""正文图片上传（#20，从线上版并入）。全程假上传，不联网。"""

import base64
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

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


def test_upload_exception_keeps_image_and_continues(monkeypatch, capsys, tmp_path):
    def broken_then_ok(url, file_path, field_name="media"):
        if Path(file_path).read_bytes() == b"fake image":
            raise OSError("timed out")
        return {"url": CDN}

    monkeypatch.setattr(pw, "multipart_upload", broken_then_ok)
    other = "data:image/jpeg;base64," + base64.b64encode(b"second").decode()
    out = process(f'<img src="{DATA}"><img src="{other}">', tmp_path)
    assert out == f'<img src="{DATA}"><img src="{HTTPS}">'
    assert "timed out" in capsys.readouterr().out


def test_upload_rejected_keeps_image(monkeypatch, tmp_path):
    monkeypatch.setattr(pw, "multipart_upload", lambda *a, **k: {"errcode": 40005})
    assert process(f'<img src="{DATA}">', tmp_path) == f'<img src="{DATA}">'


def test_unsupported_data_uri_kept_with_warning(capsys, tmp_path, uploads):
    html = '<img src="data:image/svg+xml;utf8,x">'
    assert process(html, tmp_path) == html
    assert uploads == []
    assert "Unsupported data URI" in capsys.readouterr().out


def test_unterminated_src_kept(tmp_path, uploads):
    html = f'<p>x</p><img src="{DATA}'
    assert process(html, tmp_path) == html
    assert uploads == []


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
