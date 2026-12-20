#!/usr/bin/env python3
"""Scrape seshankailabs.com and update perpetual brand & ICP memory JSON."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from openai import OpenAI

BASE_DIR = Path(__file__).resolve().parent.parent
MEMORY_PATH = BASE_DIR / "data" / "brand_memory.json"
HISTORY_PATH = BASE_DIR / "data" / "brand_memory_history.jsonl"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _fetch_page(client: httpx.Client, url: str) -> tuple[str, str, list[str]]:
    """Fetch a page and return (title, clean_text, same_domain_links)."""
    resp = client.get(url, headers={"User-Agent": USER_AGENT}, timeout=20.0, follow_redirects=True)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    title = soup.title.get_text(strip=True) if soup.title else ""
    base_host = urlparse(url).netloc.lower().removeprefix("www.")

    links: list[str] = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        full = urljoin(url, href).split("#")[0].rstrip("/")
        parsed = urlparse(full)
        if parsed.scheme in ("http", "https") and parsed.netloc.lower().removeprefix("www.") == base_host:
            if full not in links:
                links.append(full)

    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    lines = [line.strip() for line in soup.get_text(separator="\n", strip=True).splitlines() if line.strip()]
    clean_text = "\n".join(lines)
    return title, clean_text, links


def crawl_site(root_url: str, max_pages: int = 8) -> list[dict[str, str]]:
    """Crawl root_url and up to max_pages internal pages on the same domain."""
    normalized_root = root_url.strip().rstrip("/")
    if not normalized_root.startswith(("http://", "https://")):
        normalized_root = f"https://{normalized_root}"

    visited: set[str] = set()
    queue: list[str] = [normalized_root]
    pages: list[dict[str, str]] = []

    with httpx.Client() as client:
        while queue and len(pages) < max_pages:
            current = queue.pop(0)
            if current in visited:
                continue
            visited.add(current)
            try:
                title, text, links = _fetch_page(client, current)
                pages.append({"url": current, "title": title, "text": text[:6000]})
                for link in links:
                    if link not in visited and link not in queue:
                        queue.append(link)
            except Exception as exc:
                print(f"[warn] Skipped {current}: {exc}")
                # Fallback from www. to apex domain if SSL cert only covers apex
                parsed = urlparse(current)
                if parsed.netloc.startswith("www."):
                    apex_url = current.replace("://www.", "://", 1)
                    if apex_url not in visited and apex_url not in queue:
                        queue.insert(0, apex_url)

    return pages


def synthesize_brand_memory(site_url: str, pages: list[dict[str, str]]) -> dict[str, Any]:
    """Use Mesh API to distill scraped pages into perpetual brand & ICP memory JSON."""
    load_dotenv(BASE_DIR / ".env")
    api_key = os.getenv("MESH_API_KEY")
    base_url = os.getenv("MESH_BASE_URL", "https://api.meshapi.ai/v1")
    primary_model = os.getenv("MESH_PRIMARY_MODEL", "google/gemini-2.5-flash")
    fallback_model = os.getenv("MESH_FALLBACK_MODEL", "openai/gpt-4o-mini")

    if not api_key:
        raise RuntimeError("MESH_API_KEY is not configured in .env")

    client = OpenAI(base_url=base_url, api_key=api_key)
    corpus = "\n\n".join(
        f"=== PAGE: {p['url']} (title: {p['title']}) ===\n{p['text']}" for p in pages
    )

    prompt = (
        f"Analyze the live website crawl for {site_url} and produce a structured perpetual "
        "brand & ICP memory JSON object with these exact keys:\n"
        '- "brand_name": string\n'
        '- "positioning_statement": string (1-2 sentences)\n'
        '- "core_offers": array of objects, each with {"offer_name", "description", "ideal_buyer", "pain_solved"}\n'
        '- "client_dna": {"product_summary": string, "core_value_prop": string, '
        '"target_buyer_titles": array of strings, "proof_points": array of strings}\n'
        '- "icp_segments": array of 3-5 ideal B2B customer segments (e.g. B2B Lead Intelligence, '
        "Founder Executive Websites, Custom AI Employees)\n"
        '- "recommended_search_queries": array of 5 outbound prospecting search queries\n\n'
        f"Website Crawl:\n{corpus}"
    )

    last_exc: Exception | None = None
    for model in (primary_model, fallback_model):
        if not model:
            continue
        try:
            resp = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": "You are a B2B GTM & ICP strategist. Return strict JSON only."},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.2,
                response_format={"type": "json_object"},
            )
            raw = (resp.choices[0].message.content or "").strip()
            if raw.startswith("```"):
                raw = re.sub(r"^```(?:json)?\s*", "", raw)
                raw = re.sub(r"\s*```$", "", raw)
            return json.loads(raw)
        except Exception as exc:
            last_exc = exc

    raise RuntimeError(f"Mesh API synthesis failed: {last_exc}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Scrape website and update perpetual brand memory JSON.")
    parser.add_argument("--url", default="https://seshankailabs.com/", help="Website URL to scrape")
    parser.add_argument("--max-pages", type=int, default=8, help="Max internal pages to crawl")
    args = parser.parse_args()

    pages = crawl_site(args.url, max_pages=args.max_pages)
    if not pages:
        raise RuntimeError(f"Could not scrape any pages from {args.url}")

    combined_text = "\n".join(p["text"] for p in pages)
    content_hash = hashlib.sha256(combined_text.encode("utf-8")).hexdigest()[:16]

    synthesized = synthesize_brand_memory(args.url, pages)
    memory = {
        "site_url": args.url,
        "last_synced_at": datetime.now(timezone.utc).isoformat(),
        "content_hash": content_hash,
        "pages_crawled": len(pages),
        **synthesized,
        "raw_pages": [{"url": p["url"], "title": p["title"], "char_count": len(p["text"])} for p in pages],
    }

    MEMORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    MEMORY_PATH.write_text(json.dumps(memory, indent=2) + "\n", encoding="utf-8")

    with HISTORY_PATH.open("a", encoding="utf-8") as hist:
        hist.write(json.dumps({"synced_at": memory["last_synced_at"], "content_hash": content_hash, "pages_crawled": len(pages), "site_url": args.url}) + "\n")

    print(f"Synced {len(pages)} page(s) from {args.url} -> {MEMORY_PATH} (hash={content_hash})")


if __name__ == "__main__":
    main()
