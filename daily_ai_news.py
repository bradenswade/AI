#!/usr/bin/env python3
"""
Daily AI Automation News → Notion
Runs daily via cron. Fetches RSS feeds, curates with Claude, appends to the
'AI updates daily log' Notion page.
"""
import json
import os
import re
import sys
from datetime import date

import xml.etree.ElementTree as ET

import httpx
from anthropic import Anthropic

# ── Config ──────────────────────────────────────────────────────────────────
NOTION_TOKEN = os.environ["NOTION_TOKEN"]
NOTION_HEADERS = {
    "Authorization": f"Bearer {NOTION_TOKEN}",
    "Notion-Version": "2022-06-28",
    "Content-Type": "application/json",
}
TARGET_PAGE_TITLE = "AI updates daily log"

RSS_FEEDS = [
    # General AI / automation
    "https://techcrunch.com/category/artificial-intelligence/feed/",
    "https://venturebeat.com/category/ai/feed/",
    "https://www.theverge.com/ai-artificial-intelligence/rss/index.xml",
    "https://feeds.arstechnica.com/arstechnica/technology-lab",
    "https://www.wired.com/feed/tag/artificial-intelligence/latest/rss",
    # Claude / Anthropic
    "https://www.anthropic.com/rss.xml",
]

CLAUDE_CODE_FEED = "https://code.claude.com/docs/en/whats-new"

client = Anthropic()


# ── Step 1: Fetch headlines ──────────────────────────────────────────────────
_NS = {"atom": "http://www.w3.org/2005/Atom"}


def _parse_rss(xml_bytes: bytes, source_url: str, max_items: int) -> list[dict]:
    root = ET.fromstring(xml_bytes)
    items = []

    # Atom feed
    if root.tag.endswith("}feed") or root.tag == "feed":
        feed_title = (root.findtext("{http://www.w3.org/2005/Atom}title") or source_url)
        for entry in root.findall("{http://www.w3.org/2005/Atom}entry")[:max_items]:
            title = entry.findtext("{http://www.w3.org/2005/Atom}title") or ""
            summary = entry.findtext("{http://www.w3.org/2005/Atom}summary") or \
                      entry.findtext("{http://www.w3.org/2005/Atom}content") or ""
            link_el = entry.find("{http://www.w3.org/2005/Atom}link[@rel='alternate']")
            if link_el is None:
                link_el = entry.find("{http://www.w3.org/2005/Atom}link")
            link = link_el.get("href", "") if link_el is not None else ""
            items.append({
                "title": title.strip(),
                "snippet": re.sub(r"<[^>]+>", "", summary)[:600].strip(),
                "url": link,
                "source": feed_title,
            })
        return items

    # RSS 2.0
    channel = root.find("channel")
    if channel is None:
        return items
    feed_title = channel.findtext("title") or source_url
    for item in channel.findall("item")[:max_items]:
        title = item.findtext("title") or ""
        desc = item.findtext("description") or ""
        link = item.findtext("link") or ""
        items.append({
            "title": title.strip(),
            "snippet": re.sub(r"<[^>]+>", "", desc)[:600].strip(),
            "url": link.strip(),
            "source": feed_title,
        })
    return items


def fetch_headlines(max_per_feed: int = 6) -> list[dict]:
    all_items = []
    with httpx.Client(timeout=15, follow_redirects=True) as http:
        for url in RSS_FEEDS:
            try:
                resp = http.get(url, headers={"User-Agent": "claude-news-bot/1.0"})
                resp.raise_for_status()
                parsed = _parse_rss(resp.content, url, max_per_feed)
                all_items.extend(parsed)
            except Exception as e:
                print(f"  warn: feed error {url[:60]} — {e}", file=sys.stderr)
    return all_items


# ── Step 2: Curate with Claude ───────────────────────────────────────────────
def curate_with_claude(items: list[dict]) -> dict:
    blob = "\n\n".join(
        f"[{i['source']}] {i['title']}\n{i['snippet']}\n{i['url']}"
        for i in items
    )

    resp = client.messages.create(
        model="claude-opus-4-7",
        max_tokens=3000,
        system=(
            "You are a sharp AI news editor specialising in automation, agents, and LLMs. "
            "You cut fluff and write in a confident, direct style."
        ),
        messages=[{
            "role": "user",
            "content": (
                "From the raw feed below, produce TWO sections:\n\n"
                "1. CLAUDE CODE UPDATES: Pick the 5 most significant Claude Code / Anthropic "
                "developer-tool updates from the feed (features, rate limits, model upgrades, etc.).\n"
                "2. AI AUTOMATION: Pick 3 other top stories about AI automation, agents, or "
                "workflows from the last 24 h. Skip duplicates and PR fluff.\n\n"
                "Total max 8 stories across both sections.\n\n"
                "Return STRICT JSON only (no markdown wrapper):\n"
                '{\n'
                '  "claude_code": [\n'
                '    {"headline": "...", "summary": "Two punchy sentences.", '
                '"why_it_matters": "One sentence.", "source": "...", "url": "..."}\n'
                '  ],\n'
                '  "ai_automation": [\n'
                '    {"headline": "...", "summary": "Two punchy sentences.", '
                '"why_it_matters": "One sentence.", "source": "...", "url": "..."}\n'
                '  ]\n'
                '}\n\n'
                f"Feed:\n{blob}"
            ),
        }],
    )

    text = resp.content[0].text
    match = re.search(r"\{[\s\S]*\}", text)
    if not match:
        print("  warn: Claude returned no JSON", file=sys.stderr)
        return {"claude_code": [], "ai_automation": []}
    try:
        return json.loads(match.group())
    except json.JSONDecodeError as e:
        print(f"  warn: JSON parse error — {e}", file=sys.stderr)
        return {"claude_code": [], "ai_automation": []}


