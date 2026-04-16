#!/usr/bin/env python3
"""
Daily AI Automation News → Notion
Runs daily via cron. Fetches RSS feeds, curates with Claude, posts a beautiful Notion page.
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
NOTION_PARENT_PAGE_ID = os.environ["NOTION_PARENT_PAGE_ID"]

RSS_FEEDS = [
    "https://techcrunch.com/category/artificial-intelligence/feed/",
    "https://venturebeat.com/category/ai/feed/",
    "https://www.theverge.com/ai-artificial-intelligence/rss/index.xml",
    "https://feeds.arstechnica.com/arstechnica/technology-lab",
    "https://www.wired.com/feed/tag/artificial-intelligence/latest/rss",
    "https://blogs.nvidia.com/feed/",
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
def curate_with_claude(items: list[dict]) -> list[dict]:
    blob = "\n\n".join(
        f"[{i['source']}] {i['title']}\n{i['snippet']}\n{i['url']}"
        for i in items
    )

    resp = client.messages.create(
        model="claude-opus-4-7",
        max_tokens=2000,
        system=(
            "You are a sharp AI news editor specialising in automation, agents, and LLMs. "
            "You cut fluff and write in a confident, direct style."
        ),
        messages=[{
            "role": "user",
            "content": (
                "From the raw feed below pick the 6–8 most significant stories from the last 24 h "
                "about AI automation, agents, workflows, or model releases. Skip duplicates and PR fluff.\n\n"
                "For each story return STRICT JSON (array, no markdown wrapper):\n"
                '[\n  {"headline": "...", "summary": "Two punchy sentences.", '
                '"why_it_matters": "One sentence.", "source": "...", "url": "..."}\n]\n\n'
                f"Feed:\n{blob}"
            ),
        }],
    )

    text = resp.content[0].text
    match = re.search(r"\[[\s\S]*?\]", text)
    if not match:
        print("  warn: Claude returned no JSON", file=sys.stderr)
        return []
    try:
        return json.loads(match.group())
    except json.JSONDecodeError as e:
        print(f"  warn: JSON parse error — {e}", file=sys.stderr)
        return []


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


def build_blocks(stories: list[dict]) -> list[dict]:
    today = date.today().strftime("%B %d, %Y")
    blocks = [
        {
            "object": "block",
            "type": "callout",
            "callout": {
                "rich_text": [_text(
                    f"Daily AI automation digest · {today} · {len(stories)} stories curated by Claude"
                )],
                "icon": {"type": "emoji", "emoji": "⚡"},
                "color": "blue_background",
            },
        },
        {"object": "block", "type": "divider", "divider": {}},
    ]

    for i, story in enumerate(stories, 1):
        blocks += [
            {
                "object": "block",
                "type": "heading_3",
                "heading_3": {
                    "rich_text": [_text(f"{i}.  {story['headline']}")],
                    "color": "default",
                },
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
                "paragraph": {
                    "rich_text": [
                        _link_text(f"→  {story['source']}", story["url"], color="gray", italic=True)
                        if story.get("url") else _text(f"→  {story['source']}", color="gray", italic=True)
                    ]
                },
            },
            {"object": "block", "type": "divider", "divider": {}},
        ]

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


# ── Step 4: Post to Notion ───────────────────────────────────────────────────
def post_to_notion(stories: list[dict]) -> str:
    today = date.today().strftime("%B %d, %Y")
    payload = {
        "parent": {"page_id": NOTION_PARENT_PAGE_ID},
        "icon": {"type": "emoji", "emoji": "🤖"},
        "properties": {
            "title": {"title": [{"type": "text", "text": {"content": f"AI Automation Digest — {today}"}}]}
        },
        "children": build_blocks(stories),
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

    print("2/3  Curating with Claude...")
    stories = curate_with_claude(items)
    print(f"     {len(stories)} stories selected")

    if not stories:
        print("     No stories — aborting.", file=sys.stderr)
        sys.exit(1)

    print("3/3  Publishing to Notion...")
    url = post_to_notion(stories)
    print(f"     Published → {url}")


if __name__ == "__main__":
    main()
