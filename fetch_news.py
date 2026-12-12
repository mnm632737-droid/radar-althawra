#!/usr/bin/env python3
"""Fetch news server-side (GitHub Actions) into news.json.

The browser app cannot reliably read publishers directly (CORS) and the
public CORS relays are rate-limited/dead, so this script fetches every
category, suggested source and suggested keyword from Google News RSS
(and Saba's official feed directly) and writes one same-origin
news.json that the app polls every 30 seconds.
"""
import concurrent.futures
import datetime
import email.utils
import html as html_lib
import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Accept": "application/rss+xml, application/xml, text/xml, */*",
}
GNEWS = "https://news.google.com/rss/search?q={q}&hl=ar&gl=YE&ceid=YE:ar"


def gnews(query):
    return GNEWS.format(q=urllib.parse.quote(query))


def fetch(url, timeout=20):
    last = None
    for _ in range(2):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as res:
                return res.read()
        except Exception as exc:  # retry once, then report
            last = exc
    raise last


def text_of(item, tag):
    el = item.find(tag)
    return (el.text or "").strip() if el is not None and el.text else ""


def parse_feed(raw, override=None, limit=25):
    root = ET.fromstring(raw)
    out = []
    for item in root.iter("item"):
        title = html_lib.unescape(text_of(item, "title")).strip()
        link = text_of(item, "link")
        if not title or not link:
            continue
        source_el = item.find("source")
        source = (source_el.text or "").strip() if source_el is not None else ""
        domain = ""
        if source_el is not None and source_el.get("url"):
            domain = urllib.parse.urlparse(source_el.get("url")).hostname or ""
            domain = domain.replace("www.", "")
        if source and title.endswith(" - " + source):
            title = title[: -(len(source) + 3)].strip()
        pub = text_of(item, "pubDate")
        ts = None
        if pub:
            try:
                dt = email.utils.parsedate_to_datetime(pub)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=datetime.timezone.utc)
                ts = int(dt.timestamp() * 1000)
            except Exception:
                ts = None
        if override:
            source, domain = override["name"], override["domain"]
        guid = text_of(item, "guid") or link
        out.append({
            "id": ("src:" + domain + ":" if override else "") + guid,
            "title": title,
            "link": link,
            "source": source or domain or "مصدر غير معروف",
            "domain": domain,
            "ts": ts,
        })
        if len(out) >= limit:
            break
    out.sort(key=lambda a: a["ts"] or 0, reverse=True)
    return out


def job_category(cat):
    return ("categories", cat["slug"], parse_feed(fetch(cat["feed"])))


def job_source(src):
    override = {"name": src["name"], "domain": src["domain"]}
    attempts = []
    if src.get("feedUrl"):
        attempts.append(src["feedUrl"])
    attempts.append(gnews("site:%s when:7d" % src["domain"]))
    parts = src["domain"].split(".")
    if len(parts) > 2:  # arabic.rt.com -> site:rt.com
        attempts.append(gnews("site:%s when:7d" % ".".join(parts[-2:])))
    origin = "{0.scheme}://{0.netloc}".format(urllib.parse.urlparse(src["url"]))
    attempts += [origin + p for p in
                 ("/rss", "/feed", "/rss.xml", "/feed.xml", "/atom.xml")]
    last = None
    for url in attempts:
        try:
            arts = parse_feed(fetch(url, timeout=12), override)
            if arts:
                return ("sources", src["domain"], arts)
        except Exception as exc:
            last = exc
    raise last or ValueError("empty feed")


def job_keyword(kw):
    return ("keywords", kw, parse_feed(fetch(gnews(kw + " when:3d"))))


def main():
    with open("feeds.json", encoding="utf-8") as fh:
        cfg = json.load(fh)
    try:
        with open("news.json", encoding="utf-8") as fh:
            previous = json.load(fh)
    except Exception:
        previous = {}
    result = {"categories": {}, "sources": {}, "keywords": {}, "errors": {}}
    jobs = ([(job_category, c) for c in cfg["categories"]]
            + [(job_source, s) for s in cfg["sources"]]
            + [(job_keyword, k) for k in cfg["keywords"]])
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(fn, arg): (fn.__name__, arg) for fn, arg in jobs}
        for fut in concurrent.futures.as_completed(futures):
            name, arg = futures[fut]
            key = arg["slug"] if isinstance(arg, dict) and "slug" in arg else \
                arg["domain"] if isinstance(arg, dict) else arg
            try:
                section, k, arts = fut.result()
                if arts:
                    result[section][k] = arts
                else:
                    raise ValueError("empty feed")
            except Exception as exc:
                # keep yesterday's articles for this bucket instead of zero
                section = {"job_category": "categories",
                           "job_source": "sources",
                           "job_keyword": "keywords"}[name]
                old = (previous.get(section) or {}).get(key)
                if old:
                    result[section][k] = old
                result["errors"][section + ":" + str(key)] = str(exc)[:120]
    now = datetime.datetime.now(datetime.timezone.utc)
    result["updatedAt"] = now.isoformat()
    result["updatedAtMs"] = int(now.timestamp() * 1000)
    with open("news.json", "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, separators=(",", ":"))
    counts = {s: sum(len(v) for v in result[s].values())
              for s in ("categories", "sources", "keywords")}
    print("news.json", counts, "errors", len(result["errors"]))


if __name__ == "__main__":
    main()
