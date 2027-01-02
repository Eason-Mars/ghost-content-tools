#!/usr/bin/env python3
"""把一组图片推成微信「图文贴图」草稿（article_type=newspic），可带文末「阅读原文」链接。

用法：
  python3 publish_newspic.py <图片目录> --title "标题" --caption-file caption.txt \
      --source-url https://mp.weixin.qq.com/s/xxxx [--author Eason] [--update MEDIA_ID]
图片取目录下 card-*.png，按文件名顺序；每张先传成永久素材，media_id 缓存在目录的 .newspic_cache.json。
只建草稿，不发布（本公众号无 freepublish 权限，发布由 Eason 在后台操作）。
"""
import argparse
import json
import sys
import urllib.request
from pathlib import Path

# 本仓库：publish_wechat.py 在同一目录；线上：本文件在 skill 目录里，它在 workspace/scripts
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE if (HERE / "publish_wechat.py").exists() else HERE.parents[3] / "scripts"))
import publish_wechat as p  # noqa: E402

ap = argparse.ArgumentParser(formatter_class=argparse.RawDescriptionHelpFormatter,
                             epilog="贴图版的确认记录按图片目录算：放在目录旁边，例 cards/ → cards.confirm.json\n\n" + p.CONFIRM_HELP)
ap.add_argument("imgdir")
ap.add_argument("--title", required=True)
ap.add_argument("--caption-file", required=True)
ap.add_argument("--source-url", default="")
ap.add_argument("--author", default="Eason")
ap.add_argument("--update", metavar="MEDIA_ID")
a = ap.parse_args()
p.require_confirmation(a.imgdir)

d = Path(a.imgdir)
imgs = sorted(d.glob("card-*.png"))
if not imgs:
    sys.exit("目录里没有 card-*.png")
if len(imgs) > 20:
    sys.exit("贴图最多 20 张")
caption = Path(a.caption_file).read_text(encoding="utf-8").strip()
if len(caption) > 1000:
    sys.exit(f"配文 {len(caption)} 字，超过 1000 字上限")

app_id, secret = p.require_credentials()
tok = p.get_access_token(app_id, secret)

cache_f = d / ".newspic_cache.json"
cache = json.loads(cache_f.read_text()) if cache_f.exists() else {}
ids = []
for f in imgs:
    h = p.get_file_hash(f)
    c = cache.get(f.name)
    if c and c["hash"] == h:
        ids.append(c["media_id"])
        print(f"cached {f.name}")
        continue
    r = p.multipart_upload(
        f"https://api.weixin.qq.com/cgi-bin/material/add_material?access_token={tok}&type=image", f)
    if "media_id" not in r:
        sys.exit(f"上传失败 {f.name}: {r}")
    cache[f.name] = {"hash": h, "media_id": r["media_id"]}
    cache_f.write_text(json.dumps(cache, ensure_ascii=False, indent=1))
    ids.append(r["media_id"])
    print(f"uploaded {f.name}")

article = {
    "article_type": "newspic",
    "title": a.title,
    "author": a.author,
    "content": caption,
    "image_info": {"image_list": [{"image_media_id": m} for m in ids]},
    "need_open_comment": 1,
    "only_fans_can_comment": 0,
}
if a.source_url:
    article["content_source_url"] = a.source_url

if a.update:
    url = f"https://api.weixin.qq.com/cgi-bin/draft/update?access_token={tok}"
    payload = {"media_id": a.update, "index": 0, "articles": article}
else:
    url = f"https://api.weixin.qq.com/cgi-bin/draft/add?access_token={tok}"
    payload = {"articles": [article]}
req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                             headers={"Content-Type": "application/json"})
resp = json.loads(urllib.request.urlopen(req, timeout=60).read())
print(resp)
if resp.get("errcode", 0) != 0:
    sys.exit(1)
mid = resp.get("media_id") or a.update
cache["draft_media_id"] = mid
cache_f.write_text(json.dumps(cache, ensure_ascii=False, indent=1))
print("draft media_id:", mid)
