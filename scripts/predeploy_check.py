#!/usr/bin/env python3
"""Check a committed site release and its undeployed Cloudflare version.

Usage: python3 scripts/predeploy_check.py --preview-url https://<version>-verity-works-site.<account>.workers.dev
Use --local-only while editing; it does not qualify a release for deployment.
Unauthenticated 401 checks do not establish source privacy or password strength.
"""

import argparse
from html.parser import HTMLParser
from pathlib import Path
import re
import subprocess
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
CLIENT_LINKS = {
    "Weekday Brew": "https://weekdaybrewcoffee.com/",
    "Ready to Respond": "https://www.readytorespond.net/",
    "LOWD": "https://www.staylowd.com/",
}
WORK_IMAGES = {
    "weekday-brew-site-preview.jpg": b"\xff\xd8\xff",
    "weekday-brew-logo.png": b"\x89PNG\r\n\x1a\n",
    "ready-to-respond-site-preview.png": b"\x89PNG\r\n\x1a\n",
    "ready-to-respond-mark.png": b"\x89PNG\r\n\x1a\n",
    "lowd-site-preview.png": b"\x89PNG\r\n\x1a\n",
    "lowd-mark.png": b"\x89PNG\r\n\x1a\n",
}
PROTECTED_PATHS = (
    "/signalfoundry.html",
    "/signalfoundry/docs/rubric-v1.html",
    "/snapshots/wright-elder-injury/",
)
ACTIVE_PREVIEW_IMAGES = (
    "weekday-brew-v1/assets/weekday-brew-logo.png",
    "weekday-brew-v1/assets/instagram-post-1.png",
    "weekday-brew-v1/assets/instagram-post-2.png",
    "weekday-brew-v1/assets/instagram-post-3.png",
    "weekday-brew-v1/assets/instagram-post-4.png",
)


class WorkSection(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found = False
        self.depth = 0
        self.links = set()
        self.images = set()
        self.text = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "section" and attributes.get("id") == "work":
            self.found = True
            self.depth = 1
        elif tag == "section" and self.depth:
            self.depth += 1
        if self.depth:
            if tag == "a" and attributes.get("href"):
                self.links.add(attributes["href"])
            if tag == "img" and attributes.get("src"):
                self.images.add(attributes["src"].lstrip("/"))

    def handle_endtag(self, tag):
        if tag == "section" and self.depth:
            self.depth -= 1

    def handle_data(self, data):
        if self.depth:
            self.text.append(data)


def check_page(html, css, errors, label):
    section = WorkSection()
    section.feed(html)
    if not section.found:
        errors.append(f"{label}: missing #work section")
    if 'href="/#work"' not in html and 'href="#work"' not in html:
        errors.append(f"{label}: missing Work navigation link")
    content = " ".join(section.text)
    for name, link in CLIENT_LINKS.items():
        if name not in content or link not in section.links:
            errors.append(f"{label}: missing {name} card or destination")
    for path in WORK_IMAGES:
        if path not in section.images:
            errors.append(f"{label}: missing image reference {path}")
    for selector in (".work-section", ".work-gallery", ".featured-work"):
        if selector not in css:
            errors.append(f"{label}: missing CSS selector {selector}")


def fetch(base, path):
    request = Request(
        urljoin(base + "/", path.lstrip("/")),
        headers={"User-Agent": "curl/8.0", "Cache-Control": "no-cache"},
    )
    try:
        with urlopen(request, timeout=15) as response:
            return response.status, response.read()
    except HTTPError as error:
        return error.code, b""


def git_output(*args):
    return subprocess.check_output(
        ["git", *args], cwd=ROOT, text=True, stderr=subprocess.STDOUT, timeout=20
    ).strip()


def check_git(errors):
    if git_output("branch", "--show-current") != "main":
        errors.append("release source must be on main")
    if git_output("status", "--porcelain"):
        errors.append("release source has uncommitted files")
    local_head = git_output("rev-parse", "HEAD")
    remote_head = git_output("ls-remote", "origin", "refs/heads/main").split()[0]
    if local_head != remote_head:
        errors.append("release source does not match GitHub main")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview-url", help="undeployed Cloudflare Worker version URL")
    mode.add_argument("--local-only", action="store_true", help="check files while editing")
    args = parser.parse_args()
    errors = []

    html = (ROOT / "public/index.html").read_text(encoding="utf-8")
    css = (ROOT / "public/styles.css").read_text(encoding="utf-8")
    check_page(html, css, errors, "local source")
    for path, signature in WORK_IMAGES.items():
        image = ROOT / "public" / path
        if not image.is_file() or image.stat().st_size < 1000 or not image.read_bytes().startswith(signature):
            errors.append(f"local source: missing or invalid image {path}")
    for path in ACTIVE_PREVIEW_IMAGES:
        if not (ROOT / "public" / path).is_file():
            errors.append(f"local source: missing active preview image {path}")

    if args.preview_url:
        parsed = urlparse(args.preview_url)
        if (parsed.scheme != "https" or not parsed.hostname
                or not re.match(r"^[0-9a-f]{8}-verity-works-site\..+\.workers\.dev$", parsed.hostname)
                or parsed.path not in ("", "/")):
            parser.error("--preview-url must be a version-specific HTTPS workers.dev root")
        try:
            check_git(errors)
            status, body = fetch(args.preview_url, "/")
            css_status, css_body = fetch(args.preview_url, "/styles.css")
            if status == 200 and css_status == 200:
                check_page(body.decode("utf-8"), css_body.decode("utf-8"), errors, "preview")
            else:
                errors.append(f"preview: homepage/CSS returned {status}/{css_status}, expected 200/200")
            for path, signature in WORK_IMAGES.items():
                image_status, image_body = fetch(args.preview_url, "/" + path)
                if image_status != 200 or not image_body.startswith(signature):
                    errors.append(f"preview: {path} returned {image_status} or invalid image data")
            for path in ACTIVE_PREVIEW_IMAGES:
                image_status, image_body = fetch(args.preview_url, "/" + path)
                if image_status != 200 or not image_body.startswith(b"\x89PNG\r\n\x1a\n"):
                    errors.append(f"preview: {path} returned {image_status} or invalid image data")
            for path in PROTECTED_PATHS:
                gate_status, _ = fetch(args.preview_url, path)
                if gate_status != 401:
                    errors.append(f"preview: {path} returned {gate_status}, expected 401")
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired, URLError, UnicodeError) as error:
            errors.append(f"release verification failed: {error}")

    if errors:
        for error in errors:
            print("FAIL:", error)
        return 1
    print("PASS: client work, images, and styles" + ("; preview returned 401 on protected routes; clean GitHub main" if args.preview_url else " (local only)"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