# ── Step 3: Find the target Notion page ─────────────────────────────────────
def find_page_id(title: str) -> str:
    resp = httpx.post(
        "https://api.notion.com/v1/search",
        headers=NOTION_HEADERS,
        json={"query": title, "filter": {"property": "object", "value": "page"}},
        timeout=15,
    )
    resp.raise_for_status()
    results = resp.json().get("results", [])
    for r in results:
        page_title = ""
        props = r.get("properties", {})
        for prop in props.values():
            if prop.get("type") == "title":
                rich = prop.get("title", [])
                page_title = "".join(t.get("plain_text", "") for t in rich)
                break
        if page_title.lower().strip() == title.lower().strip():
            return r["id"]
    raise RuntimeError(
        f"Notion page '{title}' not found. "
        "Make sure the integration is shared with that page."
    )


# ── Step 4: Build Notion blocks ──────────────────────────────────────────────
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


def _story_blocks(story: dict, index: int) -> list[dict]:
    blocks = [
        {
            "object": "block",
            "type": "heading_3",
            "heading_3": {"rich_text": [_text(f"{index}.  {story['headline']}")]},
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
    ]
    source_rich = (
        [_link_text(f"→  {story['source']}", story["url"], color="gray", italic=True)]
        if story.get("url")
        else [_text(f"→  {story['source']}", color="gray", italic=True)]
    )
    blocks.append({
        "object": "block",
        "type": "paragraph",
        "paragraph": {"rich_text": source_rich},
    })
    return blocks


def build_blocks(data: dict) -> list[dict]:
    today = date.today().strftime("%B %d, %Y")
    claude_stories = data.get("claude_code", [])
    auto_stories = data.get("ai_automation", [])
    total = len(claude_stories) + len(auto_stories)

    blocks: list[dict] = [
        # Date divider heading
        {
            "object": "block",
            "type": "heading_2",
            "heading_2": {"rich_text": [_text(today)], "color": "blue"},
        },
        # Summary callout
        {
            "object": "block",
            "type": "callout",
            "callout": {
                "rich_text": [_text(
                    f"⚡ Daily AI digest · {total} stories · curated by Claude"
                )],
                "icon": {"type": "emoji", "emoji": "🤖"},
                "color": "blue_background",
            },
        },
        {"object": "block", "type": "divider", "divider": {}},
    ]

    # Claude Code section
    if claude_stories:
        blocks.append({
            "object": "block",
            "type": "heading_3",
            "heading_3": {
                "rich_text": [_text("🛠  Claude Code Updates")],
                "color": "purple_background",
            },
        })
        for i, story in enumerate(claude_stories, 1):
            blocks.extend(_story_blocks(story, i))
        blocks.append({"object": "block", "type": "divider", "divider": {}})

    # AI Automation section
    if auto_stories:
        blocks.append({
            "object": "block",
            "type": "heading_3",
            "heading_3": {
                "rich_text": [_text("🌐  AI Automation & Industry")],
                "color": "green_background",
            },
        })
        for i, story in enumerate(auto_stories, 1):
            blocks.extend(_story_blocks(story, i))
        blocks.append({"object": "block", "type": "divider", "divider": {}})

    blocks.append({
        "object": "block",
        "type": "paragraph",
        "paragraph": {
            "rich_text": [_text(
                f"Auto-generated · {today}",
                color="gray", italic=True,
            )]
        },
    })
    return blocks


# ── Step 5: Append blocks to existing Notion page ───────────────────────────
def append_to_page(page_id: str, blocks: list[dict]) -> None:
    # Notion API accepts max 100 blocks per request
    for chunk_start in range(0, len(blocks), 100):
        chunk = blocks[chunk_start:chunk_start + 100]
        resp = httpx.patch(
            f"https://api.notion.com/v1/blocks/{page_id}/children",
            headers=NOTION_HEADERS,
            json={"children": chunk},
            timeout=30,
        )
        resp.raise_for_status()


# ── Main ─────────────────────────────────────────────────────────────────────
def main():
    print("1/4  Fetching RSS feeds...")
    items = fetch_headlines()
    print(f"     {len(items)} raw items from {len(RSS_FEEDS)} feeds")

    print("2/4  Curating with Claude...")
    data = curate_with_claude(items)
    cc = data.get("claude_code", [])
    aa = data.get("ai_automation", [])
    print(f"     {len(cc)} Claude Code stories + {len(aa)} AI automation stories selected")

    if not cc and not aa:
        print("     No stories — aborting.", file=sys.stderr)
        sys.exit(1)

    print(f"3/4  Finding '{TARGET_PAGE_TITLE}' in Notion...")
    page_id = find_page_id(TARGET_PAGE_TITLE)
    print(f"     Found page {page_id}")

    print("4/4  Appending today's digest...")
    blocks = build_blocks(data)
    append_to_page(page_id, blocks)
    print(f"     Done — {len(blocks)} blocks appended to '{TARGET_PAGE_TITLE}'")


if __name__ == "__main__":
    main()
