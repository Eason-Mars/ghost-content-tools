#!/usr/bin/env python3
"""
ghost_auto_publish.py — Ghost 自动发布（Session Auth，无 API Key，无浏览器依赖）

固化流程：
1. email + password → POST /ghost/api/admin/session/ → 拿 session cookie
2. 从 HTML 提取标题/标签/样式+正文（premailer inline CSS）
3. base64 图片 → POST /ghost/api/admin/images/upload/（携带 session cookie）→ 替换为 URL
4. mobiledoc HTML Card 创建；更新时自动检测 lexical/mobiledoc

用法:
  python3 ghost_auto_publish.py <html_file> --slug <short-slug> [--update POST_ID]            # 新建 = 草稿；更新 = 不改发布状态（默认）
  python3 ghost_auto_publish.py <html_file> --slug <short-slug> [--update POST_ID] --publish  # 正式发布

  除非显式加 --publish，脚本不改文章的发布状态。

环境变量（从 .env.ghost 自动加载）:
  GHOST_EMAIL     Ghost 账号邮箱（必填）
  GHOST_PASSWORD  Ghost 账号密码（必填）
  GHOST_URL       Ghost 站点根 URL（默认 https://eason.ghost.io）

注意：不需要 GHOST_ADMIN_KEY，session 登录方式完全免费，任何 Ghost 计划均可用。

历史:
  2026-05-09  改用 session auth（email+password），移除 JWT/GHOST_ADMIN_KEY 依赖
              （Admin API Custom Integration 需付费计划；session 方式免费）
  2026-04-29  改用 Ghost Admin API（REST + JWT），移除 Playwright/CDP 依赖
              （Chrome 147 + Playwright connect_over_cdp 在脚本环境完全 hang）
"""

import argparse
import base64
import json
import os
import re
import shlex
import sys
from http.client import responses
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _logger import get_logger

# Best-effort .env auto-load — keep optional so the script still runs
# in environments where python-dotenv isn't installed.
try:
    from dotenv import load_dotenv
    _repo_root = Path(__file__).resolve().parent.parent
    for _candidate in (_repo_root / ".env", _repo_root / ".env.ghost"):
        if _candidate.exists():
            load_dotenv(_candidate, override=False)
except Exception:
    pass

log = get_logger("ghost.publish")

DEFAULT_ADMIN_URL = "https://eason.ghost.io"
API_VERSION = "v5.0"
HTTP_TIMEOUT = 60
HTTP_TIMEOUT_UPLOAD = 120


class PublishError(RuntimeError):
    """本脚本自己写的报错，文字可以照常打印；其余异常只打印类型。"""


def _reason(e: Exception) -> str:
    return str(e) if isinstance(e, PublishError) else type(e).__name__


