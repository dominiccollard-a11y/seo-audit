import argparse
import csv
import time
import re
from collections import deque, defaultdict
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse, urldefrag
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
import urllib.robotparser as robotparser
import xml.etree.ElementTree as ET

DEFAULT_BASE_URL = "https://octopusev.com/"
DEFAULT_MAX_PAGES = 100
DEFAULT_DELAY_SECONDS = 1.0
USER_AGENT = "seo-audit-bot/1.0"

SKIP_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".ico", ".bmp",
    ".pdf", ".zip", ".rar", ".7z", ".tar", ".gz", ".mp4", ".mp3",
    ".avi", ".mov", ".wmv", ".m4a", ".woff", ".woff2", ".ttf",
    ".eot", ".css", ".js"
}

class PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_title = False
        self.in_h1 = False
        self.in_script = False
        self.in_style = False
        self.title = ""
        self.h1s = []
        self.meta_description = ""
        self.meta_robots = ""
        self.canonical = ""
        self.text_parts = []
        self.links = []
        self.current_h1_parts = []

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        if tag == "title":
            self.in_title = True
        elif tag == "h1":
            self.in_h1 = True
            self.current_h1_parts = []
        elif tag == "meta":
            name = attrs_dict.get("name", "").lower()
            if name == "description" and not self.meta_description:
                self.meta_description = attrs_dict.get("content", "").strip()
            if name == "robots" and not self.meta_robots:
                self.meta_robots = attrs_dict.get("content", "").strip()
        elif tag == "link":
            rel = attrs_dict.get("rel", "").lower()
            if "canonical" in rel and not self.canonical:
                self.canonical = attrs_dict.get("href", "").strip()
        elif tag == "a":
            href = attrs_dict.get("href")
            if href:
                self.links.append(href)
        elif tag == "script":
            self.in_script = True
        elif tag == "style":
            self.in_style = True

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        elif tag == "h1":
            self.in_h1 = False
            h1_text = "".join(self.current_h1_parts).strip()
            if h1_text:
                self.h1s.append(h1_text)
            self.current_h1_parts = []
        elif tag == "script":
            self.in_script = False
        elif tag == "style":
            self.in_style = False

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        if self.in_h1:
            self.current_h1_parts.append(data)
        if not (self.in_script or self.in_style):
            text = data.strip()
            if text:
                self.text_parts.append(text)


def fetch_url(url):
    req = Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urlopen(req, timeout=30) as response:
            status = response.status
            final_url = response.geturl()
            content_type = response.headers.get("Content-Type", "")
            body = response.read()
            return status, final_url, content_type, body
    except HTTPError as err:
        return err.code, url, err.headers.get("Content-Type", ""), err.read()
    except URLError:
        return None, url, "", b""


def is_html(content_type, url):
    if "text/html" in content_type.lower():
        return True
    parsed = urlparse(url)
    ext = parsed.path.lower()
    return ext.endswith("/") or not any(ext.endswith(extn) for extn in SKIP_EXTENSIONS)


def normalize_url(url):
    url, _ = urldefrag(url)
    return url


def allowed_domain(url, base_netloc):
    return urlparse(url).netloc == base_netloc


def get_word_count(text_parts):
    text = " ".join(text_parts)
    words = re.findall(r"\b\w+\b", text)
    return len(words)


def parse_sitemap(xml_bytes):
    urls = []
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return urls
    ns = ""
    if root.tag.startswith("{"):
        ns = root.tag.split("}")[0] + "}"
    if root.tag.endswith("sitemapindex"):
        for loc in root.findall(f"{ns}sitemap/{ns}loc"):
            if loc.text:
                urls.append(loc.text.strip())
    elif root.tag.endswith("urlset"):
        for loc in root.findall(f"{ns}url/{ns}loc"):
            if loc.text:
                urls.append(loc.text.strip())
    return urls


def collect_from_sitemap(rp, base_netloc, sitemap_url, max_pages, delay_seconds):
    status, final_url, content_type, body = fetch_url(sitemap_url)
    time.sleep(delay_seconds)
    if status != 200 or b"<loc" not in body:
        return []
    urls = []
    sitemap_urls = parse_sitemap(body)
    for sitemap_url in sitemap_urls:
        if sitemap_url.endswith(".xml"):
            s_status, _, _, s_body = fetch_url(sitemap_url)
            time.sleep(delay_seconds)
            if s_status == 200:
                urls.extend(parse_sitemap(s_body))
        else:
            urls.append(sitemap_url)
    filtered = []
    for url in urls:
        url = normalize_url(url)
        if allowed_domain(url, base_netloc) and rp.can_fetch(USER_AGENT, url):
            filtered.append(url)
        if len(filtered) >= max_pages:
            break
    return filtered


def crawl_site(rp, base_netloc, base_url, max_pages, delay_seconds):
    seen = set()
    queue = deque([base_url])
    results = []
    while queue and len(results) < max_pages:
        url = normalize_url(queue.popleft())
        if url in seen:
            continue
        seen.add(url)
        if not allowed_domain(url, base_netloc):
            continue
        if not rp.can_fetch(USER_AGENT, url):
            continue
        parsed = urlparse(url)
        if any(parsed.path.lower().endswith(ext) for ext in SKIP_EXTENSIONS):
            continue

        results.append(url)
        status, final_url, content_type, body = fetch_url(url)
        time.sleep(delay_seconds)
        if status and is_html(content_type, final_url):
            parser = PageParser()
            try:
                parser.feed(body.decode("utf-8", errors="ignore"))
            except Exception:
                continue
            for link in parser.links:
                absolute = urljoin(final_url, link)
                absolute = normalize_url(absolute)
                if allowed_domain(absolute, base_netloc) and absolute not in seen:
                    queue.append(absolute)
    return results


