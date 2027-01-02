#!/usr/bin/env python3
"""
supabase_writer.py — Mars 专属 Supabase 写入工具

历史设计原则：「写入失败只 warn，不影响主流程」。
2026-04-20 变更：eval_scores 为此静默失败 10 天（2026-04-10→04-20）无人察觉。
  → write_eval_score 改为 **失败即 raise**，让 judge 脚本 exit code ≠ 0，
    CI/cron 能立刻发现。其他写入函数（mistake_log/skill_usage 等）保留
    原有 warn+return False 行为（它们属于 best-effort 遥测，不影响核心
    数据链）。
"""
import os
import sys
import json
from datetime import datetime
from pathlib import Path


def _get_client():
    """获取 Supabase client，失败返回 None。

    凭证加载三级 fallback；URL 和 Key 必须来自同一来源，缺一个就整组换下一个：
      1. VaultClient（优先；vault_api 已在 import 时把 .env 注入 os.environ）
      2. os.getenv（环境变量）
      3. 直接读 /Users/dljapan/.openclaw/workspace/.env（防 vault 失效兜底）
    """
    try:
        from supabase import create_client

        url = None
        key = None

        # 1) VaultClient
        try:
            _workspace = '/Users/dljapan/.openclaw/workspace'
            if _workspace not in sys.path:
                sys.path.insert(0, _workspace)
            from scripts.vault_api import vault as _vault
            url = _vault.get('supabase_url')
            key = _vault.get('supabase_key')
        except Exception as e:
            print(f"[WARN] vault 读取凭证失败：{type(e).__name__}", file=sys.stderr)

        # 2) 环境变量
        if not url or not key:
            url = os.getenv('SUPABASE_URL')
            key = os.getenv('SUPABASE_KEY')

        # 3) 直接读 .env 文件（与 supabase_client.py 同款兜底）
        if not url or not key:
            url = key = None
            try:
                with open('/Users/dljapan/.openclaw/workspace/.env', 'r') as fh:
                    for raw in fh:
                        line = raw.strip()
                        if not line or line.startswith('#') or '=' not in line:
                            continue
                        k, _, v = line.partition('=')
                        k = k.strip()
                        v = v.strip().strip('"').strip("'")
                        if k == 'SUPABASE_URL' and not url:
                            url = v
                        elif k == 'SUPABASE_KEY' and not key:
                            key = v
            except Exception as e:
                print(f"[WARN] .env 读取凭证失败：{type(e).__name__}", file=sys.stderr)

        if not url or not key:
            print("[WARN] Supabase 连接失败：vault、环境变量、.env 都没有成对的 SUPABASE_URL 和 SUPABASE_KEY", file=sys.stderr)
            return None

        return create_client(url, key)
    except Exception as e:
        print(f"[WARN] Supabase 连接失败：{type(e).__name__}", file=sys.stderr)
        return None


def _updated(result, label: str) -> bool:
    """更新是否真的改到了行；0 行时警告并返回 False（记录在查询后被删，或没有更新权限）。"""
    if result.data:
        return True
    print(f"[WARN] {label} 更新了 0 行：记录已不存在，或没有更新权限", file=sys.stderr)
    return False


