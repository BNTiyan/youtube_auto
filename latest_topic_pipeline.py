#!/usr/bin/env python3
"""
Generate a daily "latest topic" content package from recent tech/AI headlines.

The output JSON is shaped like a tech content config file so it can be passed
directly into tech_video_creator.py and shorts_creator.py.
"""

import argparse
import json
from filename_utils import video_slug
from feedback import feedback_context
import os
import re
import sys
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import requests
from llm_client import generate_json


GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
DEFAULT_QUERY = (
    '(LLM OR "AI model" OR "AI agent" OR "machine learning" OR "deep learning" '
    'OR "system design" OR "open source AI" OR "vector database" OR "neural network" '
    'OR "transformer" OR "RAG" OR "MCP" OR "generative AI" OR "software architecture") '
    '(architecture OR breakthrough OR release OR benchmark OR algorithm OR "how it works" OR explained)'
)
NOISE_KEYWORDS = (
    "shares", "stock", "stocks", "nasdaq", "dow jones", "investor", "revenue",
    "quarterly earnings", "valuation", "fundraising", "partner with", "partners with",
    "partnership", "sponsorship", "deal with", "signs agreement", "sues", "lawsuit",
    "antitrust", "court", "subpoena", "copyright lawsuit", "divorce", "celebrity"
)
DEFAULT_MODEL = "gemini-2.5-flash"
LOCAL_TZ = ZoneInfo("America/Detroit")
DEFAULT_SOURCE_URL = os.environ.get("LATEST_TOPIC_SOURCE_URL", "")
DEFAULT_CHANNEL = "navadisha"
TELUGU_CHAR_RE = re.compile(r"[\u0C00-\u0C7F]")
TIMESTAMP_RE = re.compile(r"^\s*\d{1,2}:\d{2}\s*[–-]\s*\d{1,2}:\d{2}\s*$")


def build_manual_items(source_topic: str, source_notes: str = "") -> list[dict]:
    topic = normalize_sentence(source_topic).rstrip(".")
    notes = normalize_sentence(source_notes) if source_notes else ""
    title = topic if not notes else f"{topic} - {notes}"
    return [
        {
            "title": title,
            "link": "",
            "source": "manual_input",
            "published_at": datetime.now(LOCAL_TZ).isoformat(),
        }
    ]


def build_manual_topic_prompt(source_topic: str, source_text: str, source_notes: str, today_label: str) -> str:
    return f"""You are preparing an original educational YouTube video package from a manually submitted topic.

Today is {today_label}.

Topic:
{source_topic}

User-provided source text:
{source_text}

Optional notes:
{source_notes or "None"}

Return ONLY valid JSON with this exact shape:
{{
  "category": "ai",
  "headline": "Clean source headline based on the topic",
  "source": "manual_input",
  "published_at": "{datetime.now(LOCAL_TZ).isoformat()}",
  "video_topic": "Short clean topic title for the video",
  "video_summary": "2 to 3 sentence original educational summary based on the user text",
  "short_text": "1 to 2 short spoken-friendly sentences for a vertical short",
  "points": ["point 1", "point 2", "point 3", "point 4"],
  "search_terms": "Pexels-friendly visual search terms",
  "topic_tags": ["tag1", "tag2", "tag3", "tag4", "tag5"]
}}

Rules:
- Keep the final package original and educational
- Preserve the key idea from the user text, but rewrite it clearly
- category must be one of: ai, llm, rag, database, mcp, science, general
- video_topic must be under 70 characters
- points must be short and easy to narrate
- topic_tags must be lowercase
- Use science for astronomy and other science topics; use general for other subjects. Never force AI framing onto unrelated topics.
- if the topic is general AI or product news, prefer category "ai"
- preserve the language of the user-provided text
"""


def slugify(text: str) -> str:
    return video_slug(text)


def normalize_sentence(text: str) -> str:
    text = re.sub(r"\s+", " ", (text or "").strip())
    text = text.replace("—", "-").replace("–", "-")
    if text and text[-1] not in ".!?":
        text += "."
    return text