def audit_pages(urls, delay_seconds):
    rows = []
    for url in urls:
        status, final_url, content_type, body = fetch_url(url)
        time.sleep(delay_seconds)
        title = ""
        meta_description = ""
        h1_count = 0
        first_h1 = ""
        canonical = ""
        meta_robots = ""
        word_count = 0
        if status and is_html(content_type, final_url):
            parser = PageParser()
            parser.feed(body.decode("utf-8", errors="ignore"))
            title = parser.title.strip()
            meta_description = parser.meta_description
            h1_count = len(parser.h1s)
            first_h1 = parser.h1s[0] if parser.h1s else ""
            canonical = parser.canonical
            meta_robots = parser.meta_robots
            word_count = get_word_count(parser.text_parts)
        rows.append({
            "url": url,
            "status": status,
            "final_url": final_url,
            "title": title,
            "meta_description": meta_description,
            "h1_count": h1_count,
            "first_h1": first_h1,
            "canonical": canonical,
            "meta_robots": meta_robots,
            "word_count": word_count,
        })
    return rows


def analyze(rows):
    issues = defaultdict(list)
    for row in rows:
        url = row["final_url"] or row["url"]
        status = row["status"]
        if status is None or status >= 400:
            issues["Errors"].append(url)
        if not row["title"]:
            issues["Missing title"].append(url)
        elif len(row["title"]) < 30:
            issues["Short title (<30 chars)"].append(url)
        elif len(row["title"]) > 60:
            issues["Long title (>60 chars)"].append(url)
        if not row["meta_description"]:
            issues["Missing meta description"].append(url)
        elif len(row["meta_description"]) < 70:
            issues["Short meta description (<70 chars)"].append(url)
        elif len(row["meta_description"]) > 160:
            issues["Long meta description (>160 chars)"].append(url)
        if row["h1_count"] == 0:
            issues["Missing H1"].append(url)
        elif row["h1_count"] > 1:
            issues["Multiple H1s"].append(url)
        if not row["canonical"]:
            issues["Missing canonical"].append(url)
        if "noindex" in (row["meta_robots"] or "").lower():
            issues["Noindex meta robots"].append(url)
        if row["word_count"] and row["word_count"] < 300:
            issues["Low word count (<300)"].append(url)
    return issues


def write_report(rows, issues, report_path="fixes.md"):
    priority_order = [
        "Errors",
        "Noindex meta robots",
        "Missing title",
        "Missing meta description",
        "Missing H1",
        "Multiple H1s",
        "Missing canonical",
        "Short title (<30 chars)",
        "Long title (>60 chars)",
        "Short meta description (<70 chars)",
        "Long meta description (>160 chars)",
        "Low word count (<300)",
    ]

    with open(report_path, "w", encoding="utf-8") as f:
        f.write("# Prioritized SEO Fixes for octopusev.com\n\n")
        f.write(f"Pages audited: {len(rows)}\n\n")
        fetch_failures = [row for row in rows if row["status"] is None]
        if fetch_failures:
            f.write("## Crawl status\n")
            f.write(
                f"- {len(fetch_failures)} pages could not be fetched in this run "
                "(status unavailable). Re-run in an environment with outbound HTTPS access.\n\n"
            )
        for issue in priority_order:
            urls = issues.get(issue, [])
            if not urls:
                continue
            f.write(f"## {issue} ({len(urls)})\n")
            for url in urls[:20]:
                f.write(f"- {url}\n")
            if len(urls) > 20:
                f.write(f"- ...and {len(urls) - 20} more\n")
            f.write("\n")


def read_urls_file(path, base_netloc, max_pages):
    urls = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            url = line.strip()
            if not url:
                continue
            url = normalize_url(url)
            if allowed_domain(url, base_netloc):
                urls.append(url)
            if len(urls) >= max_pages:
                break
    return urls


def parse_args():
    parser = argparse.ArgumentParser(description="On-page SEO audit crawler.")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--sitemap-url", default=None)
    parser.add_argument("--urls-file", default=None)
    parser.add_argument("--max-pages", type=int, default=DEFAULT_MAX_PAGES)
    parser.add_argument("--delay", type=float, default=DEFAULT_DELAY_SECONDS)
    return parser.parse_args()


def main():
    args = parse_args()
    base_url = args.base_url
    sitemap_url = args.sitemap_url or urljoin(base_url, "sitemap.xml")
    max_pages = args.max_pages
    delay_seconds = args.delay

    parsed_base = urlparse(base_url)
    base_netloc = parsed_base.netloc

    rp = robotparser.RobotFileParser()
    rp.set_url(urljoin(base_url, "robots.txt"))
    try:
        rp.read()
        time.sleep(delay_seconds)
    except Exception:
        pass

    urls = []
    if args.urls_file:
        urls = read_urls_file(args.urls_file, base_netloc, max_pages)
    if not urls:
        urls = collect_from_sitemap(rp, base_netloc, sitemap_url, max_pages, delay_seconds)
    if not urls:
        urls = crawl_site(rp, base_netloc, base_url, max_pages, delay_seconds)

    rows = audit_pages(urls, delay_seconds)

    with open("pages.csv", "w", newline="", encoding="utf-8") as csvfile:
        fieldnames = [
            "url", "status", "final_url", "title", "meta_description",
            "h1_count", "first_h1", "canonical", "meta_robots", "word_count"
        ]
        writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    issues = analyze(rows)
    write_report(rows, issues)


if __name__ == "__main__":
    main()
