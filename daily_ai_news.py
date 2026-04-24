#!/usr/bin/env python3
"""
Daily AI Automation News + Claude Code Updates → Notion
Runs daily via cron. Fetches RSS feeds, curates with Claude, posts a beautiful Notion page
as a child of the "AI updates daily log" parent page.
"""
import json
import os
import re
import sys
from datetime import date

import feedparser
import httpx
from anthropic import Anthropic

# ── Config ──────────────────────────────────────────────────────────────────
NOTION_TOKEN = os.environ["NOTION_TOKEN"]
NOTION_PARENT_PAGE_ID = os.environ["NOTION_PARENT_PAGE_ID"]  # ID of "AI updates daily log"

RSS_FEEDS = [
    "https://techcrunch.com/category/artificial-intelligence/feed/",
    "https://venturebeat.com/category/ai/feed/",
    "https://www.theverge.com/ai-artificial-intelligence/rss/index.xml",
    "https://feeds.arstechnica.com/arstechnica/technology-lab",
    "https://www.wired.com/feed/tag/artificial-intelligence/latest/rss",
    "https://blogs.nvidia.com/feed/",
    "https://github.com/anthropics/claude-code/releases.atom",  # Claude Code releases
]

client = Anthropic()


# ── Step 1: Fetch headlines ──────────────────────────────────────────────────
def fetch_headlines(max_per_feed: int = 6) -> list[dict]:
    items = []
    for url in RSS_FEEDS:
        try:
            feed = feedparser.parse(url)
            for entry in feed.entries[:max_per_feed]:
                items.append({
                    "title": entry.get("title", "").strip(),
                    "snippet": re.sub(r"<[^>]+>", "", entry.get("summary", ""))[:600].strip(),
                    "url": entry.get("link", ""),
                    "source": feed.feed.get("title", url),
                })
        except Exception as e:
            print(f"  warn: feed error {url[:60]} — {e}", file=sys.stderr)
    return items


# ── Step 2: Curate with Claude ───────────────────────────────────────────────
def curate_with_claude(items: list[dict]) -> dict:
    blob = "\n\n".join(
        f"[{i['source']}] {i['title']}\n{i['snippet']}\n{i['url']}"
        for i in items
    )

    resp = client.messages.create(
        model="claude-opus-4-7",
        max_tokens=2500,
        system=(
            "You are a sharp AI news editor specialising in automation, agents, LLMs, and developer tools. "
            "You cut fluff and write in a confident, direct style. Max 8 total points across both sections."
        ),
        messages=[{
            "role": "user",
            "content": (
                "From the raw feed below, produce TWO sections.\n\n"
                "SECTION 1 — 'Claude Code Updates' (max 5 items): only pick stories about Claude Code CLI, "
                "Anthropic Claude model releases, or Claude API changes. If there are fewer than 5 genuine "
                "updates, include only what's real.\n\n"
                "SECTION 2 — 'AI Automation News' (fill remaining slots up to 8 total items): "
                "the most significant other stories from the last 24 h about AI automation, agents, "
                "workflows, or model releases from other providers. Skip duplicates and PR fluff.\n\n"
                "Return STRICT JSON only (no markdown wrapper):\n"
                "{\n"
                '  "claude_code": [\n'
                '    {"headline": "...", "summary": "Two punchy sentences.", '
                '"why_it_matters": "One sentence.", "url": "..."}\n'
                "  ],\n"
                '  "ai_news": [\n'
                '    {"headline": "...", "summary": "Two punchy sentences.", '
                '"why_it_matters": "One sentence.", "source": "...", "url": "..."}\n'
                "  ]\n"
                "}\n\n"
                f"Feed:\n{blob}"
            ),
        }],
    )

    text = resp.content[0].text
    match = re.search(r"\{[\s\S]*\}", text)
    if not match:
        print("  warn: Claude returned no JSON", file=sys.stderr)
        return {"claude_code": [], "ai_news": []}
    try:
        return json.loads(match.group())
    except json.JSONDecodeError as e:
        print(f"  warn: JSON parse error — {e}", file=sys.stderr)
        return {"claude_code": [], "ai_news": []}


# ── Step 3: Build Notion blocks ──────────────────────────────────────────────
def _text(content: str, **annotations) -> dict:
    block = {"type": "text", "text": {"content": content}}
    if annotations:
        block["annotations"] = annotations
    return block


