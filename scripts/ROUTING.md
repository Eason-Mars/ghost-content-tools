# ROUTING.md — ghost-content-tools 脚本归属表

> 权威仓库：`Eason-Mars/ghost-content-tools`
> 本地工作目录：`/Users/dljapan/.openclaw/workspace-ghost/`
>
> **铁律**：所有脚本改动必须在本仓库开 PR，禁止直接修改本地文件后跳过 PR。
> `workspace/scripts/` 下的同名文件是只读副本（从本仓库同步），不是权威来源。

---

## 受保护脚本（ghost-content-tools 仓库权威）

| 脚本文件 | 权威路径 | 说明 |
|---------|---------|------|
| `ghost_to_wechat_body.py` | `workspace-ghost/scripts/ghost_to_wechat_body.py` | Ghost HTML → 微信正文提取器（premailer inline + 微信兼容性转换）|
| `ghost_auto_publish.py` | `workspace-ghost/scripts/ghost_auto_publish.py` | Ghost 文章发布（账号会话登录，凭证在 `.env.ghost`，不进仓库）|
| `publish_wechat.py` | `workspace-ghost/scripts/publish_wechat.py` | 微信公众号草稿推送 |
| `publish_blog.py` | `workspace-ghost/scripts/publish_blog.py` | 博客发布流程脚本 |
| `publish_newspic.py` | `workspace-ghost/scripts/publish_newspic.py` | 微信贴图（newspic）草稿推送 |
| `supabase_writer.py` | `workspace-ghost/scripts/supabase_writer.py` | Supabase 写入工具（2027-01-02 并回线上版，#25；线上多个脚本共用）|

---

## 副本位置（只读，不得直接修改）

```
/Users/dljapan/.openclaw/workspace/scripts/ghost_to_wechat_body.py  ← 副本
/Users/dljapan/.openclaw/workspace/scripts/ghost_auto_publish.py     ← 副本
/Users/dljapan/.openclaw/workspace/scripts/publish_wechat.py         ← 副本
/Users/dljapan/.openclaw/workspace/scripts/supabase_writer.py        ← 副本
/Users/dljapan/.openclaw/workspace/personal-brand/skills/wechat-article/scripts/publish_newspic.py  ← 副本
```

**正确流程**：需要改 → 在本仓库（ghost-content-tools）开 PR → Merge → 同步副本

---

## 同步微信发布脚本到线上

四个脚本必须一起覆盖：`publish_wechat.py`、`publish_blog.py`、`publish_newspic.py`、`ghost_auto_publish.py`。`publish_blog.py` 只认新版 `ghost_auto_publish.py` 打印的 `GHOST_POST_ID=` 一行，只覆盖前者会把建好的草稿报成「没建成」。

**`ghost_auto_publish.py` 覆盖后，除非显式加 `--publish`，不改文章的发布状态**：新建是草稿，更新保持原状态（#25）。覆盖前先改掉线上文档里靠「不加 `--draft` 就是发布」的命令（清单见 PR #26）。

覆盖前先 `diff "$W/ghost_auto_publish.py" "$G/ghost_auto_publish.py"`，与线上的差异只应是：少一行「只读副本」注释；登录成功日志不写邮箱；命令行帮助改成现在的登录方式；新建默认草稿、更新不改状态、新增 `--publish`、参数不认缩写；Ghost 没返回文章 ID 就报错；接口报错只报状态码和错误类型；两步验证提示给出重跑命令；多打一行 `GHOST_POST_ID=`，标题和标签压成一行打印。有别的差异就停下比对。
`supabase_writer.py` 也可以单独覆盖，前提和步骤见下面「同步 supabase_writer.py 到线上」。

以下各步在同一个终端里依次执行。先更新本仓库：`git -C ~/.openclaw/workspace-ghost pull --ff-only`

**1. 备份**（到 `~/.openclaw/backups/wechat-sync-<时间>/`，记下打印的路径）

```bash
G=~/.openclaw/workspace-ghost/scripts
W=~/.openclaw/workspace/scripts
N=~/.openclaw/workspace/personal-brand/skills/wechat-article/scripts
B=~/.openclaw/backups/wechat-sync-$(date +%Y%m%d-%H%M%S)
mkdir -p ~/.openclaw/backups && mkdir "$B" && cp -p "$W/publish_wechat.py" "$W/publish_blog.py" "$W/ghost_auto_publish.py" "$N/publish_newspic.py" "$B/" && echo "$B"
shasum -a 256 "$B"/*.py
```

