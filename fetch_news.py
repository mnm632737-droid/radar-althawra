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



def fetch_saba(previous_arts):
    """All of Saba, not only keyword matches: official RSS (latest 20)
    plus homepage and category pages, merged by story id, newest 80."""
    override = {"name": "وكالة سبأ", "domain": "sabanew.net"}
    by_id = {}
    # keep known timestamps/titles from the previous run
    for a in previous_arts or []:
        m = re.search(r"(\d+)$", a.get("link", ""))
        if m:
            by_id[int(m.group(1))] = a
    try:
        for a in parse_feed(fetch("https://sabanew.net/rss.php?lang=ar"),
                            override, limit=60):
            m = re.search(r"(\d+)$", a["link"])
            if m:
                by_id[int(m.group(1))] = a
    except Exception:
        pass
    pages = ["https://sabanew.net/"] + [
        "https://sabanew.net/category/ar/%d/" % c for c in range(6)]
    anchor = re.compile(
        r'<a[^>]+href="(/story/ar/(\d+))"[^>]*>(.*?)</a>', re.S)
    for page in pages:
        try:
            body = fetch(page, timeout=15).decode("utf-8", "ignore")
        except Exception:
            continue
        for path, sid, inner in anchor.findall(body):
            title = re.sub(r"\s+", " ",
                           re.sub(r"<[^>]+>", " ", inner)).strip()
            title = html_lib.unescape(title)
            if not title or len(title) < 8:
                continue
            sid = int(sid)
            if sid not in by_id:
                by_id[sid] = {
                    "id": "src:sabanew.net:https://sabanew.net" + path,
                    "title": title,
                    "link": "https://sabanew.net" + path,
                    "source": "وكالة سبأ",
                    "domain": "sabanew.net",
                    "ts": None,
                }
    if not by_id:
        raise ValueError("empty Saba feed")
    newest = max(by_id)
    # drop old pinned stories far behind the newest id
    arts = [a for sid, a in by_id.items() if sid > newest - 300]
    arts.sort(key=lambda a: int(re.search(r"(\d+)$", a["link"]).group(1)),
              reverse=True)
    arts = arts[:80]
    # estimate missing timestamps from story-id distance so ordering
    # and relative times stay sensible between RSS-known items
    now_ms = int(datetime.datetime.now(datetime.timezone.utc).timestamp() * 1000)
    for a in arts:
        if not a.get("ts"):
            sid = int(re.search(r"(\d+)$", a["link"]).group(1))
            a["ts"] = now_ms - (newest - sid) * 15 * 60 * 1000
    return arts

def job_category(cat):
    return ("categories", cat["slug"], parse_feed(fetch(cat["feed"])))


PREVIOUS = {}


def job_source(src):
    if src["domain"] == "sabanew.net":
        return ("sources", src["domain"],
                fetch_saba((PREVIOUS.get("sources") or {}).get("sabanew.net")))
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
    PREVIOUS.clear(); PREVIOUS.update(previous)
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
    # Retention: varied news 20 hours, sources/keywords (incl. Saba)
    # only the latest 5 hours -- keeps news.json, the repo history
    # and phone storage small.
    now = datetime.datetime.now(datetime.timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    limits = {"categories": 20 * 3600e3, "sources": 5 * 3600e3,
              "keywords": 5 * 3600e3}
    for section, max_age in limits.items():
        for key in list(result[section]):
            result[section][key] = [
                a for a in result[section][key]
                if not a.get("ts") or now_ms - a["ts"] <= max_age]
            if not result[section][key]:
                del result[section][key]
    # If the articles did not change, keep the previous timestamp so
    # the workflow commits nothing and repo history does not grow.
    def snapshot(d):
        return {k: d.get(k) for k in ("categories", "sources", "keywords")}
    if previous and snapshot(previous) == snapshot(result):
        result["updatedAt"] = previous.get("updatedAt")
        result["updatedAtMs"] = previous.get("updatedAtMs")
    else:
        result["updatedAt"] = now.isoformat()
        result["updatedAtMs"] = now_ms
    with open("news.json", "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, separators=(",", ":"))
    counts = {s: sum(len(v) for v in result[s].values())
              for s in ("categories", "sources", "keywords")}
    print("news.json", counts, "errors", len(result["errors"]))


if __name__ == "__main__":
    main()