def _link_text(content: str, url: str, **annotations) -> dict:
    block = {"type": "text", "text": {"content": content, "link": {"url": url}}}
    if annotations:
        block["annotations"] = annotations
    return block


def _story_blocks(stories: list[dict], start_index: int = 1, source_key: str = "source") -> list[dict]:
    blocks = []
    for i, story in enumerate(stories, start_index):
        source_line = story.get(source_key, "") or story.get("source", "")
        source_block = (
            _link_text(f"→  {source_line}", story["url"], color="gray", italic=True)
            if story.get("url")
            else _text(f"→  {source_line}", color="gray", italic=True)
        )
        blocks += [
            {
                "object": "block",
                "type": "heading_3",
                "heading_3": {"rich_text": [_text(f"{i}.  {story['headline']}")]},
            },
            {
                "object": "block",
                "type": "paragraph",
                "paragraph": {"rich_text": [_text(story["summary"])]},
            },
            {
                "object": "block",
                "type": "callout",
                "callout": {
                    "rich_text": [_text(f"Why it matters:  {story['why_it_matters']}")],
                    "icon": {"type": "emoji", "emoji": "💡"},
                    "color": "yellow_background",
                },
            },
            {
                "object": "block",
                "type": "paragraph",
                "paragraph": {"rich_text": [source_block]},
            },
            {"object": "block", "type": "divider", "divider": {}},
        ]
    return blocks


def build_blocks(data: dict) -> list[dict]:
    today = date.today().strftime("%B %d, %Y")
    claude_items = data.get("claude_code", [])
    ai_items = data.get("ai_news", [])
    total = len(claude_items) + len(ai_items)

    blocks = [
        {
            "object": "block",
            "type": "callout",
            "callout": {
                "rich_text": [_text(
                    f"Daily AI digest · {today} · {total} stories curated by Claude"
                )],
                "icon": {"type": "emoji", "emoji": "⚡"},
                "color": "blue_background",
            },
        },
        {"object": "block", "type": "divider", "divider": {}},
    ]

    if claude_items:
        blocks.append({
            "object": "block",
            "type": "heading_2",
            "heading_2": {
                "rich_text": [_text("🤖  Claude Code Updates")],
                "color": "purple_background",
            },
        })
        blocks += _story_blocks(claude_items, start_index=1, source_key="url")
        blocks.append({"object": "block", "type": "divider", "divider": {}})

    if ai_items:
        blocks.append({
            "object": "block",
            "type": "heading_2",
            "heading_2": {
                "rich_text": [_text("🌐  AI Automation News")],
                "color": "green_background",
            },
        })
        blocks += _story_blocks(ai_items, start_index=1, source_key="source")

    blocks.append({
        "object": "block",
        "type": "paragraph",
        "paragraph": {
            "rich_text": [_text(
                f"Auto-generated by claude-news-bot · {today}",
                color="gray", italic=True,
            )]
        },
    })
    return blocks


# ── Step 4: Post to Notion as child of "AI updates daily log" ────────────────
def post_to_notion(data: dict) -> str:
    today = date.today().strftime("%B %d, %Y")
    payload = {
        "parent": {"page_id": NOTION_PARENT_PAGE_ID},
        "icon": {"type": "emoji", "emoji": "🤖"},
        "properties": {
            "title": {"title": [{"type": "text", "text": {"content": f"AI Digest — {today}"}}]}
        },
        "children": build_blocks(data),
    }

    resp = httpx.post(
        "https://api.notion.com/v1/pages",
        headers={
            "Authorization": f"Bearer {NOTION_TOKEN}",
            "Notion-Version": "2022-06-28",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json().get("url", "(no url returned)")


# ── Main ─────────────────────────────────────────────────────────────────────
def main():
    print("1/3  Fetching RSS feeds...")
    items = fetch_headlines()
    print(f"     {len(items)} raw items from {len(RSS_FEEDS)} feeds")

    print("2/3  Curating with Claude (max 8 points: 5 Claude Code + 3 AI news)...")
    data = curate_with_claude(items)
    cc = len(data.get("claude_code", []))
    ai = len(data.get("ai_news", []))
    print(f"     {cc} Claude Code updates + {ai} AI automation stories")

    if cc + ai == 0:
        print("     No stories — aborting.", file=sys.stderr)
        sys.exit(1)

    print("3/3  Publishing to Notion (AI updates daily log)...")
    url = post_to_notion(data)
    print(f"     Published → {url}")


if __name__ == "__main__":
    main()