def detect_language(source_text: str, requested_lang: str = "en") -> str:
    requested_lang = (requested_lang or "en").strip()
    if requested_lang != "en":
        return requested_lang
    if TELUGU_CHAR_RE.search(source_text or ""):
        return "te"
    return requested_lang


def _clean_script_line(line: str) -> str:
    line = (line or "").strip()
    if not line:
        return ""
    if TIMESTAMP_RE.match(line):
        return ""
    if line.startswith("*") and line.endswith("*"):
        return ""
    line = re.sub(r"[✨🌟😨💔🙏📖]+", "", line).strip()
    line = line.strip('"').strip("“”")
    return line


def _excerpt(text: str, limit: int = 180) -> str:
    text = re.sub(r"\s+", " ", (text or "").strip())
    if len(text) <= limit:
        return text
    clipped = text[:limit].rsplit(" ", 1)[0].strip()
    return f"{clipped}..."


def extract_manual_sections(source_text: str) -> list[dict]:
    lines = source_text.splitlines()
    sections = []
    current = None

    for raw_line in lines:
        line = raw_line.rstrip()
        if TIMESTAMP_RE.match(line.strip()):
            if current and current.get("narration"):
                sections.append(current)
            current = {"timestamp": line.strip(), "heading": "", "narration_lines": []}
            continue

        if current is None:
            continue

        cleaned = _clean_script_line(line)
        if not cleaned:
            continue

        if not current["heading"]:
            current["heading"] = cleaned
        else:
            current["narration_lines"].append(cleaned)

    if current and current.get("narration_lines"):
        sections.append(current)

    normalized = []
    for idx, section in enumerate(sections, 1):
        narration = "\n".join(section.get("narration_lines", [])).strip()
        if not narration:
            continue
        heading = section.get("heading") or f"Section {idx}"
        normalized.append(
            {
                "title": heading,
                "timestamp": section.get("timestamp", ""),
                "narration": narration,
                "slide_text": _excerpt(narration, limit=150),
            }
        )
    return normalized


def build_manual_script_package(source_topic: str, source_text: str, source_notes: str, channel: str, lang: str) -> dict:
    sections = extract_manual_sections(source_text)
    merged_notes = normalize_sentence(source_notes) if source_notes else ""
    summary_source = sections[0]["narration"] if sections else source_text
    video_summary = _excerpt(re.sub(r"\s+", " ", summary_source), limit=220)
    points = [section["title"] for section in sections[:5]] or [
        "Main idea",
        "Important moment",
        "Key takeaway",
    ]
    category = "general" if channel == "childishdreamer" else "ai"
    return {
        "category": category,
        "headline": source_topic,
        "source": "manual_script",
        "published_at": datetime.now(LOCAL_TZ).isoformat(),
        "video_topic": source_topic[:68],
        "video_summary": video_summary,
        "short_text": video_summary,
        "points": points,
        "search_terms": source_topic,
        "topic_tags": ["manual", "script", "explainer", "story"],
        "sections": sections,
        "language": lang,
        "notes": merged_notes,
    }


def _looks_like_feed(content_type: str, text: str) -> bool:
    ct = (content_type or "").lower()
    sample = (text or "")[:400].lstrip().lower()
    return (
        "xml" in ct
        or "rss" in ct
        or sample.startswith("<?xml")
        or sample.startswith("<rss")
        or sample.startswith("<feed")
    )


class RecentLinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self._current_href = None
        self._text_parts = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "a":
            return
        attr_map = dict(attrs)
        href = (attr_map.get("href") or "").strip()
        if href:
            self._current_href = href
            self._text_parts = []

    def handle_data(self, data):
        if self._current_href is not None:
            self._text_parts.append(data)

    def handle_endtag(self, tag):
        if tag.lower() != "a" or self._current_href is None:
            return
        text = normalize_sentence(" ".join(self._text_parts)).strip()
        text = text[:-1] if text.endswith(".") else text
        if len(text) >= 25:
            self.links.append({"title": text, "href": self._current_href})
        self._current_href = None
        self._text_parts = []


