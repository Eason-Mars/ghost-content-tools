#!/usr/bin/env python3
"""
WeChat Official Account Publisher v3.0
Usage:
  Single article:
    python3 publish_wechat.py <html_or_md_file> --title "标题" [--author "作者"] [--cover cover.jpg] [--digest "摘要"] [--draft] [--publish] [--force-new] [--update MEDIA_ID]

  Multi-article (最多8篇):
    python3 publish_wechat.py --mode multi <file1> <file2> ... [--draft] [--publish] [--force-new]

升级内容 (v3.0):
- 多图文消息支持（--mode multi）：接受多个 HTML 文件，缺标题从 <h1>/<title> 提取，缺封面自动生成
- 图片缓存：.wechat_cache.json 记录已上传图片，避免重复上传
- 草稿幂等更新：首次创建后存 media_id，后续自动更新同一草稿
- --force-new：忽略缓存，强制创建新草稿
- --update：指定 media_id 直接更新
- 内容图片自动上传：扫描 HTML 中的本地图片，上传后替换 src
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.request
import urllib.parse
import urllib.error
from pathlib import Path
import mimetypes
import uuid
import html as html_module
import hashlib
from datetime import datetime
from html.parser import HTMLParser

# ── Config ───────────────────────────────────────────────��──────────────
# ENV_FILE resolution order:
#   1. $GHOST_ENV_FILE (explicit override — set this when running from a
#      different workspace that reuses a shared .env.wechat)
#   2. <repo-root>/.env.wechat (default, local to this repo)
ENV_FILE = Path(os.environ.get("GHOST_ENV_FILE") or (Path(__file__).parent.parent / ".env.wechat"))
CACHE_FILE = ".wechat_cache.json"  # 相对于文章目录

def load_env():
    """Load credentials from .env.wechat"""
    env = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env.get("WECHAT_APP_ID"), env.get("WECHAT_APP_SECRET")


def require_credentials():
    """读凭证，缺任何一项就退出（码 1），必须在取 token 之前调用"""
    app_id, app_secret = load_env()
    if not app_id or not app_secret:
        print("❌ Missing WECHAT_APP_ID/WECHAT_APP_SECRET in .env.wechat", file=sys.stderr)
        sys.exit(1)
    return app_id, app_secret


# ── 动笔前确认检查（#18）─────────────────────────────────────────────────
CONFIRM_HELP = """推草稿（新建或更新）前，交给本脚本的文件旁必须有确认记录，缺文件或缺字段就不推，没有跳过参数。
文件名：该文件名去掉 .wechat.html / .html / .htm / .md，加 .confirm.json，放在同一目录；
  例 post.wechat.html、post.md → post.confirm.json