def write_eval_score(score_json_path: str) -> bool:
    """将 eval_scores JSON 文件写入数据库。

    失败即 raise（2026-04-20 变更）。调用方不要再包 try/except 吞掉异常：
    让 judge 脚本 exit code ≠ 0，cron/CI 才能察觉。
    """
    client = _get_client()
    if not client:
        raise RuntimeError(
            "Supabase 连接失败，eval_score 写入中断。"
            "请检查 .env 里 SUPABASE_URL / SUPABASE_KEY。"
        )

    with open(score_json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    dims = data.get("dimensions", {})

    row = {
        "report_file": data.get("report_file", ""),
        "report_type": data.get("report_type", ""),
        "report_timestamp": data.get("timestamp"),
        "scored_at": data.get("scored_at", datetime.now().isoformat()),
        "total_score": data.get("total_score"),
        "dim_direction": dims.get("方向明确性", {}).get("score"),
        "dim_verifiable": dims.get("假设可验证性", {}).get("score"),
        "dim_data_support": dims.get("数据支撑完整性", {}).get("score"),
        "dim_consistency": dims.get("内部一致性", {}).get("score"),
        "dim_stop_loss": dims.get("止损条件", {}).get("score"),
        "flags": data.get("flags", []),
        "short_term_direction": data.get("short_term_direction", ""),
        "short_term_assumption": data.get("short_term_assumption", ""),
        "watchlist_symbols": data.get("watchlist_symbols", []),
        "rubric_version": data.get("rubric_version", "v0.2"),
        "raw_json": data,
        "agent": data.get("agent", "pathfinder"),
        "output_type": data.get("report_type", ""),
    }

    client.table("eval_scores").insert(row).execute()
    print(f"[DB] eval_score 写入成功：{data.get('report_file')}")
    return True


def write_hypothesis_verification(verification: dict) -> bool:
    """
    写入假设核验结果到 hypothesis_tracking
    verification: {report_file, timeframe, direction, assumption, actual_result, actual_change_pct, hit, verified_at, days_window}
    """
    try:
        client = _get_client()
        if not client:
            return False
        row = {
            "report_file": verification.get("report_file", ""),
            "timeframe": "短期",
            "direction": verification.get("assumed_direction", ""),
            "assumption": verification.get("assumed_assumption", ""),
            "actual_result": verification.get("actual_result", ""),
            "verified_at": verification.get("verified_at"),
            "hit": verification.get("hit"),
            "verify_at": f"T+{verification.get('days_window', 5)}",
        }
        client.table("hypothesis_tracking").insert(row).execute()
        print(f"[DB] hypothesis_verification 写入成功：{row['report_file'][:30]}")
        return True
    except Exception as e:
        print(f"[WARN] hypothesis_tracking DB 写入失败：{type(e).__name__}", file=sys.stderr)
        return False


def write_picks_tracking(pick: dict) -> bool:
    """
    写入选股追踪记录
    pick: {ticker, name, direction, entry_price, target_price, stop_loss, analyst, strategy, rationale, pick_date}
    """
    try:
        client = _get_client()
        if not client:
            return False
        result = client.table("picks_tracking").insert(pick).execute()
        print(f"[DB] pick 写入成功：{pick.get('ticker')}")
        return True
    except Exception as e:
        print(f"[WARN] picks_tracking DB 写入失败：{type(e).__name__}", file=sys.stderr)
        return False


def update_picks_tracking(ticker: str, updates: dict) -> bool:
    """
    更新 picks_tracking 的平仓字段
    ticker: 股票代码
    updates: {close_price, close_date, hit, status} 中的任意字段
    只更新最新一条 active 记录
    """
    try:
        client = _get_client()
        if not client:
            return False
        # 找最新的 active 记录
        existing = client.table("picks_tracking")\
            .select("id")\
            .eq("ticker", ticker)\
            .eq("status", "active")\
            .order("pick_date", desc=True)\
            .limit(1)\
            .execute()
        if not existing.data:
            print(f"[WARN] picks_tracking 未找到 {ticker} 的 active 记录", file=sys.stderr)
            return False
        record_id = existing.data[0]["id"]
        result = client.table("picks_tracking").update(updates).eq("id", record_id).execute()
        if not _updated(result, "picks_tracking"):
            return False
        print(f"[DB] picks_tracking 平仓更新成功：{ticker}")
        return True
    except Exception as e:
        print(f"[WARN] picks_tracking 平仓更新失败：{type(e).__name__}", file=sys.stderr)
        return False


def write_mistake_log(scene: str, rule_violated: str, root_cause: str, fix: str, category: str = "process"):
    """
    写入错误日志。
    返回 True=成功写入，"skipped"=已存在跳过，False=失败。
    """
    try:
        client = _get_client()
        if not client:
            return False
        # 防重复：检查是否已有相同 scene
        existing = client.table("mistake_log").select("id").eq("scene", scene[:100]).execute()
        if existing.data:
            print(f"[DB] mistake_log 已存在，跳过：{scene[:40]}")
            return "skipped"
        row = {
            "scene": scene,
            "rule_violated": rule_violated,
            "root_cause": root_cause,
            "fix": fix,
            "category": category,
        }
        client.table("mistake_log").insert(row).execute()
        print(f"[DB] mistake_log 写入成功：{scene[:40]}")
        return True
    except Exception as e:
        print(f"[WARN] mistake_log DB 写入失败：{type(e).__name__}", file=sys.stderr)
        return False


def write_skill_usage(skill_name: str, mode: str = None, workspace: str = None,
                       task: str = "", improvement: str = "", category: str = "",
                       # legacy compat params (kept for existing callers)
                       agent: str = None, trigger_context: str = None,
                       task_id: str = None, success: bool = True) -> bool:
    """
    记录 lesson-keeper Skill 使用情况到 skill_usage 表。

    lesson-keeper 调用时：
      skill_name: 'lesson-keeper' / 'lesson-keeper-zh' / 'lesson-keeper-internal'
      mode:       'correction' / 'feature-request' / 'error' / 'knowledge' / 'task-review'
      workspace:  agent workspace 路径
      task:       任务标题（task-review 模式）
      improvement: 改进点（task-review 模式）
      category:   BAD-X 分类（correction 模式）

    字段映射（skill_usage 表只有 skill_name / agent / trigger_context / task_id / success）：
      mode       → agent
      category/task/improvement → trigger_context（JSON 编码）
    """
    try:
        client = _get_client()
        if not client:
            return False

        # Build trigger_context from lesson-keeper params if present
        if mode is not None:
            ctx_data = {}
            if workspace:
                ctx_data["workspace"] = workspace
            if task:
                ctx_data["task"] = task
            if improvement:
                ctx_data["improvement"] = improvement
            if category:
                ctx_data["category"] = category
            _trigger_context = json.dumps(ctx_data, ensure_ascii=False) if ctx_data else None
            _agent = mode
        else:
            # legacy call path
            _trigger_context = trigger_context
            _agent = agent

        row = {
            "skill_name": skill_name,
            "agent": _agent,
            "trigger_context": _trigger_context,
            "task_id": task_id,
            "success": success,
        }
        client.table("skill_usage").insert(row).execute()
        print(f"[DB] skill_usage 写入成功：{skill_name} / {_agent}")
        return True
    except Exception as e:
        print(f"[WARN] skill_usage 写入失败：{type(e).__name__}", file=sys.stderr)
        return False


def write_improvement_log(agent: str, from_version: str, to_version: str,
                           low_score_dims: list, proposal_json: dict,
                           changes_summary: str) -> bool:
    """写入 rubric 升级记录"""
    try:
        client = _get_client()
        if not client:
            return False
        row = {
            "agent": agent,
            "rubric_version_from": from_version,
            "rubric_version_to": to_version,
            "low_score_dims": low_score_dims,
            "proposal_json": proposal_json,
            "changes_summary": changes_summary,
        }
        client.table("agent_improvement_log").insert(row).execute()
        print(f"[DB] improvement_log 写入成功：{agent} {from_version}→{to_version}")
        return True
    except Exception as e:
        print(f"[WARN] improvement_log DB 写入失败：{type(e).__name__}", file=sys.stderr)
        return False


def write_content_post(post: dict) -> None:
    """
    写入/更新内容发布记录（upsert 语义）。失败即 raise（2026-04-20 变更）。

    历史：原实现 try/except + 返回 False，ghost_auto_publish.py 又外层 try/except
    吞一次，双重静默导致发布链路失败时 RECENT OUTPUT 面板长期显示陈旧/空数据。
    对齐 write_eval_score：关键数据写入失败必须让 exit code ≠ 0，cron/监控能察觉。

    post: {ghost_id, ghost_slug, ghost_url, title, status, platform, topic_tags, series, word_count, html_file, agent}
    - 已存在（按 ghost_id 匹配）→ UPDATE status / ghost_url / ghost_slug 等字段（确保 draft→published 状态同步）
    - 不存在 → INSERT
    """
    client = _get_client()
    if not client:
        raise RuntimeError(
            "Supabase 连接失败，content_post 写入中断。"
            "请检查 .env 里 SUPABASE_URL / SUPABASE_KEY。"
        )
    # 按 ghost_id upsert：已存在时更新状态及关键字段，确保 draft→published 能同步
    if post.get("ghost_id"):
        existing = client.table("content_posts").select("id").eq("ghost_id", post["ghost_id"]).execute()
        if existing.data:
            # 只更新可能变化的字段，不覆盖 created_at 等固定字段
            update_fields = {k: v for k, v in post.items() if k in (
                "status", "ghost_url", "ghost_slug", "title", "word_count", "html_file"
            )}
            result = client.table("content_posts").update(update_fields).eq("ghost_id", post["ghost_id"]).execute()
            if not _updated(result, "content_post"):
                raise RuntimeError("content_post 更新了 0 行，写入中断。")
            print(f"[DB] content_post 已更新（status={post.get('status')}）：{post.get('title', '')[:30]}")
            return
    client.table("content_posts").insert(post).execute()
    print(f"[DB] content_post 写入成功（status={post.get('status')}）：{post.get('title', '')[:30]}")


def upsert_content_post_by_slug(post: dict) -> None:
    """
    按 ghost_slug upsert 内容发布记录。自动轨（sync_ghost_to_supabase.py）和
    手工轨（record_ghost_publish.py）共用此入口，确保双轨无重复。

    失败即 raise（对齐 2026-04-20 fail-loud 约定）。

    Post 字段：
      - ghost_slug  （必填，upsert 键）
      - title, ghost_url, published_at, status (默认 "published"), platform (默认 "ghost")
      - topic_tags (list), series, agent (默认 "insight")
      - ghost_id    （可选；缺省时自动生成 "manual-<slug>"）
      - word_count, html_file（可选）

    行为：
      - slug 不存在 → INSERT；若无 ghost_id，则 ghost_id="manual-<slug>"
      - slug 已存在 → UPDATE 可变字段；只在新值是"真实" ghost_id（非 manual-*）时覆盖 ghost_id
        （防止自动轨跑过后，手工轨再跑又把 ghost_id 改回 manual-*）
    """
    slug = post.get("ghost_slug")
    if not slug:
        raise ValueError("upsert_content_post_by_slug: ghost_slug 必填")

    client = _get_client()
    if not client:
        raise RuntimeError(
            "Supabase 连接失败，content_post 写入中断。"
            "请检查 .env 里 SUPABASE_URL / SUPABASE_KEY。"
        )

    existing = (
        client.table("content_posts")
        .select("id,ghost_id")
        .eq("ghost_slug", slug)
        .limit(1)
        .execute()
    )

    if existing.data:
        update_fields = {k: v for k, v in post.items() if k in (
            "status", "ghost_url", "title", "published_at", "topic_tags",
            "series", "platform", "agent", "word_count", "html_file",
        )}
        new_ghost_id = post.get("ghost_id")
        if new_ghost_id and not str(new_ghost_id).startswith("manual-"):
            update_fields["ghost_id"] = new_ghost_id
        result = client.table("content_posts").update(update_fields).eq("ghost_slug", slug).execute()
        if not _updated(result, "content_post"):
            raise RuntimeError("content_post 更新了 0 行，写入中断。")
        print(f"[DB] content_post 已更新（slug={slug}, status={post.get('status')}）")
        return

    insert_row = dict(post)
    if not insert_row.get("ghost_id"):
        insert_row["ghost_id"] = f"manual-{slug}"
    client.table("content_posts").insert(insert_row).execute()
    print(f"[DB] content_post 写入成功（slug={slug}, status={post.get('status')}）")


def write_arti_requirement(req: dict) -> bool:
    """
    写入/更新 ARTI 需求记录
    req: {req_id, title, description, source, priority, assignee, status, blocked_reason, category, due_date}
    """
    try:
        client = _get_client()
        if not client:
            return False
        # upsert by req_id
        if req.get("req_id"):
            result = client.table("arti_requirements").upsert(req, on_conflict="req_id").execute()
        else:
            result = client.table("arti_requirements").insert(req).execute()
        print(f"[DB] arti_requirement 写入成功：{req.get('req_id', '')} {req.get('title', '')[:30]}")
        return True
    except Exception as e:
        print(f"[WARN] arti_requirement DB 写入失败：{type(e).__name__}", file=sys.stderr)
        return False


def write_arti_delivery(delivery: dict) -> bool:
    """
    写入 ARTI 交付记录
    delivery: {req_id, title, assignee, promised_at, delivered_at, quality_score, notes, status}
    """
    try:
        client = _get_client()
        if not client:
            return False
        result = client.table("arti_deliveries").insert(delivery).execute()
        print(f"[DB] arti_delivery 写入成功：{delivery.get('title', '')[:30]}")
        return True
    except Exception as e:
        print(f"[WARN] arti_delivery DB 写入失败：{type(e).__name__}", file=sys.stderr)
        return False


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "skill_usage":
        # CLI: supabase_writer.py skill_usage <skill_name> <mode> <workspace> [task] [improvement] [category]
        args = sys.argv[2:]
        if len(args) < 3:
            print("Usage: supabase_writer.py skill_usage <skill_name> <mode> <workspace> [task] [improvement] [category]",
                  file=sys.stderr)
            sys.exit(1)
        _skill_name  = args[0]
        _mode        = args[1]
        _workspace   = args[2]
        _task        = args[3] if len(args) > 3 else ""
        _improvement = args[4] if len(args) > 4 else ""
        _category    = args[5] if len(args) > 5 else ""
        ok = write_skill_usage(
            skill_name=_skill_name,
            mode=_mode,
            workspace=_workspace,
            task=_task,
            improvement=_improvement,
            category=_category,
        )
        sys.exit(0 if ok else 1)
    else:
        # 连接测试
        client = _get_client()
        if client:
            print("✅ supabase_writer 连接测试通过")
        else:
            print("❌ 连接失败")