def fetch_recent_headlines(query: str, limit: int = 12) -> list[dict]:
    rss_url = "https://news.google.com/rss/search"
    response = requests.get(
        rss_url,
        params={"q": f"{query} when:1d", "hl": "en-US", "gl": "US", "ceid": "US:en"},
        timeout=20,
    )
    response.raise_for_status()

    root = ET.fromstring(response.content)
    raw_items = []
    filtered_items = []
    for item in root.findall("./channel/item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub_date_raw = (item.findtext("pubDate") or "").strip()
        source_el = item.find("source")
        source = (source_el.text or "").strip() if source_el is not None and source_el.text else ""

        pub_date = ""
        if pub_date_raw:
            try:
                pub_date = parsedate_to_datetime(pub_date_raw).astimezone(LOCAL_TZ).isoformat()
            except Exception:
                pub_date = pub_date_raw

        if title:
            item_entry = {
                "title": title,
                "link": link,
                "source": source,
                "published_at": pub_date,
            }
            raw_items.append(item_entry)
            title_lower = title.lower()
            if not any(noise in title_lower for noise in NOISE_KEYWORDS):
                filtered_items.append(item_entry)

    # Prefer filtered technical items; fall back to raw items if filter is too aggressive
    items = filtered_items if len(filtered_items) >= 3 else raw_items
    return items[:limit]


def fetch_items_from_feed_url(source_url: str, limit: int = 12) -> list[dict]:
    response = requests.get(source_url, timeout=20, headers={"User-Agent": "youtube-auto/1.0"})
    response.raise_for_status()
    root = ET.fromstring(response.content)

    items = []
    for item in root.findall("./channel/item")[:limit]:
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub_date_raw = (item.findtext("pubDate") or "").strip()
        source_el = item.find("source")
        source = (source_el.text or "").strip() if source_el is not None and source_el.text else source_url
        pub_date = ""
        if pub_date_raw:
            try:
                pub_date = parsedate_to_datetime(pub_date_raw).astimezone(LOCAL_TZ).isoformat()
            except Exception:
                pub_date = pub_date_raw
        if title:
            items.append({"title": title, "link": link, "source": source, "published_at": pub_date})

    if items:
        return items

    ns = {"atom": "http://www.w3.org/2005/Atom"}
    for entry in root.findall("./atom:entry", ns)[:limit]:
        title = (entry.findtext("atom:title", default="", namespaces=ns) or "").strip()
        pub_date = (entry.findtext("atom:updated", default="", namespaces=ns) or "").strip()
        link = ""
        for link_el in entry.findall("atom:link", ns):
            href = (link_el.attrib.get("href") or "").strip()
            if href:
                link = href
                break
        if title:
            items.append({"title": title, "link": link, "source": source_url, "published_at": pub_date})
    return items


def fetch_items_from_html_url(source_url: str, limit: int = 12) -> list[dict]:
    response = requests.get(source_url, timeout=20, headers={"User-Agent": "youtube-auto/1.0"})
    response.raise_for_status()
    parser = RecentLinkParser()
    parser.feed(response.text)

    seen = set()
    items = []
    for link in parser.links:
        href = urljoin(source_url, link["href"])
        key = (link["title"].lower(), href)
        if key in seen:
            continue
        seen.add(key)
        items.append(
            {
                "title": link["title"],
                "link": href,
                "source": source_url,
                "published_at": "",
            }
        )
        if len(items) >= limit:
            break
    return items


def fetch_items_from_source_url(source_url: str, limit: int = 12) -> list[dict]:
    response = requests.get(source_url, timeout=20, headers={"User-Agent": "youtube-auto/1.0"})
    response.raise_for_status()
    if _looks_like_feed(response.headers.get("Content-Type", ""), response.text):
        try:
            ET.fromstring(response.content)
        except ET.ParseError:
            return fetch_items_from_html_url(source_url, limit=limit)
        return fetch_items_from_feed_url(source_url, limit=limit)
    return fetch_items_from_html_url(source_url, limit=limit)


def build_prompt(headlines: list[dict], today_label: str) -> str:
    headlines_json = json.dumps(headlines, indent=2)
    return f"""You are an elite Computer Science Educator and YouTube creator (in the style of 3Blue1Brown, Fireship, and ByteByteGo).
Today is {today_label}.

Below is a JSON array of recent technical developments and trending headlines:
{headlines_json}

Your goal: Select the single most technically interesting trend from today and transform it into a 100% PURE LEARNING / EDUCATIONAL EXPLAINER VIDEO.

CRITICAL INSTRUCTIONS — ONLY LEARNING VIDEOS:
1. NEVER FRAME THIS AS NEWS:
   - Do NOT say "In today's news", "Company X announced Y", or report press releases.
   - Do NOT make a video about corporate announcements or business deals.
2. EXTRACT AND TEACH THE CORE TECHNICAL CONCEPT:
   - Identify the underlying technology, architecture, algorithm, or engineering mechanism behind the headline.
   - Teach HOW IT WORKS so any software engineer or tech enthusiast learns something profound.
   Examples of transformation:
   - Trend about a new model -> Teach the architecture: "How Mixture of Experts (MoE) Works", "What is Test-Time Compute in AI?".
   - Trend about AI tools / agents -> Teach the protocol: "What is Model Context Protocol (MCP)?", "How AI Agents Call APIs".
   - Trend about databases / data -> Teach the system design: "Why In-Memory Databases Beat Disk", "How Vector Search Works".
   - Trend about efficiency / chips -> Teach the hardware concept: "How Quantization Compresses Massive Neural Networks".
3. RETENTION HOOK:
   - The first sentence must be a gripping question or curiosity gap (e.g. "Have you ever wondered why...", "Here is the exact architecture behind...").
4. STRUCTURED SECTIONS:
   - Provide 3-4 structured teaching sections with clear titles, concise slide text, and conversational spoken narration.

Return ONLY valid JSON with this exact shape:
{{
  "category": "ai",
  "headline": "The inspiring headline",
  "source": "Source name",
  "published_at": "{today_label}",
  "video_topic": "Compelling concept learning title under 65 chars (e.g. 'How Mixture of Experts Works in AI')",
  "video_summary": "3 to 4 sentence educational masterclass explaining the problem, how the technology works, and why engineers should care.",
  "short_text": "Engaging 40-50 second spoken breakdown for YouTube Shorts with an immediate 3-second curiosity hook and step-by-step concept walkthrough.",
  "points": [
    "Core Problem: The bottleneck or challenge old systems faced",
    "Architecture: How the new mechanism or algorithm operates step-by-step",
    "Comparison: Why this outperforms traditional methods",
    "Production Design: How engineering systems implement this in practice",
    "Key Takeaway: The fundamental mental model to remember"
  ],
  "sections": [
    {{
      "title": "The Engineering Challenge",
      "narration": "Curiosity hook explaining the challenge developers or models face and why old methods hit a bottleneck.",
      "slide_text": "The core engineering challenge and why old methods hit a limit."
    }},
    {{
      "title": "How the Technology Works",
      "narration": "Step-by-step explanation of the core technical mechanism, routing, or algorithm.",
      "slide_text": "Step-by-step breakdown of the underlying mechanism."
    }},
    {{
      "title": "Real-World Impact & Takeaways",
      "narration": "How production systems use this today, efficiency gains, and what software engineers should know.",
      "slide_text": "Production implementation and key developer takeaways."
    }}
  ],
  "search_terms": "Visual terms for diagrams, system architecture, and tech illustrations",
  "topic_tags": ["tag1", "tag2", "tag3", "tag4", "tag5"]
}}

Rules:
- category must be one of: ai, llm, rag, database, devops, mcp, security, science
- video_topic must be an educational concept title, NEVER a news headline
- points and sections must teach computer science, AI, and software engineering principles
- Keep topic_tags lowercase
"""


def choose_topic_with_gemini(headlines: list[dict]) -> dict:
    today_label = datetime.now(LOCAL_TZ).strftime("%B %d, %Y")
    return generate_json(build_prompt(headlines, today_label))


def choose_manual_topic_with_gemini(source_topic: str, source_text: str, source_notes: str) -> dict:
    today_label = datetime.now(LOCAL_TZ).strftime("%B %d, %Y")
    return generate_json(build_manual_topic_prompt(source_topic, source_text, source_notes, today_label) + feedback_context(source_topic, "script"))


def fallback_topic(headlines: list[dict]) -> dict:
    chosen = headlines[0]
    title = chosen["title"]
    clean_topic = re.sub(r"\s*[-|–]\s*.*$", "", title).strip()
    clean_topic = re.sub(r"\s*\|\s*.*$", "", clean_topic).strip()
    concept_title = f"{clean_topic} Explained" if not clean_topic.lower().startswith("how") else clean_topic
    return {
        "category": "ai",
        "headline": title,
        "source": chosen.get("source", ""),
        "published_at": chosen.get("published_at", ""),
        "video_topic": concept_title[:68],
        "video_summary": normalize_sentence(
            f"In this technical deep dive, we break down the architecture and core engineering principles behind {clean_topic}. "
            "Learn how it works under the hood and why this technical approach delivers breakthrough efficiency for software developers."
        ),
        "short_text": normalize_sentence(
            f"Ever wondered how {clean_topic} actually works? Here is the underlying architecture and why it matters."
        ),
        "points": [
            "The engineering problem: Traditional approaches face scaling bottlenecks",
            "Core mechanism: How the architecture routes and processes data efficiently",
            "Performance gains: Drastic improvements in speed and memory footprint",
            "Production takeaway: How engineers can build and apply this concept",
        ],
        "sections": [
            {
                "title": f"The Problem {clean_topic} Solves",
                "narration": f"Have you ever wondered why {clean_topic} is getting so much attention? Traditional systems struggled with efficiency and scale.",
                "slide_text": f"Why traditional architectures hit a bottleneck and how {clean_topic} changes the paradigm.",
            },
            {
                "title": "How the Architecture Works",
                "narration": "Under the hood, the system uses streamlined data routing to achieve high throughput without redundant compute.",
                "slide_text": "A step-by-step breakdown of the underlying mechanism and data flow.",
            },
            {
                "title": "Key Engineering Takeaways",
                "narration": "For developers and engineers, this represents a major architectural shift towards modular, efficient systems.",
                "slide_text": "Production implementation insights and the key mental model to remember.",
            },
        ],
        "search_terms": "artificial intelligence architecture neural network diagram",
        "topic_tags": ["ai", "engineering", "architecture", "coding", "software"],
    }


def fallback_manual_topic(source_topic: str, source_text: str, source_notes: str) -> dict:
    merged = normalize_sentence(" ".join(part for part in [source_text, source_notes] if part))
    return {
        "category": "ai",
        "headline": source_topic,
        "source": "manual_input",
        "published_at": datetime.now(LOCAL_TZ).isoformat(),
        "video_topic": source_topic[:68],
        "video_summary": merged or normalize_sentence(f"{source_topic} is today's topic. In this video, we explain what it means and why it matters."),
        "short_text": normalize_sentence(f"{source_topic}. Here's the quick version and why it matters."),
        "points": [
            "What the topic is about",
            "Why people are paying attention",
            "What the main takeaway is",
            "What to watch next",
        ],
        "search_terms": "artificial intelligence technology software innovation",
        "topic_tags": ["ai", "technology", "explainer", "news", "software"],
    }


def _as_text(value, sep: str = " ") -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return sep.join(str(item).strip() for item in value if str(item).strip()).strip()
    if isinstance(value, dict):
        return sep.join(str(item).strip() for item in value.values() if str(item).strip()).strip()
    return str(value).strip()


def normalize_topic_package(data: dict, channel: str = DEFAULT_CHANNEL) -> dict:
    channel = (channel or DEFAULT_CHANNEL).lower()
    category = _as_text(data.get("category") or "ai").lower()
    if channel == "childishdreamer":
        category = "general"
    elif category not in {"ai", "llm", "rag", "database", "devops", "mcp", "security", "science", "general"}:
        category = "ai"

    video_topic = _as_text(data.get("video_topic")) or "Latest AI Topic"
    summary_raw = re.sub(r"^(?:curiosity hook|hook)\s*:\s*", "", _as_text(data.get("video_summary")), flags=re.I)
    short_raw = re.sub(r"^(?:curiosity hook|hook)\s*:\s*", "", _as_text(data.get("short_text")), flags=re.I)
    summary = normalize_sentence(summary_raw)
    short_text = normalize_sentence(short_raw or summary)
    raw_points = data.get("points", [])
    if isinstance(raw_points, str):
        raw_points = [raw_points]
    points = [normalize_sentence(_as_text(p)) for p in raw_points if _as_text(p)]
    raw_sections = data.get("sections", [])
    sections = [section for section in raw_sections if isinstance(section, dict) and section] if isinstance(raw_sections, list) else []
    if not points:
        points = [
            "What happened today.",
            "Why this matters.",
            "What could happen next.",
        ]

    raw_tags = data.get("topic_tags", [])
    if isinstance(raw_tags, str):
        raw_tags = [t.strip() for t in raw_tags.split(",") if t.strip()]

    topic_slug = slugify(video_topic)
    package = {
        "channel": channel,
        "category": category,
        "video_topic": video_topic,
        "topic_slug": topic_slug,
        "headline": _as_text(data.get("headline")) or video_topic,
        "source": _as_text(data.get("source")),
        "published_at": _as_text(data.get("published_at")),
        "video_summary": summary,
        "short_text": short_text,
        "points": points[:5],
        "sections": sections,
        "language": _as_text(data.get("language")) or "en",
        "search_terms": _as_text(data.get("search_terms"), sep=", ") or video_topic,
        "topic_tags": [str(t).strip().lower() for t in raw_tags if str(t).strip()][:8],
    }
    package["creator_config"] = {
        category: {
            "items": [
                {
                    "name": video_topic,
                    "explanation": summary,
                    "points": package["points"],
                    "fact": short_text,
                    "search_terms": package["search_terms"],
                    "headline": package["headline"],
                    "source": package["source"],
                    "published_at": package["published_at"],
                    "sections": package["sections"],
                    "language": package["language"],
                    "audience": data.get("audience", ""),
                }
            ]
        }
    }
    return package


def write_outputs(output_path: str, topic: dict):
    github_output = os.environ.get("GITHUB_OUTPUT", "")
    if not github_output:
        return
    values = {
        "config_path": output_path,
        "topic_name": topic["video_topic"],
        "topic_slug": topic["topic_slug"],
        "topic_channel": topic.get("channel", DEFAULT_CHANNEL),
        "topic_category": topic["category"],
        "topic_language": topic.get("language", "en"),
        "topic_headline": topic["headline"],
        "topic_source": topic["source"],
        "topic_summary": topic["video_summary"],
        "topic_origin_url": topic.get("origin_url", ""),
    }
    with open(github_output, "a", encoding="utf-8") as fh:
        for key, value in values.items():
            safe = str(value).replace("\n", " ").strip()
            fh.write(f"{key}={safe}\n")


def main():
    parser = argparse.ArgumentParser(description="Generate today's latest-topic config package.")
    parser.add_argument("--channel", default=DEFAULT_CHANNEL, help="Target channel: navadisha or childishdreamer")
    parser.add_argument("--lang", default="en", help="Narration language hint carried through the workflow")
    parser.add_argument("--source-topic", default="", help="Manual topic input for today's video")
    parser.add_argument("--source-text", default="", help="Manual source text to convert into a video")
    parser.add_argument("--source-notes", default="", help="Optional extra notes/context for the manual topic")
    parser.add_argument("--query", default=DEFAULT_QUERY, help="Google News RSS search query")
    parser.add_argument("--source-url", default=DEFAULT_SOURCE_URL, help="Optional public source URL or feed to use as the primary topic source")
    parser.add_argument("--limit", type=int, default=12, help="Max headlines to analyze")
    parser.add_argument(
        "--output",
        default="generated/latest_topic_package.json",
        help="Where to write the generated config package",
    )
    args = parser.parse_args()
    channel = (args.channel or DEFAULT_CHANNEL).strip().lower()
    if channel not in {"navadisha", "childishdreamer"}:
        print(f"❌  Unsupported channel: {channel}")
        sys.exit(1)
    lang = detect_language(args.source_text.strip(), args.lang)

    headlines = []
    manual_mode = bool(args.source_topic.strip())
    if manual_mode:
        headlines = build_manual_items(args.source_topic, args.source_notes)
        print("✍️  Using manual topic input from workflow.")
    elif args.source_url:
        try:
            headlines = fetch_items_from_source_url(args.source_url, limit=args.limit)
            print(f"🔎  Fetched {len(headlines)} recent items from source URL.")
        except Exception as e:
            print(f"⚠️   Source URL fetch failed: {e}")
            print("     Falling back to Google News RSS.")

    if not headlines:
        try:
            headlines = fetch_recent_headlines(args.query, limit=args.limit)
            print(f"📰  Fetched {len(headlines)} recent headlines from Google News.")
        except Exception as e:
            print(f"❌  Failed to fetch headlines: {e}")
            sys.exit(1)

    if not headlines:
        print("❌  No recent headlines found.")
        sys.exit(1)
    try:
        if manual_mode and channel == "childishdreamer":
            from kids_content import generate_kids_lesson
            raw_topic = generate_kids_lesson(args.source_topic.strip(), "\n".join([args.source_text, args.source_notes]), lang)
            print("Built a source-grounded lesson for ages 8–12.")
        elif manual_mode:
            source_text = args.source_text.strip()
            if len(source_text) >= 500 or extract_manual_sections(source_text):
                raw_topic = build_manual_script_package(
                    args.source_topic.strip(),
                    source_text,
                    args.source_notes.strip(),
                    channel=channel,
                    lang=lang,
                )
                print("🧾  Preserved the manual script as multi-section narration.")
            else:
                raw_topic = choose_manual_topic_with_gemini(
                    args.source_topic.strip(),
                    source_text,
                    args.source_notes.strip(),
                )
                raw_topic["language"] = lang
                print("🤖  LLM built the manual topic package.")
        else:
            raw_topic = choose_topic_with_gemini(headlines)
            raw_topic["language"] = lang
            print("🤖  LLM selected today's topic.")
        if channel == "childishdreamer" and raw_topic.get("audience") != "8-12":
            from kids_content import generate_kids_lesson
            raw_topic = generate_kids_lesson(raw_topic["video_topic"], raw_topic.get("video_summary", "") + "\n" + "\n".join(raw_topic.get("points", [])), lang)
    except Exception as e:
        if channel == "childishdreamer" or os.getenv("LLM_PROVIDER", "").lower() == "ollama" or not os.getenv("GEMINI_API_KEY"):
            raise RuntimeError("Local topic generation failed; no video package was created") from e
        print(f"⚠️   LLM topic selection failed: {e}")
        if manual_mode:
            print("     Falling back to a local manual package.")
            raw_topic = fallback_manual_topic(
                args.source_topic.strip(),
                args.source_text.strip(),
                args.source_notes.strip(),
            )
            raw_topic["language"] = lang
        else:
            print("     Falling back to the top headline.")
            raw_topic = fallback_topic(headlines)
            raw_topic["language"] = lang

    topic = normalize_topic_package(raw_topic, channel=channel)
    topic["origin_url"] = args.source_url or ""
    output_path = os.path.abspath(args.output)
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as fh:
        json.dump(topic["creator_config"], fh, indent=2)

    write_outputs(output_path, topic)

    print("\n✅  Latest topic package ready")
    print(f"    Topic    : {topic['video_topic']}")
    print(f"    Category : {topic['category']}")
    print(f"    Headline : {topic['headline']}")
    if topic["source"]:
        print(f"    Source   : {topic['source']}")
    print(f"    Config   : {output_path}")


if __name__ == "__main__":
    main()
