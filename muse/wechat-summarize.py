#!/usr/bin/env python3
"""Turn pulled WeChat messages into a daily work-group digest.

Inputs:
  ~/workspace/wechat-inbox/<YYYY-MM-DD>.jsonl   (written by wechat-pull.py)
  ~/workspace/wechat-relay/state/last-batch.json (optional: messages from the
                                                  latest pull, used for the
                                                  "new messages" chat summary)

Outputs:
  ~/workspace/daily/<YYYY-MM-DD>.md             (full-day digest, regenerated)
  stdout: a compact chat-ready summary (supported sections / counts / snippets)

Classification is deliberately rule-based and transparent: keyword/regex
heuristics draft 需我回答 / 需拍板 / 待办·需跟进 / 知悉, extract deadline clues and
write template reply suggestions. A Muse agent may polish the wording before
posting to the main chat.

Environment (or ~/.config/wechat-relay/config.env):
  ME_NAMES         comma separated WeChat display names of the owner, so that
                   "@<name>" mentions are recognized even without worker flags
  MY_NAMES         names to treat as the owner's own messages (default: 我)
  INCLUDE_PRIVATE  "1" to include 1:1 chats (default 0 = groups only)
  WECHAT_TZ        default Asia/Shanghai
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

DEFAULT_TZ = "Asia/Shanghai"
CONFIG_PATH = Path.home() / ".config" / "wechat-relay" / "config.env"
WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

# ---------------------------------------------------------------------------
# Patterns
# ---------------------------------------------------------------------------

NOISE_TOKEN = (
    r"收到(?:啦|了|谢谢)?|好的?|好滴|好嘞|嗯+|哦+|喔+|ok|okay|k|谢谢|谢啦|谢了|感谢|"
    r"辛苦(?:了|啦)?|明白|了解|知道了|懂了|是的|对(?:的)?|可以|行|没问题|中|赞|棒|牛|"
    r"6+|\+?1+|哈哈+|呵呵+|嘿嘿+|嘻嘻+|👌|👍|🙏|"
    r"\[(?:强|赞|握手|玫瑰|抱拳|ok|合十|微笑|捂脸|呲牙|流泪|愉快)\]"
)
NOISE_RE = re.compile(rf"^(?:{NOISE_TOKEN})[!！~～。.…，,\s]*$", re.IGNORECASE)
NOISE_REPEAT_RE = re.compile(
    rf"^(?:(?:{NOISE_TOKEN})[!！~～。.…，,\s]*)+$", re.IGNORECASE
)
NON_CONTENT_RE = re.compile(
    r"(撤回了一条消息|以下为新消息|以上是打招呼的内容|该消息类型暂不支持查看|"
    r"开启了朋友验证|收到请回复)"
)
LEADING_MENTIONS_RE = re.compile(r"^(?:@\S+\s*)+")

QUESTION_RE = re.compile(
    r"([?？]|吗|呢|是否|能否|可否|有没有|是不是|要不要|怎么|怎样|如何|为什么|为啥|"
    r"啥时候|什么时候|几点|几号|哪天|哪里|哪个|谁|多少|多久|可不可以|能不能|在吗|"
    r"行吗|好吗|咋|怎么样)"
)
ACTION_RE = re.compile(
    r"(请(?:各位|大家|你|帮忙|及时|尽快|在|于)?|麻烦|帮忙|需要(?:你|大家|各位)?|尽快|"
    r"务必|记得|别忘了|安排|确认一下|对接|提交|发送|发我|发一下|发到|看下|看一下|"
    r"处理|跟进|截止|deadline|之前|前给|前发|前交|准备|联系|回复我|同步一下|"
    r"更新一下|统计|汇总|填(?:一下|写)?|签字|审核|审批|上传|下发|报备)"
)
DECISION_RE = re.compile(
    r"(拍板|决定|定一下|确认一下用哪|选哪|选一下|投票|表决|倾向|意见|批准|审批|"
    r"方案\s*[AaBb12一二]|要不|还是(?:用|选|走))"
)
DONE_RE = re.compile(
    r"(?:已经|已)(?:处理|提交|发|完成|上传|改好|更新|安排|确认|解决|跟进)"
)
ANNOUNCE_RE = re.compile(r"(公告|通知[:：]?|【通知】|@全体成员)")

DEADLINE_PATTERNS = [
    r"(?:今天|今日|今晚|明天|明日|后天|大后天)(?:上午|中午|下午|晚上|早上|之内|内|前)?",
    r"(?:本|这|下)?周[一二三四五六日天](?:上午|中午|下午|晚上|前)?",
    r"\d{1,2}月\d{1,2}[日号]",
    r"(?:上午|中午|下午|晚上|早上)?\s*\d{1,2}\s*[:：]\s*\d{2}",
    r"(?:上午|中午|下午|晚上|早上)?\s*\d{1,2}\s*点(?:半|\d{1,2}分)?",
    r"(?:下班前|本周内|这周内|月底前|周五前|今天内)",
]

SECTION_ORDER = ["answer", "decision", "action", "info"]
SECTION_TITLES = {
    "answer": "需我回答",
    "decision": "需拍板",
    "action": "待办 / 需跟进",
    "info": "知悉",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def load_config_file() -> None:
    if not CONFIG_PATH.exists():
        return
    try:
        for raw in CONFIG_PATH.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    except OSError:
        pass


def csv_env(name: str) -> list[str]:
    return [part.strip() for part in os.environ.get(name, "").split(",") if part.strip()]


def local_date(ts_ms: int, tz: ZoneInfo) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz).strftime("%Y-%m-%d")


def hhmm(ts_ms: int, tz: ZoneInfo) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz).strftime("%H:%M")


def strip_mentions(text: str) -> str:
    return LEADING_MENTIONS_RE.sub("", text).strip()


def display_text(raw: str) -> str:
    """Text without notification noise markers / leading @mentions, for display."""
    t = re.sub(r"\[(?:有人@我|@我)\]", "", raw).strip()
    cleaned = strip_mentions(t)
    return cleaned or raw.strip()


def is_noise(text: str) -> bool:
    s = display_text(text)
    if not s:
        return True
    if len(s) == 1 and not re.search(r"[?？]", s):
        return True
    if NOISE_RE.match(s) or NOISE_REPEAT_RE.match(s):
        return True
    if re.fullmatch(r"[0-9]{1,3}|[。.!！~～…\s]+", s):
        return True
    if NON_CONTENT_RE.search(s):
        return True
    return False


def mentions_me(record: dict, me_names: list[str]) -> bool:
    if record.get("mentionsMe"):
        return True
    text = str(record.get("text") or "")
    return any(f"@{name}" in text for name in me_names)


def extract_deadlines(text: str) -> str:
    spans: list[tuple[int, int]] = []
    for pattern in DEADLINE_PATTERNS:
        for match in re.finditer(pattern, text):
            if match.group(0).strip():
                spans.append((match.start(), match.end()))
    spans.sort()

    merged: list[list[int]] = []
    for start, end in spans:
        if merged:
            prev = merged[-1]
            gap = text[prev[1]:start]
            overlaps = start < prev[1]
            adjacent = start == prev[1]
            close_ws = bool(gap) and gap.strip() == "" and len(gap) <= 2
            if overlaps or adjacent or close_ws:
                prev[1] = max(prev[1], end)
                continue
        merged.append([start, end])

    out: list[str] = []
    for start, end in merged:
        value = text[start:end].strip()
        if value and value not in out:
            out.append(value)
    return " ".join(out)


def brief(text: str, limit: int = 26) -> str:
    one = re.sub(r"\s+", " ", text).strip()
    return one if len(one) <= limit else one[: limit - 1] + "…"


def load_jsonl(path: Path) -> list[dict]:
    records: list[dict] = []
    if not path.exists():
        return records
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                records.append(record)
    return records


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


@dataclass
class Item:
    chat: str
    sender: str
    time: str
    ts: int
    text: str
    section: str
    markers: list[str] = field(default_factory=list)
    question: bool = False
    action: bool = False
    decision: bool = False
    deadline: str = ""
    suggestion: str = ""


def make_suggestion(item: Item) -> str:
    dl = item.deadline.strip()
    before = f"{dl}前" if dl and not dl.endswith("前") else dl
    if item.section == "decision":
        if before:
            return f'先给倾向："我倾向 <选项>，原因是 <理由>；有异议请 {before} 说。"'
        return '先给倾向："我倾向 <选项>，原因是 <理由>；有不同意见群里说。"'
    if item.section == "action":
        if before:
            return f'"收到，我来跟进，{before}同步结果。"'
        return '"收到，我来跟进，今天 18:00 前同步进展。"'
    if item.section == "answer":
        if item.question:
            if before:
                return f'"收到，我{before}给你准信。"'
            return '"收到，我看下，尽快回复你。"'
        return '"收到，稍后回你。"'
    return ""


def classify(record: dict, me_names: list[str], tz: ZoneInfo) -> Item:
    raw_text = str(record.get("text") or "").strip()
    marked_me = mentions_me(record, me_names)
    mention_all = bool(
        record.get("mentionAll") or "@所有人" in raw_text or "@全体成员" in raw_text
    )
    text = display_text(raw_text)
    question = bool(QUESTION_RE.search(text))
    action = bool(ACTION_RE.search(text))
    decision = bool(DECISION_RE.search(text))
    done = bool(DONE_RE.search(text)) and not question and not marked_me
    deadline = extract_deadlines(text)

    markers: list[str] = []
    if marked_me:
        markers.append("@我")
    if mention_all:
        markers.append("@所有人")
    if ANNOUNCE_RE.search(text):
        markers.append("公告")

    if decision:
        section = "decision"
    elif action and not done:
        section = "action"
    elif marked_me:
        section = "answer"
    elif question:
        section = "info"
        markers.append("开放问题")
    else:
        section = "info"

    item = Item(
        chat=str(record.get("chat") or "未知会话"),
        sender=str(record.get("sender") or "未知成员"),
        time=hhmm(int(record.get("ts") or 0), tz),
        ts=int(record.get("ts") or 0),
        text=text,
        section=section,
        markers=markers,
        question=question,
        action=action,
        decision=decision,
        deadline=deadline,
    )
    item.suggestion = make_suggestion(item)
    return item


def classify_records(
    records: list[dict],
    me_names: list[str],
    my_names: list[str],
    include_private: bool,
    tz: ZoneInfo,
) -> tuple[list[Item], Counter, dict]:
    noise: Counter = Counter()
    stats = {"total": len(records), "noise": 0, "mine": 0, "private_skipped": 0}
    items: list[Item] = []
    seen: set[tuple] = set()

    for record in records:
        text = str(record.get("text") or "").strip()
        chat_type = record.get("chatType") or "unknown"
        sender = str(record.get("sender") or "")

        if chat_type != "group" and not include_private:
            stats["private_skipped"] += 1
            continue
        if sender in my_names or sender == "我":
            stats["mine"] += 1
            continue
        if not text:
            continue
        key = (record.get("chat"), sender, text, record.get("ts"))
        if key in seen:
            continue
        seen.add(key)

        if is_noise(text):
            stats["noise"] += 1
            noise[display_text(text)] += 1
            continue

        items.append(classify(record, me_names, tz))

    stats["chats"] = len({item.chat for item in items})
    return items, noise, stats


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def render_markdown(
    day: str,
    tz_name: str,
    items: list[Item],
    noise: Counter,
    stats: dict,
    generated_at: str,
) -> str:
    date_obj = datetime.strptime(day, "%Y-%m-%d").date()
    weekday = WEEKDAYS[date_obj.weekday()]
    lines: list[str] = [f"# 微信工作群摘要 · {day}（{weekday}）", ""]
    lines.append(f"- 数据窗口：{day} 00:00–23:59（{tz_name}）")
    lines.append(f"- 生成时间：{generated_at}")
    extra = []
    if stats["noise"]:
        extra.append(f"寒暄过滤 {stats['noise']} 条")
    if stats["mine"]:
        extra.append(f"我的发言 {stats['mine']} 条")
    if stats["private_skipped"]:
        extra.append(f"私聊未纳入 {stats['private_skipped']} 条")
    extra_text = " · ".join(extra)
    lines.append(
        f"- 统计：共 {stats['total']} 条 · 有效 {len(items)} 条"
        + (f" · {extra_text}" if extra_text else "")
        + f" · 涉及 {stats['chats']} 个群"
    )
    counts = Counter(item.section for item in items)
    lines.append(
        "- 待处理："
        + " · ".join(
            f"{SECTION_TITLES[k]} {counts.get(k, 0)}"
            for k in ("answer", "decision", "action")
        )
        + f" · 知悉 {counts.get('info', 0)}"
    )
    lines.append("")

    by_section: dict[str, list[Item]] = defaultdict(list)
    for item in items:
        by_section[item.section].append(item)

    for section in SECTION_ORDER:
        group = by_section.get(section, [])
        if not group:
            continue
        lines.append(f"## {SECTION_TITLES[section]}（{len(group)}）")
        lines.append("")
        by_chat: dict[str, list[Item]] = defaultdict(list)
        for item in group:
            by_chat[item.chat].append(item)
        for chat, chat_items in sorted(
            by_chat.items(), key=lambda kv: (-len(kv[1]), kv[0])
        ):
            lines.append(f"### {chat}（{len(chat_items)}）")
            lines.append("")
            for item in sorted(chat_items, key=lambda x: x.ts):
                tags = f"（{'、'.join(item.markers)}）" if item.markers else ""
                lines.append(f"- **{item.time} · {item.sender}**{tags}")
                if section == "info":
                    flat = re.sub(r"\s+", " ", item.text).strip()
                    tag = f" 〔时间：{item.deadline}〕" if item.deadline else ""
                    lines.append(f"  - {flat}{tag}")
                else:
                    for text_line in item.text.splitlines() or [item.text]:
                        lines.append(f"  > {text_line.strip()}")
                    if item.deadline:
                        lines.append(f"  - 截止线索：{item.deadline}")
                    if item.suggestion:
                        lines.append(f"  - 回复建议（草稿）：{item.suggestion}")
            lines.append("")

    if noise:
        examples = "、".join(list(noise.keys())[:6])
        lines.append("## 已过滤")
        lines.append("")
        lines.append(
            f"寒暄 / 表情 / 单字回复 {stats['noise']} 条，例如：{examples}"
            + ("…" if len(noise) > 6 else "")
        )
        lines.append("")

    lines.append("---")
    lines.append(
        f"> 规则草稿：`wechat-summarize.py`（关键词/正则启发式，可能误判）；"
        f"Muse 发到主对话前可润色「回复建议」。数据：`~/workspace/wechat-inbox/{day}.jsonl`"
    )
    lines.append("")
    return "\n".join(lines)


def render_chat_summary(
    day: str, items: list[Item], stats: dict, label: str = ""
) -> str:
    short_day = day[5:]
    suffix = f" · {label}" if label else ""
    if not items:
        return f"【微信摘要 {short_day}{suffix}】无新消息。"
    counts = Counter(item.section for item in items)
    actionable = [i for i in items if i.section != "info"]
    head = (
        f"【微信摘要 {short_day}{suffix}】{stats['chats']} 个群 · 有效 {len(items)} 条 · "
        f"待处理 {len(actionable)}"
        f"（回答 {counts.get('answer', 0)} / 拍板 {counts.get('decision', 0)} / "
        f"待办 {counts.get('action', 0)}）"
    )
    if not actionable:
        return head + "\n无需你处理的事项，详见当日日报。"
    lines = [head]
    order = {"answer": 0, "decision": 1, "action": 2}
    for item in sorted(actionable, key=lambda i: (order.get(i.section, 9), i.ts)):
        tag = {"answer": "需回答", "decision": "需拍板", "action": "待办"}[item.section]
        lines.append(
            f"• [{tag}] {item.chat} · {item.sender} {item.time}：{brief(item.text, 42)}"
        )
    if counts.get("info"):
        lines.append(
            f"另有知悉类 {counts['info']} 条（含公告/开放问题），详见 ~/workspace/daily/{day}.md"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------


def main() -> int:
    load_config_file()
    parser = argparse.ArgumentParser(description="Summarize WeChat messages")
    parser.add_argument("--date", default="", help="YYYY-MM-DD (default: today in WECHAT_TZ)")
    parser.add_argument("--batch", default="", help="summarize only these new messages for the chat summary")
    parser.add_argument("--home", default=os.environ.get("HOME", str(Path.home())))
    parser.add_argument("--inbox-dir", default="")
    parser.add_argument("--out-dir", default="")
    parser.add_argument("--no-chat", action="store_true", help="print the markdown instead of the chat summary")
    args = parser.parse_args()

    tz_name = os.environ.get("WECHAT_TZ", DEFAULT_TZ)
    tz = ZoneInfo(tz_name)
    today = datetime.now(tz).strftime("%Y-%m-%d")
    if args.date:
        try:
            datetime.strptime(args.date, "%Y-%m-%d")
        except ValueError:
            print(f"[wechat-relay] bad --date {args.date!r}", file=sys.stderr)
            return 2

    home = Path(args.home).expanduser()
    inbox_dir = (
        Path(args.inbox_dir).expanduser()
        if args.inbox_dir
        else home / "workspace" / "wechat-inbox"
    )
    out_dir = (
        Path(args.out_dir).expanduser()
        if args.out_dir
        else home / "workspace" / "daily"
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(out_dir, 0o700)
    except OSError:
        pass

    me_names = csv_env("ME_NAMES")
    my_names = csv_env("MY_NAMES")
    include_private = os.environ.get("INCLUDE_PRIVATE", "0") == "1"
    generated_at = datetime.now(tz).strftime("%Y-%m-%d %H:%M")

    batch_messages: list[dict] = []
    if args.batch:
        try:
            payload = json.loads(Path(args.batch).expanduser().read_text(encoding="utf-8"))
            batch_messages = [
                m for m in (payload.get("messages") or []) if isinstance(m, dict)
            ]
        except (OSError, json.JSONDecodeError):
            batch_messages = []

    if batch_messages:
        dates = sorted(
            {
                local_date(int(m["ts"]), tz)
                for m in batch_messages
                if isinstance(m.get("ts"), (int, float))
            }
        ) or [args.date or today]
        for day in dates:
            records = load_jsonl(inbox_dir / f"{day}.jsonl")
            items, noise, stats = classify_records(
                records, me_names, my_names, include_private, tz
            )
            markdown = render_markdown(day, tz_name, items, noise, stats, generated_at)
            out_file = out_dir / f"{day}.md"
            tmp = out_file.with_suffix(".md.tmp")
            tmp.write_text(markdown, encoding="utf-8")
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, out_file)

        batch_items, _, batch_stats = classify_records(
            batch_messages, me_names, my_names, include_private, tz
        )
        primary_day = args.date or (dates[-1] if dates else today)
        chat_summary = render_chat_summary(
            primary_day,
            batch_items,
            batch_stats,
            label=f"新增 {len(batch_messages)} 条",
        )
        md_to_print = ""
        if args.no_chat:
            md_to_print = (out_dir / f"{primary_day}.md").read_text(encoding="utf-8")
        print(md_to_print if args.no_chat else chat_summary)
        return 0

    day = args.date or today
    records = load_jsonl(inbox_dir / f"{day}.jsonl")
    items, noise, stats = classify_records(
        records, me_names, my_names, include_private, tz
    )
    markdown = render_markdown(day, tz_name, items, noise, stats, generated_at)
    out_file = out_dir / f"{day}.md"
    tmp = out_file.with_suffix(".md.tmp")
    tmp.write_text(markdown, encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, out_file)

    if args.no_chat:
        print(markdown)
    else:
        print(render_chat_summary(day, items, stats))
    return 0


if __name__ == "__main__":
    sys.exit(main())