def extract_content(html_path: str) -> dict:
    """从博文 HTML 提取标题、样式+正文、标签、图片

    策略：用 premailer 把 CSS inline 到每个 HTML 元素，
    确保 Ghost HTML Card 渲染时不会 strip 掉样式。
    """
    try:
        html = Path(html_path).read_text(encoding='utf-8')
    except FileNotFoundError:
        log.error("HTML file not found: %s", html_path)
        sys.exit(1)

    # Title: try hero-title div first, then h1 inside hero/masthead, fallback to any h1, then <title>
    title_match = re.search(r'<div[^>]*class="hero-title"[^>]*>(.*?)</div>', html, re.DOTALL)
    if not title_match:
        title_match = re.search(r'class="(?:hero|masthead)"[^>]*>.*?<h1[^>]*>(.*?)</h1>', html, re.DOTALL)
    if not title_match:
        title_match = re.search(r'<h1[^>]*>(.*?)</h1>', html, re.DOTALL)
    if title_match:
        title = re.sub(r'<[^>]+>', '', title_match.group(1).strip())
    else:
        page_title_match = re.search(r'<title>(.*?)</title>', html)
        title = re.sub(r'\s*[|·]\s*20\d\d-\d\d-\d\d.*$', '', page_title_match.group(1)).strip() if page_title_match else "Untitled"

    # Tag from hero-label
    label_match = re.search(r'class="(?:hero-label|series)"[^>]*>(.*?)</div>', html, re.DOTALL)
    tag = re.sub(r'<[^>]+>', '', label_match.group(1).strip()) if label_match else ""
    if not tag or tag.upper() == tag:
        series_match = re.search(r'class="series"[^>]*>(.*?)</div>', html, re.DOTALL)
        if series_match:
            tag = re.sub(r'<[^>]+>', '', series_match.group(1).strip())

    # Inline CSS into elements (Ghost HTML Card strips <style> tags)
    try:
        from premailer import transform
        inlined_html = transform(
            html,
            remove_classes=False,
            strip_important=False,
            allow_network=False,
            disable_link_rewrites=True,
            cssutils_logging_level=40,
        )
    except Exception as e:
        print(f"  ⚠️  premailer failed ({e}), falling back to raw HTML")
        inlined_html = html

    body_match = re.search(r'<body[^>]*>(.*)</body>', inlined_html, re.DOTALL)
    body = body_match.group(1).strip() if body_match else inlined_html

    # Strip residual <style> blocks (already inlined)
    body = re.sub(r'<style[^>]*>.*?</style>', '', body, flags=re.DOTALL)

    # Strip Ghost-only / template-only blocks
    try:
        from bs4 import BeautifulSoup as _BS
        _soup = _BS(body, 'html.parser')
        for cls in ['x-box', 'site-footer']:
            for el in _soup.find_all(class_=cls):
                el.decompose()
        body = str(_soup)
    except Exception as e:
        log.warning("BeautifulSoup parsing failed (%s); skipping decompose, using raw body", e)

    # Extract base64 images and replace with placeholders
    img_data_list = []

    def replace_b64_img(match):
        full_tag = match.group(0)
        src_match = re.search(r'src="(data:image/[^"]+)"', full_tag)
        if src_match and len(src_match.group(1)) > 50000:
            img_data_list.append(src_match.group(1))
            return '<!-- IMG_PLACEHOLDER -->'
        return full_tag

    body = re.sub(r'<img[^>]*src="data:image/[^"]*"[^>]*/?\s*>', replace_b64_img, body)

    return {
        "title": title,
        "tag": tag,
        "html": body,
        "img_data_list": img_data_list,
    }


# ── Ghost Admin API client（Session Auth）────────────────────────────────

def _api_url(base: str, path: str) -> str:
    return f"{base.rstrip('/')}/ghost/api/admin/{path.lstrip('/')}"


def _status(resp: requests.Response) -> str:
    """状态码 + 标准错误类型；Ghost 接口报错只用它，不拼服务端正文。"""
    return f"{resp.status_code} {responses.get(resp.status_code, 'Unknown')}"


