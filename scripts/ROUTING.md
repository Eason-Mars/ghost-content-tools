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

---

## 副本位置（只读，不得直接修改）

```
/Users/dljapan/.openclaw/workspace/scripts/ghost_to_wechat_body.py  ← 副本
/Users/dljapan/.openclaw/workspace/scripts/ghost_auto_publish.py     ← 副本
/Users/dljapan/.openclaw/workspace/scripts/publish_wechat.py         ← 副本
/Users/dljapan/.openclaw/workspace/personal-brand/skills/wechat-article/scripts/publish_newspic.py  ← 副本
```

**正确流程**：需要改 → 在本仓库（ghost-content-tools）开 PR → Merge → 同步副本

---

## 同步微信发布脚本到线上

三个脚本互相依赖，必须一起覆盖：`publish_wechat.py`、`publish_blog.py`、`publish_newspic.py`。
`ghost_auto_publish.py` 不依赖这三个，可以单独覆盖：2027-01-02 已把线上版并回（#23），与线上只差三处：少一行「只读副本」注释、登录成功日志不写邮箱、命令行帮助改成现在的登录方式。覆盖后发布行为不变。
覆盖前先 `diff "$W/ghost_auto_publish.py" "$G/ghost_auto_publish.py"`，只差这三处才覆盖；备份、覆盖、核对 sha 的做法同下。
**不要顺手覆盖 `supabase_writer.py`**：线上版写库失败会报错退出，本仓库版只警告（2027-01-02 核对）。

以下各步在同一个终端里依次执行。先更新本仓库：`git -C ~/.openclaw/workspace-ghost pull --ff-only`

**1. 备份**（到 `~/.openclaw/backups/wechat-sync-<时间>/`，记下打印的路径）

```bash
G=~/.openclaw/workspace-ghost/scripts
W=~/.openclaw/workspace/scripts
N=~/.openclaw/workspace/personal-brand/skills/wechat-article/scripts
B=~/.openclaw/backups/wechat-sync-$(date +%Y%m%d-%H%M%S)
mkdir -p ~/.openclaw/backups && mkdir "$B" && cp -p "$W/publish_wechat.py" "$W/publish_blog.py" "$N/publish_newspic.py" "$B/" && echo "$B"
shasum -a 256 "$B"/*.py
```

备份的 sha 应与上次同步后的版本一致；不一致说明线上被直接改过，先停下比对，不要覆盖。

**2. 覆盖**

```bash
cp "$G/publish_wechat.py" "$G/publish_blog.py" "$W/" && cp "$G/publish_newspic.py" "$N/"
```

**3. 核对**：每个文件的两行 sha 一致；两条缺确认记录的命令都打印「缺确认记录」和 `exit=1`（不联网）

```bash
shasum -a 256 "$G/publish_wechat.py" "$W/publish_wechat.py"
shasum -a 256 "$G/publish_blog.py" "$W/publish_blog.py"
shasum -a 256 "$G/publish_newspic.py" "$N/publish_newspic.py"
D=$(mktemp -d); echo '<h1>t</h1>' > "$D/t.html"; mkdir "$D/cards"
python3 "$W/publish_wechat.py" "$D/t.html" --title t; echo "exit=$?"
python3 "$N/publish_newspic.py" "$D/cards" --title t --caption-file none; echo "exit=$?"
```

**4. 恢复**（核对不过或线上出问题时；新开终端要先重设 `W`、`N`，并把 `B` 设成第 1 步打印的路径）

```bash
cp -p "$B/publish_wechat.py" "$B/publish_blog.py" "$W/" && cp -p "$B/publish_newspic.py" "$N/"
shasum -a 256 "$B"/*.py "$W/publish_wechat.py" "$W/publish_blog.py" "$N/publish_newspic.py"
```

恢复后备份与线上的 sha 应一致。不要用 `git checkout` 恢复：线上可能有未提交的改动，会一起丢掉。

---

## 违规记录

| 日期 | 事件 | 状态 |
|------|------|------|
| 2026-05-25 | `workspace/scripts/ghost_to_wechat_body.py` 被直接修改（+1840字节），未开 PR | 补 PR 已提交（见 sync/ghost-to-wechat-body-2026-05-25）|