内容（四项都必填，都是字符串；消息编号只含数字，时间带时区）：
  {"thesis": "一句话主旨", "opening": "开头样稿",
   "approved_message_id": "12345", "approved_at": "2027-01-01T12:00:00+09:00"}
  approved_message_id 是 Eason 认可的那条消息的编号，approved_at 是认可时间"""
CONFIRM_FIELDS = ("thesis", "opening", "approved_message_id", "approved_at")


def confirm_path(manuscript):
    """最终交给本脚本的文件对应的确认记录路径"""
    path = Path(manuscript).resolve()
    return path.with_name(re.sub(r"(\.wechat\.html|\.html?|\.md)$", "", path.name) + ".confirm.json")


def valid_confirm_field(key, value):
    """字段是否有效：非空字符串；消息编号只含数字；时间带时区"""
    if not isinstance(value, str) or not value.strip():
        return False
    if key == "approved_message_id":
        return re.fullmatch(r"[0-9]+", value) is not None
    if key == "approved_at":
        try:
            # Python 3.9 的 fromisoformat 不认结尾的 Z
            return datetime.fromisoformat(re.sub(r"Z$", "+00:00", value)).tzinfo is not None
        except ValueError:
            return False
    return True


def require_confirmation(manuscript):
    """没有完整的确认记录就退出（码 1），必须在取 token、传图之前调用"""
    path = confirm_path(manuscript)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            raise ValueError("不是 JSON 对象")
    except FileNotFoundError:
        problem = "缺确认记录"
    except (OSError, ValueError) as e:
        problem = f"确认记录读不了（{e}）"
    else:
        invalid = [k for k in CONFIRM_FIELDS if not valid_confirm_field(k, record.get(k))]
        if not invalid:
            return
        problem = f"确认记录缺字段或格式不对 {', '.join(invalid)}"
    print(f"❌ {problem}：{path}\n先把一句话主旨和开头样稿发给 Eason 确认，再推草稿。\n\n{CONFIRM_HELP}",
          file=sys.stderr)
    sys.exit(1)


# ── Cache Management ────────────────────────────────────────────────────
def get_cache_path(article_dir):
    """获取缓存文件路径"""
    return Path(article_dir) / CACHE_FILE


def load_cache(article_dir):
    """加载缓存"""
    cache_path = get_cache_path(article_dir)
    if cache_path.exists():
        try:
            return json.loads(cache_path.read_text(encoding="utf-8"))
        except:
            pass
    return {"images": {}, "thumb_media_id": None, "draft_media_id": None}


def save_cache(article_dir, cache):
    """保存缓存"""
    cache_path = get_cache_path(article_dir)
    cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")


def get_file_hash(file_path):
    """计算文件 MD5 哈希"""
    return hashlib.md5(Path(file_path).read_bytes()).hexdigest()


# ── Token Cache ─────────────────────────────────────────────────────────
TOKEN_CACHE = Path("/tmp/wechat_token.json")

def get_access_token(app_id, app_secret, force=False):
    """Get access token with caching (2h TTL)"""
    if not force and TOKEN_CACHE.exists():
        cache = json.loads(TOKEN_CACHE.read_text())
        if cache.get("expires_at", 0) > time.time() + 300:
            return cache["access_token"]
    
    url = (
        f"https://api.weixin.qq.com/cgi-bin/token?"
        f"grant_type=client_credential&appid={app_id}&secret={app_secret}"
    )
    resp = json.loads(urllib.request.urlopen(url, timeout=15).read())
    if "access_token" not in resp:
        print(f"❌ Token error: {resp}", file=sys.stderr)
        sys.exit(1)
    
    cache = {
        "access_token": resp["access_token"],
        "expires_at": time.time() + resp.get("expires_in", 7200),
    }
    TOKEN_CACHE.write_text(json.dumps(cache))
    return cache["access_token"]


# ── Multipart Upload Helper ─────────────────────────────────────────────
def multipart_upload(url, file_path, field_name="media"):
    """Upload file via multipart/form-data"""
    boundary = f"----WebKitFormBoundary{uuid.uuid4().hex[:16]}"
    
    file_path = Path(file_path)
    mime_type = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
    file_data = file_path.read_bytes()
    
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field_name}"; filename="{file_path.name}"\r\n'
        f"Content-Type: {mime_type}\r\n\r\n"
    ).encode() + file_data + f"\r\n--{boundary}--\r\n".encode()
    
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    resp = json.loads(urllib.request.urlopen(req, timeout=30).read())
    return resp


# ── Media Upload ────────────────────────────────────────────────────────
def upload_thumb(token, image_path, cache, article_dir):
    """Upload cover image as permanent material → thumb_media_id（带缓存）"""
    file_hash = get_file_hash(image_path)
    
    # 检查缓存
    if cache.get("thumb_hash") == file_hash and cache.get("thumb_media_id"):
        print(f"✅ Cover cached: {cache['thumb_media_id']}")
        return cache["thumb_media_id"]
    
    url = (
        f"https://api.weixin.qq.com/cgi-bin/material/add_material?"
        f"access_token={token}&type=thumb"
    )
    resp = multipart_upload(url, image_path)
    if "media_id" not in resp:
        print(f"❌ Thumb upload error: {resp}", file=sys.stderr)
        sys.exit(1)
    
    # 更新缓存
    cache["thumb_media_id"] = resp["media_id"]
    cache["thumb_hash"] = file_hash
    save_cache(article_dir, cache)
    
    print(f"✅ Cover uploaded: {resp['media_id']}")
    return resp["media_id"]


def is_http_url(value):
    """有主机名的 http(s) 地址"""
    try:
        parts = urllib.parse.urlsplit(value)
        return parts.scheme in ("http", "https") and bool(parts.hostname)
    except (ValueError, TypeError, AttributeError):  # 解析不了，或不是字符串
        return False


def src_label(src):
    """报错时显示的图片地址；base64 太长，截短并带指纹，同一张图在各条提示里对得上"""
    return src if len(src) <= 80 else f"{src[:30]}…（指纹 {hashlib.md5(src.encode()).hexdigest()[:8]}）"


def upload_content_image(token, image_path, cache, article_dir):
    """Upload inline image for article content → url（带缓存）"""
    file_hash = get_file_hash(image_path)
    cache_key = str(Path(image_path).name)
    
    # 检查缓存
    cached = cache.get("images", {}).get(cache_key, {})
    if cached.get("hash") == file_hash and is_http_url(cached.get("url")):
        cached_url = cached["url"]
        print(f"✅ Image cached: {cached_url[:60]}...")
        return cached_url
    
    url = (
        f"https://api.weixin.qq.com/cgi-bin/media/uploadimg?"
        f"access_token={token}"
    )
    resp = multipart_upload(url, image_path)
    if not is_http_url(resp.get("url")):
        raise RuntimeError(f"微信没有返回可用的图片地址 {resp}")
    
    # 更新缓存
    if "images" not in cache:
        cache["images"] = {}
    cache["images"][cache_key] = {"hash": file_hash, "url": resp["url"]}
    save_cache(article_dir, cache)
    
    print(f"✅ Image uploaded: {resp['url'][:60]}...")
    return resp["url"]


def process_content_images(token, content, article_dir, cache):
    """扫描 HTML 中的本地图片，上传后替换 src

    使用字符串扫描代替 re.sub，避免 Python 正则在超长 base64 属性上的灾难性回溯。
    只处理真实标签里的独立 src 属性；data-src 和转义的代码示例（&lt;img ...&gt;）原样不动。
    传不上去的只打印原因、保留原 src；停不停由 require_uploaded_images 决定。
    """
    import base64 as b64mod
    import tempfile

    result = []
    i = 0
    data_src = re.compile(r'(?<=\s)src=(["\'])data:image/', re.IGNORECASE)

    while i < len(content):
        found = data_src.search(content, i)
        if not found:
            result.append(content[i:])
            break
        pos, quote = found.start(), found.group(1)

        result.append(content[i:pos])

        src_start = pos + 5  # src= + quote = 5 chars
        tag_start = content.rfind('<', 0, pos)
        if tag_start == -1 or content.rfind('>', tag_start, pos) != -1:  # 不在标签内
            result.append(content[pos:src_start])
            i = src_start
            continue

        end = content.find(quote, src_start)
        if end == -1:
            result.append(content[pos:])
            break

        src = content[src_start:end]
        full_attr = content[pos:end+1]

        m = re.match(r'data:image/(\w+);base64,(.+)', src, re.DOTALL)
        if not m:
            print(f"⚠️ 图片没传上 {src_label(src)}：不支持的格式", file=sys.stderr)
            result.append(full_attr)
            i = end + 1
            continue

        ext = m.group(1).replace('jpeg', 'jpg')
        b64data = m.group(2)
        content_hash = hashlib.md5(b64data.encode()).hexdigest()[:16]
        cache_key = f"b64_{content_hash}.{ext}"

        cached = cache.get("images", {}).get(cache_key, {})
        if cached.get("hash") == content_hash and is_http_url(cached.get("url")):
            cached_url = cached["url"]
            print(f"✅ Base64 image cached: {cached_url[:60]}...")
            result.append(f'{content[pos:src_start]}{cached_url.replace("http://", "https://")}{quote}')
            i = end + 1
            continue

        tmp_path = Path(tempfile.mktemp(suffix=f'.{ext}'))
        try:
            tmp_path.write_bytes(b64mod.b64decode(b64data))
            new_url = upload_content_image(token, tmp_path, cache, article_dir)
            cache["images"][cache_key] = {"hash": content_hash, "url": new_url}
            save_cache(article_dir, cache)
            result.append(f'{content[pos:src_start]}{new_url.replace("http://", "https://")}{quote}')
        except Exception as e:
            print(f"⚠️ 图片没传上 {src_label(src)}：{e}", file=sys.stderr)
            result.append(full_attr)
        finally:
            tmp_path.unlink(missing_ok=True)

        i = end + 1

    processed = ''.join(result)

    # 处理本地路径图片（非 base64）
    def replace_local_image(match):
        full_match = match.group(0)
        src_val = match.group(1)
        if src_val.lower().startswith(('http://', 'https://', '//', 'data:')):
            return full_match
        img_path = Path(src_val) if src_val.startswith('/') else Path(article_dir) / src_val
        try:
            new_url = upload_content_image(token, img_path, cache, article_dir)
        except Exception as e:
            print(f"⚠️ 图片没传上 {src_label(src_val)}：{e}", file=sys.stderr)
            return full_match
        return full_match.replace(src_val, new_url)

    local_pattern = re.compile(r'<img[^>]*\ssrc=["\']([^"\']+)["\']', re.IGNORECASE)
    return local_pattern.sub(replace_local_image, processed)


class ImgSrcCheck(HTMLParser):
    """记下 src 不是 http(s) 地址的 <img>"""

    def __init__(self):
        super().__init__()
        self.count = 0
        self.bad = []

    def handle_starttag(self, tag, attrs):
        if tag != "img":
            return
        self.count += 1
        src = next((value for name, value in attrs if name == "src"), None)  # 属性重复时以第一个为准
        if not is_http_url(src):
            self.bad.append(f"第 {self.count} 个 <img>：" + (f"src 是 {src_label(src)}" if src else "src 缺失或为空"))


def require_uploaded_images(content):
    """最终检查：正文里有 <img> 的 src 不是 http(s) 地址就列出并退出（码 1）。停不停只由这里决定，必须在新建、更新草稿之前调用"""
    checker = ImgSrcCheck()
    checker.feed(content)
    if "<img" in checker.rawdata.lower():  # 读到结尾还没闭合的标签，解析器不会报出来
        checker.bad.append(f"第 {checker.count + 1} 个 <img>：标签没写完整（引号或尖括号没闭合）")
    if checker.bad:
        print(f"❌ {len(checker.bad)} 个 <img> 的图片地址不能用，没有新建或更新微信草稿（没传上的原因见上面的 ⚠️）：", file=sys.stderr)
        for item in checker.bad:
            print(f"   - {item}", file=sys.stderr)
        sys.exit(1)


# ── Content Processing ──────────────────────────────────────────────────
def read_content(file_path, token=None, article_dir=None, cache=None):
    """Read content file (HTML or Markdown)"""
    path = Path(file_path)
    text = path.read_text(encoding="utf-8")

    if path.suffix in (".html", ".htm"):
        content = text
    else:
        # Markdown → 使用 wechat_formatter 转换
        try:
            from wechat_formatter import md_to_wechat
            content = md_to_wechat(text)
        except ImportError:
            print("❌ wechat_formatter.py not found", file=sys.stderr)
            sys.exit(1)

    # 处理内容中的本地图片
    if token and article_dir and cache:
        content = process_content_images(token, content, article_dir, cache)
    require_uploaded_images(content)

    return content


def extract_title_from_html(html_content):
    """从 HTML 中提取标题：优先 <h1>，其次 <title>"""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html_content, 'html.parser')

    # 优先 <h1>
    h1 = soup.find('h1')
    if h1:
        return h1.get_text().strip()

    # 其次 <title>
    title = soup.find('title')
    if title:
        return title.get_text().strip()

    return "未命名文章"


# ── Generate Default Cover ──────────────────────────────────────────────
def generate_default_cover(title):
    """Generate a simple cover image using PIL"""
    cover_path = Path("/tmp/wechat_cover.jpg")
    
    try:
        from PIL import Image, ImageDraw, ImageFont
        
        # 2.35:1 ratio (WeChat recommended)
        img = Image.new("RGB", (900, 383), color=(139, 58, 42))  # #8B3A2A
        draw = ImageDraw.Draw(img)
        
        # Try to find a CJK font
        font_paths = [
            "/System/Library/Fonts/PingFang.ttc",
            "/System/Library/Fonts/STHeiti Light.ttc",
            "/System/Library/Fonts/Hiragino Sans GB.ttc",
        ]
        font = None
        for fp in font_paths:
            if os.path.exists(fp):
                try:
                    font = ImageFont.truetype(fp, 36)
                    break
                except:
                    pass
        if font is None:
            font = ImageFont.load_default()
        
        # Draw title text centered
        max_chars = 16
        lines = []
        for i in range(0, len(title), max_chars):
            lines.append(title[i:i+max_chars])
        
        y_start = (383 - len(lines) * 50) // 2
        for i, line in enumerate(lines):
            bbox = draw.textbbox((0, 0), line, font=font)
            w = bbox[2] - bbox[0]
            x = (900 - w) // 2
            draw.text((x, y_start + i * 50), line, fill="white", font=font)
        
        # Add author line
        try:
            small_font = ImageFont.truetype(font_paths[0], 20) if os.path.exists(font_paths[0]) else font
        except:
            small_font = font
        author_text = "Eason Zhang"
        bbox = draw.textbbox((0, 0), author_text, font=small_font)
        aw = bbox[2] - bbox[0]
        draw.text(((900 - aw) // 2, 330), author_text, fill=(197, 150, 58), font=small_font)
        
        img.save(str(cover_path), "JPEG", quality=90)
        print(f"✅ Cover generated: {cover_path}")
        return cover_path
        
    except ImportError:
        print("❌ PIL not available, please provide a cover image with --cover", file=sys.stderr)
        sys.exit(1)


# ── Draft / Publish ─────────────────────────────────────────────────────
def create_draft(token, articles_list):
    """
    Create article draft(s)
    articles_list: list of dict with keys: title, author, digest, content, thumb_media_id
    """
    url = f"https://api.weixin.qq.com/cgi-bin/draft/add?access_token={token}"

    # 格式化为微信 API 需要的格式
    formatted_articles = []
    for art in articles_list:
        formatted_articles.append({
            "title": art["title"],
            "author": art["author"],
            "digest": art["digest"][:120] if art["digest"] else "",
            "content": art["content"],
            "thumb_media_id": art["thumb_media_id"],
            "need_open_comment": 1,
            "only_fans_can_comment": 0,
        })

    data = json.dumps({"articles": formatted_articles}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    resp = json.loads(urllib.request.urlopen(req, timeout=30).read())

    if "media_id" not in resp:
        print(f"❌ Draft error: {resp}", file=sys.stderr)
        sys.exit(1)

    print(f"✅ Draft created: {resp['media_id']} ({len(formatted_articles)} articles)")
    return resp["media_id"]


def update_draft(token, media_id, title, content, thumb_media_id, author="Eason", digest=""):
    """Update existing draft（幂等更新）"""
    url = f"https://api.weixin.qq.com/cgi-bin/draft/update?access_token={token}"
    
    article = {
        "title": title,
        "author": author,
        "digest": digest[:120] if digest else "",
        "content": content,
        "thumb_media_id": thumb_media_id,
        "need_open_comment": 1,
        "only_fans_can_comment": 0,
    }
    
    data = json.dumps({
        "media_id": media_id,
        "index": 0,  # 更新第一篇文章
        "articles": article,
    }, ensure_ascii=False).encode("utf-8")
    
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    resp = json.loads(urllib.request.urlopen(req, timeout=30).read())
    
    if resp.get("errcode", 0) != 0:
        print(f"❌ Draft update error: {resp}", file=sys.stderr)
        # 如果更新失败（比如草稿已删除），返回 None 让调用方创建新草稿
        return None
    
    print(f"✅ Draft updated: {media_id}")
    return media_id


def publish_draft(token, media_id):
    """Publish from draft"""
    url = f"https://api.weixin.qq.com/cgi-bin/freepublish/submit?access_token={token}"
    data = json.dumps({"media_id": media_id}).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    resp = json.loads(urllib.request.urlopen(req, timeout=30).read())
    
    if resp.get("errcode", 0) != 0 and "publish_id" not in resp:
        print(f"❌ Publish error: {resp}", file=sys.stderr)
        sys.exit(1)
    
    print(f"✅ Published! publish_id: {resp.get('publish_id', 'N/A')}")
    return resp


# ── Main ────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="WeChat Official Account Publisher v3.0", epilog=CONFIRM_HELP,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="+", help="HTML or Markdown file(s) to publish")
    parser.add_argument("--mode", choices=["single", "multi"], default="single", help="Single or multi-article mode")
    parser.add_argument("--title", help="Article title (single mode only, required if mode=single)")
    parser.add_argument("--author", default="Eason", help="Author name")
    parser.add_argument("--cover", help="Cover image path (single mode only, auto-generated if omitted)")
    parser.add_argument("--digest", default="", help="Article summary (single mode only, ≤120 chars)")
    parser.add_argument("--draft", action="store_true", help="Create draft only (default)")
    parser.add_argument("--publish", action="store_true", help="Publish immediately")
    parser.add_argument("--force-new", action="store_true", help="Ignore cache, create new draft")
    parser.add_argument("--update", metavar="MEDIA_ID", help="Update existing draft by media_id (single mode only)")
    parser.add_argument("--token", help="Override access token")
    args = parser.parse_args()

    # 校验参数
    if args.mode == "single":
        if not args.title:
            parser.error("--title is required in single mode")
        if len(args.files) > 1:
            parser.error("Single mode accepts only one file")
    else:  # multi
        if len(args.files) > 8:
            parser.error("Multi mode supports up to 8 articles")
        if args.update:
            parser.error("--update is not supported in multi mode")

    for f in args.files:
        require_confirmation(f)

    app_id, app_secret = require_credentials()

    # 确定文章目录（用第一篇文章的目录）
    article_dir = Path(args.files[0]).parent.resolve()

    # 加载缓存
    cache = load_cache(article_dir) if not args.force_new else {"images": {}}

    # 1. Get token
    token = args.token or get_access_token(app_id, app_secret)
    print(f"🔑 Token OK")

    if args.mode == "single":
        # === Single article mode ===
        # 2. Read & convert content（同时处理内容图片）
        content = read_content(args.files[0], token, article_dir, cache)
        print(f"📄 Content loaded ({len(content)} chars)")

        # 3. Upload cover
        if args.cover:
            cover_path = Path(args.cover)
        else:
            cover_path = generate_default_cover(args.title)
        thumb_media_id = upload_thumb(token, cover_path, cache, article_dir)

        # 4. Create or update draft
        existing_media_id = args.update or (cache.get("draft_media_id") if not args.force_new else None)

        if existing_media_id:
            # 尝试更新现有草稿
            media_id = update_draft(
                token, existing_media_id, args.title, content, thumb_media_id,
                author=args.author, digest=args.digest,
            )
            if media_id is None:
                # 更新失败，创建新草稿
                print("⚠️ Update failed, creating new draft...")
                articles_list = [{
                    "title": args.title,
                    "author": args.author,
                    "digest": args.digest,
                    "content": content,
                    "thumb_media_id": thumb_media_id,
                }]
                media_id = create_draft(token, articles_list)
        else:
            # 创建新草稿
            articles_list = [{
                "title": args.title,
                "author": args.author,
                "digest": args.digest,
                "content": content,
                "thumb_media_id": thumb_media_id,
            }]
            media_id = create_draft(token, articles_list)

        # 保存 draft_media_id 到缓存
        cache["draft_media_id"] = media_id
        save_cache(article_dir, cache)

        # 5. Publish if requested
        if args.publish:
            publish_draft(token, media_id)
        else:
            print(f"📝 Draft ready. Run with --publish to publish, or publish from WeChat admin.")
            print(f"   Draft media_id: {media_id}")
            print(f"   Cache saved to: {get_cache_path(article_dir)}")

    else:
        # === Multi-article mode ===
        articles_list = []

        for idx, file_path in enumerate(args.files, 1):
            print(f"\n📄 Processing article {idx}/{len(args.files)}: {file_path}")

            # 读取内容
            content = read_content(file_path, token, article_dir, cache)
            print(f"   Content: {len(content)} chars")

            # 提取标题
            title = extract_title_from_html(content)
            print(f"   Title: {title}")

            # 生成封面
            cover_path = generate_default_cover(title)
            thumb_media_id = upload_thumb(token, cover_path, cache, article_dir)

            articles_list.append({
                "title": title,
                "author": args.author,
                "digest": "",  # 多图文可以空着
                "content": content,
                "thumb_media_id": thumb_media_id,
            })

        # 创建草稿（一次性提交所有文章）
        print(f"\n📦 Creating multi-article draft ({len(articles_list)} articles)...")
        media_id = create_draft(token, articles_list)

        # 保存 draft_media_id 到缓存
        cache["draft_media_id"] = media_id
        save_cache(article_dir, cache)

        # Publish if requested
        if args.publish:
            publish_draft(token, media_id)
        else:
            print(f"📝 Draft ready. Run with --publish to publish, or publish from WeChat admin.")
            print(f"   Draft media_id: {media_id}")
            print(f"   Cache saved to: {get_cache_path(article_dir)}")


if __name__ == "__main__":
    main()