def _ghost_login(base_url: str, otp: str = "", otp_hint: str = "") -> requests.Session:
    """用 email + password 登录 Ghost，返回带 session cookie 的 requests.Session。

    Ghost Admin API session auth（免费，无需 Custom Integration）：
    POST /ghost/api/admin/session/ → 响应头 set-cookie: ghost-admin-api-session=...
    后续所有请求携带此 cookie + Accept-Version header 即可。

    如果 Ghost 检测到新设备并触发 2FA，需传入 otp（6位验证码）；otp_hint 是报错里给出的重跑命令。
    2FA 流程：先登录拿到 cookie，再 PUT /ghost/api/admin/session/verify/ 提交验证码。
    """
    email = os.environ.get("GHOST_EMAIL", "").strip()
    password = os.environ.get("GHOST_PASSWORD", "").strip()
    if not email or not password:
        raise PublishError(
            "GHOST_EMAIL 或 GHOST_PASSWORD 未配置。"
            "请在 .env.ghost 中设置（无需 Admin API Key）。"
        )

    session = requests.Session()
    session.headers.update({"Accept-Version": API_VERSION, "Origin": base_url})

    login_url = _api_url(base_url, "session/")
    resp = session.post(
        login_url,
        json={"username": email, "password": password},
        headers={"Content-Type": "application/json"},
        timeout=HTTP_TIMEOUT,
    )

    # 2FA 触发：Ghost 返回 403 + Needs2FAError，需要提交验证码
    if resp.status_code == 403:
        body_text = resp.text or ""
        if "2FA" in body_text or "verify" in body_text.lower():
            if not otp:
                raise PublishError(
                    f"Ghost 登录需要两步验证（{_status(resp)}）。取得验证码后，替换下面命令末尾再运行：\n{otp_hint}"
                )
            # 提交 OTP：PUT /ghost/api/admin/session/verify/
            verify_url = _api_url(base_url, "session/verify/")
            v_resp = session.put(
                verify_url,
                json={"token": otp},
                headers={"Content-Type": "application/json"},
                timeout=HTTP_TIMEOUT,
            )
            if not v_resp.ok:
                raise PublishError(f"Ghost 两步验证失败（{_status(v_resp)}）。请用最新的验证码，替换下面命令末尾再运行：\n{otp_hint}")
            log.info("Ghost 2FA 验证成功")
        else:
            raise PublishError(f"Ghost login failed ({_status(resp)})")
    elif not resp.ok:
        raise PublishError(f"Ghost login failed ({_status(resp)})")

    # 验证 cookie 是否存在
    if not session.cookies.get("ghost-admin-api-session"):
        raise PublishError("Ghost login OK but no session cookie returned — check credentials")

    log.info("Ghost session auth OK")
    return session


def _api_call(method: str, url: str, session: requests.Session, *, expect_json: bool = True, timeout: int = HTTP_TIMEOUT, **kwargs) -> dict:
    resp = session.request(method, url, timeout=timeout, **kwargs)
    if not resp.ok:
        raise PublishError(f"Ghost API {method} {url} → {_status(resp)}")
    if not expect_json:
        return {}
    try:
        return resp.json()
    except ValueError as e:
        raise PublishError(f"Ghost API {method} {url} returned non-JSON ({_status(resp)})") from e


def upload_image_bytes(base_url: str, session: requests.Session, data: bytes, filename: str, mime: str) -> str:
    url = _api_url(base_url, "images/upload/")
    files = {"file": (filename, data, mime)}
    fields = {"ref": filename}
    resp = session.post(url, files=files, data=fields, timeout=HTTP_TIMEOUT_UPLOAD)
    if not resp.ok:
        raise PublishError(f"Ghost image upload {filename} → {_status(resp)}")
    payload = resp.json()
    if not payload.get("images") or not payload["images"][0].get("url"):
        raise PublishError(f"Ghost image upload {filename} returned no URL ({_status(resp)})")
    return payload["images"][0]["url"]


def upload_image_b64(base_url: str, session: requests.Session, data_uri: str, index: int) -> str:
    if "," not in data_uri:
        raise PublishError(f"Image #{index}: data URI missing comma separator")
    mime = "image/jpeg" if "image/jpeg" in data_uri else "image/png"
    ext = "jpg" if mime == "image/jpeg" else "png"
    img_bytes = base64.b64decode(data_uri.split(",", 1)[1])
    return upload_image_bytes(base_url, session, img_bytes, f"upload_{index}.{ext}", mime)


def upload_local_image(base_url: str, session: requests.Session, file_path: str) -> str:
    p = Path(file_path)
    ext = p.suffix.lstrip(".").lower()
    mime = "image/jpeg" if ext in ("jpg", "jpeg") else f"image/{ext}"
    return upload_image_bytes(base_url, session, p.read_bytes(), p.name, mime)


