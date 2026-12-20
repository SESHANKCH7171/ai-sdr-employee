#!/usr/bin/env python3
"""Scrape public LinkedIn job descriptions for US B2B SDR roles."""

from __future__ import annotations

import argparse
import csv
import random
import time
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_INPUT = BASE_DIR / "data" / "us-b2b-sdr-list-175.csv"
DEFAULT_OUTPUT = BASE_DIR / "output" / "us_b2b_sdr_jds_enriched.csv"
JOB_POSTING_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"

CHROME_USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36",
]

OUTPUT_FIELDNAMES = [
    "job_id",
    "job_url",
    "job_title",
    "company_name",
    "location",
    "seniority_level",
    "employment_type",
    "job_function",
    "industries",
    "salary_range",
    "posted_time",
    "full_jd_text",
]

CRITERIA_MAP = {
    "seniority level": "seniority_level",
    "employment type": "employment_type",
    "job function": "job_function",
    "industries": "industries",
}


def load_deduped_jobs(input_path: Path) -> list[dict[str, str]]:
    """Read input CSV and deduplicate rows by jobId while preserving order."""
    seen: set[str] = set()
    jobs: list[dict[str, str]] = []
    with input_path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            job_id = (row.get("jobId") or "").strip()
            if not job_id or job_id in seen:
                continue
            seen.add(job_id)
            jobs.append(
                {
                    "job_id": job_id,
                    "job_url": (row.get("jobUrl") or "").strip(),
                    "job_title": (row.get("jobTitle") or "").strip(),
                    "company_name": (row.get("companyName") or "").strip(),
                    "location": (row.get("location") or "").strip(),
                }
            )
    return jobs


def load_existing_job_ids(output_path: Path) -> set[str]:
    """Return job_ids already saved in the output CSV for resumability."""
    if not output_path.exists():
        return set()
    existing: set[str] = set()
    with output_path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            job_id = (row.get("job_id") or "").strip()
            if job_id:
                existing.add(job_id)
    return existing


def parse_job_html(html: str) -> dict[str, str]:
    """Extract job metadata and full description text from LinkedIn guest HTML."""
    soup = BeautifulSoup(html, "html.parser")

    fields: dict[str, str] = {
        "seniority_level": "",
        "employment_type": "",
        "job_function": "",
        "industries": "",
        "salary_range": "",
        "posted_time": "",
        "full_jd_text": "",
    }

    for item in soup.select("li.description__job-criteria-item"):
        header = item.select_one("h3.description__job-criteria-subheader")
        value = item.select_one("span.description__job-criteria-text")
        if not header or not value:
            continue
        key = CRITERIA_MAP.get(header.get_text(strip=True).lower())
        if key:
            fields[key] = value.get_text(strip=True)

    salary_el = soup.select_one("div.salary.compensation__salary, span.compensation__salary, .salary")
    if salary_el:
        fields["salary_range"] = salary_el.get_text(" ", strip=True)

    posted_el = soup.select_one("span.posted-time-ago__text, .posted-time-ago__text")
    if posted_el:
        fields["posted_time"] = posted_el.get_text(strip=True)

    jd_el = soup.select_one("div.show-more-less-html__markup") or soup.select_one("div.description__text")
    if jd_el:
        fields["full_jd_text"] = jd_el.get_text(separator="\n", strip=True)

    return fields


def fetch_job_html(
    client: httpx.Client,
    job_id: str,
    max_retries: int = 3,
    base_backoff: float = 2.0,
) -> tuple[int | None, str | None]:
    """Fetch guest job posting HTML with UA rotation and exponential backoff on 429/999."""
    url = JOB_POSTING_URL.format(job_id=job_id)

    for attempt in range(max_retries + 1):
        headers = {
            "User-Agent": random.choice(CHROME_USER_AGENTS),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        try:
            resp = client.get(url, headers=headers, timeout=20.0)
        except httpx.HTTPError as exc:
            if attempt < max_retries:
                delay = base_backoff * (2**attempt) + random.uniform(0.2, 1.0)
                print(f"[{job_id}] Request error ({exc}); retrying in {delay:.1f}s...")
                time.sleep(delay)
                continue
            return None, None

        if resp.status_code == 200:
            return 200, resp.text
        if resp.status_code == 404:
            return 404, None
        if resp.status_code in (429, 999):
            if attempt < max_retries:
                delay = base_backoff * (2**attempt) + random.uniform(0.5, 1.5)
                print(f"[{job_id}] HTTP {resp.status_code}; backing off {delay:.1f}s (attempt {attempt + 1}/{max_retries})...")
                time.sleep(delay)
                continue
            return resp.status_code, None

        return resp.status_code, None

    return None, None


def scrape_jds(
    input_path: Path,
    output_path: Path,
    limit: int | None = None,
) -> dict[str, int]:
    """Scrape LinkedIn JDs incrementally and return summary counts."""
    jobs = load_deduped_jobs(input_path)
    existing_ids = load_existing_job_ids(output_path)

    pending = [job for job in jobs if job["job_id"] not in existing_ids]
    if limit is not None:
        pending = pending[:limit]

    output_path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not output_path.exists() or output_path.stat().st_size == 0

    stats = {
        "total_deduped": len(jobs),
        "already_scraped": len(existing_ids),
        "attempted": len(pending),
        "saved_full_jds": 0,
        "skipped_404": 0,
        "failed_429_999": 0,
        "failed_other": 0,
    }

    with output_path.open("a", encoding="utf-8", newline="") as out_file:
        writer = csv.DictWriter(out_file, fieldnames=OUTPUT_FIELDNAMES)
        if write_header:
            writer.writeheader()
            out_file.flush()

        with httpx.Client(follow_redirects=True) as client:
            for idx, job in enumerate(pending, start=1):
                job_id = job["job_id"]
                status, html = fetch_job_html(client, job_id)

                if status == 404:
                    stats["skipped_404"] += 1
                    print(f"[{idx}/{len(pending)}] {job_id}: 404 Not Found (skipped)")
                elif status in (429, 999):
                    stats["failed_429_999"] += 1
                    print(f"[{idx}/{len(pending)}] {job_id}: HTTP {status} after retries (skipped)")
                elif status == 200 and html:
                    parsed = parse_job_html(html)
                    row = {**job, **parsed}
                    writer.writerow(row)
                    out_file.flush()
                    if parsed["full_jd_text"]:
                        stats["saved_full_jds"] += 1
                    print(f"[{idx}/{len(pending)}] {job_id}: saved (JD chars={len(parsed['full_jd_text'])})")
                else:
                    stats["failed_other"] += 1
                    print(f"[{idx}/{len(pending)}] {job_id}: failed with status={status}")

                if idx < len(pending):
                    time.sleep(random.uniform(2.5, 4.5))

    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Scrape public LinkedIn job descriptions.")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT, help="Path to input CSV")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Path to output CSV")
    parser.add_argument("--limit", type=int, default=None, help="Maximum number of new jobs to scrape")
    args = parser.parse_args()

    stats = scrape_jds(args.input, args.output, limit=args.limit)
    print("\nSummary:")
    for key, value in stats.items():
        print(f"  {key}: {value}")
    print(f"\nFull JDs saved: {stats['saved_full_jds']}")


if __name__ == "__main__":
    main()