备份的 sha 应与上次同步后的版本一致；不一致说明线上被直接改过，先停下比对，不要覆盖。

**2. 覆盖**

```bash
cp "$G/publish_wechat.py" "$G/publish_blog.py" "$G/ghost_auto_publish.py" "$W/" && cp "$G/publish_newspic.py" "$N/"
```

**3. 核对**：每个文件的两行 sha 一致；两条缺确认记录的命令都打印「缺确认记录」和 `exit=1`（不联网）

```bash
shasum -a 256 "$G/publish_wechat.py" "$W/publish_wechat.py"
shasum -a 256 "$G/publish_blog.py" "$W/publish_blog.py"
shasum -a 256 "$G/ghost_auto_publish.py" "$W/ghost_auto_publish.py"
shasum -a 256 "$G/publish_newspic.py" "$N/publish_newspic.py"
D=$(mktemp -d); echo '<h1>t</h1>' > "$D/t.html"; mkdir "$D/cards"
python3 "$W/publish_wechat.py" "$D/t.html" --title t; echo "exit=$?"
python3 "$N/publish_newspic.py" "$D/cards" --title t --caption-file none; echo "exit=$?"
```

**4. 恢复**（核对不过或线上出问题时；新开终端要先重设 `W`、`N`，并把 `B` 设成第 1 步打印的路径）

```bash
cp -p "$B/publish_wechat.py" "$B/publish_blog.py" "$B/ghost_auto_publish.py" "$W/" && cp -p "$B/publish_newspic.py" "$N/"
shasum -a 256 "$B"/*.py "$W/publish_wechat.py" "$W/publish_blog.py" "$W/ghost_auto_publish.py" "$N/publish_newspic.py"
```

恢复后备份与线上的 sha 应一致。不要用 `git checkout` 恢复：线上可能有未提交的改动，会一起丢掉。

---

## 同步 supabase_writer.py 到线上

2027-01-02 已把线上版并回（#25）。约定：`write_content_post`、`upsert_content_post_by_slug`、`write_eval_score` 失败抛异常；前两个成功返回 `None`；其余写入函数失败只警告并返回 `False`。

**覆盖前提**（有一条不满足就停下，不要覆盖）

- 与线上只差两处：读 vault、读 `.env` 失败时，线上是静默跳过，本仓库多打一行只写错误类型的警告。有别的差异说明线上又改过，先并回再说。
- `upsert_content_post_by_slug` 必须在：workspace-mars-station 的 `sync_ghost_to_supabase.py`、`record_ghost_publish.py` 直接用它，缺了会导入失败。
- 线上这份会由 `sync_shared_tools.sh` 同步到 `workspace-vc/scripts/`，覆盖线上等于同时改了 vc 那份。

**1. 检查**：`diff` 只出现上面两处；`grep` 打印出函数定义那一行

```bash
G=~/.openclaw/workspace-ghost/scripts
W=~/.openclaw/workspace/scripts
git -C ~/.openclaw/workspace-ghost pull --ff-only
diff "$W/supabase_writer.py" "$G/supabase_writer.py"
grep -n "^def upsert_content_post_by_slug" "$G/supabase_writer.py"
```

**2. 备份、覆盖、核对**：最后两行 sha 一致，`import ok` 出现（只导入，不连库）

```bash
B=~/.openclaw/backups/supabase-writer-$(date +%Y%m%d-%H%M%S)
mkdir -p ~/.openclaw/backups && mkdir "$B" && cp -p "$W/supabase_writer.py" "$B/" && echo "$B" && cp "$G/supabase_writer.py" "$W/"
shasum -a 256 "$G/supabase_writer.py" "$W/supabase_writer.py"
(cd "$W" && python3 -c "from supabase_writer import upsert_content_post_by_slug, write_content_post; print('import ok')")
```

**3. 恢复**（`B` 设成第 2 步打印的路径）：`cp -p "$B/supabase_writer.py" "$W/"`

线上的 `ghost_backfill_posts.py` 仍按旧约定计数（成功会被数成失败，单篇失败会中断）；本仓库版已改好，要用先单独同步它，做法同上。

---

## 违规记录

| 日期 | 事件 | 状态 |
|------|------|------|
| 2026-05-25 | `workspace/scripts/ghost_to_wechat_body.py` 被直接修改（+1840字节），未开 PR | 补 PR 已提交（见 sync/ghost-to-wechat-body-2026-05-25）|