def get_post(base_url: str, session: requests.Session, post_id: str, *, formats: str = "mobiledoc,lexical") -> dict:
    url = _api_url(base_url, f"posts/{post_id}/?formats={formats}")
    payload = _api_call("GET", url, session)
    if not payload.get("posts"):
        raise PublishError(f"Post {post_id} not found")
    return payload["posts"][0]


def create_post(base_url: str, session: requests.Session, post: dict) -> dict:
    url = _api_url(base_url, "posts/")
    payload = _api_call(
        "POST", url, session,
        json={"posts": [post]},
        headers={"Content-Type": "application/json"},
    )
    return payload["posts"][0]


def update_post(base_url: str, session: requests.Session, post_id: str, post: dict) -> dict:
    url = _api_url(base_url, f"posts/{post_id}/")
    payload = _api_call(
        "PUT", url, session,
        json={"posts": [post]},
        headers={"Content-Type": "application/json"},
    )
    return payload["posts"][0]


# ── Orchestration ─────────────────────────────────────────────────────────

def publish(html_path: str, slug: str = None, do_publish: bool = False, update_id: str = None, otp: str = "") -> dict:
    base_url = os.environ.get("GHOST_URL", os.environ.get("GHOST_ADMIN_URL", DEFAULT_ADMIN_URL)).strip() or DEFAULT_ADMIN_URL
    print(f"🔑 Logging in to Ghost: {base_url}")
    retry = ["python3", str(Path(__file__).resolve()), str(Path(html_path).resolve())]
    retry += (["--slug", slug] if slug else []) + (["--update", update_id] if update_id else [])
    otp_hint = f"  {shlex.join(retry)} --draft --otp 6位验证码"
    session = _ghost_login(base_url, otp=otp, otp_hint=otp_hint)

    content = extract_content(html_path)
    # 压成一行：标题、标签里的换行不能造出一行假的 GHOST_POST_ID=
    print(f"📝 Title: {' '.join(content['title'].split())}")
    print(f"🏷️  Tag: {' '.join(content['tag'].split())}")
    print(f"🖼️  Images: {len(content['img_data_list'])}")

    uploaded_urls = []
    for i, data_uri in enumerate(content["img_data_list"]):
        url = upload_image_b64(base_url, session, data_uri, i + 1)
        uploaded_urls.append(url)
        print(f"  ✅ Image {i+1}: {url}")

    html_content = content["html"]
    for url in uploaded_urls:
        if url and "<!-- IMG_PLACEHOLDER -->" in html_content:
            img_tag = (
                f'<img src="{url}" alt="" '
                f'style="max-width:100%;border-radius:6px;'
                f'box-shadow:0 2px 12px rgba(0,0,0,0.12);" />'
            )
            html_content = html_content.replace("<!-- IMG_PLACEHOLDER -->", img_tag, 1)

    mobiledoc = json.dumps({
        "version": "0.3.1",
        "atoms": [],
        "cards": [["html", {"html": html_content, "cardWidth": "wide"}]],
        "markups": [],
        "sections": [[10, 0]],
    })

    if update_id:
        existing = get_post(base_url, session, update_id)
        if not existing.get("status"):
            raise PublishError(f"读不到文章 {update_id} 的原状态，没有更新")
        post_format = "lexical" if existing.get("lexical") else "mobiledoc"
        print(f"📦 Post format: {post_format}")
        payload = {
            "title": content["title"],
            "tags": [{"name": content["tag"]}] if content["tag"] else [],
            "updated_at": existing["updated_at"],
        }
        # 更新只有 updated_at 必填，不发 status 就保持原状态（docs.ghost.org/admin-api/posts/updating-a-post）
        if do_publish:
            payload["status"] = "published"
        if slug:
            payload["slug"] = slug
        if post_format == "lexical":
            payload["lexical"] = json.dumps({
                "root": {
                    "children": [{
                        "type": "html", "version": 1,
                        "html": html_content, "cardWidth": "wide",
                    }],
                    "direction": None, "format": "", "indent": 0,
                    "type": "root", "version": 1,
                }
            })
            payload["mobiledoc"] = None
        else:
            payload["mobiledoc"] = mobiledoc
        result = update_post(base_url, session, update_id, payload)
    else:
        payload = {
            "title": content["title"],
            "mobiledoc": mobiledoc,
            "status": "published" if do_publish else "draft",
            "tags": [{"name": content["tag"]}] if content["tag"] else [],
        }
        if slug:
            payload["slug"] = slug
        result = create_post(base_url, session, payload)

    if not result.get("id"):
        raise PublishError("Ghost 没有返回文章 ID，请到 Ghost 后台确认")

    out = {
        "ok": True,
        "id": result.get("id"),
        "slug": result.get("slug"),
        "url": result.get("url"),
        "status": result.get("status") or payload.get("status") or existing["status"],
    }

    print(f"\n{'🟢 Published' if do_publish else '📋 Updated' if update_id else '📋 Draft created'}")
    print(f"GHOST_POST_ID={out['id']}")  # 机器标记：publish_blog.py 只认这一行
    print(f"   ID:     {out['id']}")
    print(f"   URL:    {out['url']}")
    print(f"   Slug:   {out['slug']}")
    print(f"   Status: {out['status']}")

    # Supabase content_posts write — failure must surface (RECENT OUTPUT 数据源不能静默)
    from supabase_writer import write_content_post
    _html_text = Path(html_path).read_text(encoding="utf-8")
    _word_count = len(re.sub(r"<[^>]+>", "", _html_text).split())
    write_content_post({
        "ghost_id": out["id"],
        "ghost_slug": out["slug"],
        "ghost_url": out["url"],
        "title": content.get("title", ""),
        "status": out["status"],
        "platform": "ghost",
        "html_file": str(html_path),
        "word_count": _word_count,
        "agent": "insight",
    })

    if do_publish and out.get("id"):
        try:
            verify_post = get_post(base_url, session, out["id"], formats="html")
            verify_html = verify_post.get("html") or ""
            verify = {
                "htmlLength": len(verify_html),
                "hasCustomStyle": ("8B3A2A" in verify_html) or ("hero" in verify_html),
                "hasImages": len(re.findall(r"<img", verify_html)),
            }
            print("\n🔍 Verification:")
            print(f"   HTML length: {verify['htmlLength']} chars")
            print(f"   Custom style: {'✅' if verify['hasCustomStyle'] else '⚠️ NOT FOUND'}")
            print(f"   Images: {verify['hasImages']}")
            if verify["htmlLength"] < 100:
                print("   ⚠️ WARNING: Content appears empty! Check post format (mobiledoc vs lexical).")
        except Exception as e:
            log.warning("文章已发布，但发布后核对没有完成（%s），请到 Ghost 后台确认正文", _reason(e))

    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Ghost Auto Publish（账号会话登录，需要环境变量 GHOST_EMAIL、GHOST_PASSWORD）",
                                     allow_abbrev=False)  # --pub 之类的缩写不能当成 --publish
    parser.add_argument("html_file", help="Blog HTML file path")
    parser.add_argument("--slug", help="Custom short slug")
    parser.add_argument("--otp", default="", help="Ghost 2FA 6-digit verification code (if required)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--draft", action="store_true", help="Same as default: new post = draft, update = status unchanged")
    mode.add_argument("--publish", action="store_true", help="Publish for real (the only way this script changes status)")
    parser.add_argument("--update", metavar="POST_ID", help="Update existing post by ID (status unchanged unless --publish)")
    args = parser.parse_args()

    if not Path(args.html_file).exists():
        print(f"❌ File not found: {args.html_file}")
        sys.exit(1)

    try:
        publish(args.html_file, slug=args.slug, do_publish=args.publish, update_id=args.update, otp=args.otp)
    except Exception as e:
        print(f"\n❌ {_reason(e)}")
        log.error("publish failed: %s", _reason(e))
        sys.exit(1)
