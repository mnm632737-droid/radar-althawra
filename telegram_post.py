#!/usr/bin/env python3
"""Post new radar news to a Telegram channel via the official Bot API.

Runs in GitHub Actions after fetch_news.py. Which sources/windows are
posted is controlled by telegram.json; already-posted article ids are
kept in telegram_state.json so nothing is sent twice. The bot token
and channel id come from GitHub Actions secrets, never from files.
"""
import html
import json
import os
import sys
import urllib.parse
import urllib.request

MAX_PER_RUN = 20


def load(name, fallback):
    try:
        with open(name, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return fallback


def selected_articles(news, cfg):
    out, seen = [], set()
    pools = []
    for domain in cfg.get("sources", []):
        pools += (news.get("sources") or {}).get(domain, [])
    for slug in cfg.get("categories", []):
        pools += (news.get("categories") or {}).get(slug, [])
    for kw in cfg.get("keywords", []):
        pools += (news.get("keywords") or {}).get(kw, [])
    for art in pools:
        if art.get("id") and art["id"] not in seen and art.get("title"):
            seen.add(art["id"])
            out.append(art)
    out.sort(key=lambda a: a.get("ts") or 0)
    return out


def send(token, chat_id, art):
    text = "📰 <b>%s</b>\n%s\n%s" % (
        html.escape(art["title"]),
        html.escape(art.get("source") or ""),
        html.escape(art.get("link") or ""),
    )
    data = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": "false",
    }).encode()
    req = urllib.request.Request(
        "https://api.telegram.org/bot%s/sendMessage" % token, data=data)
    with urllib.request.urlopen(req, timeout=20) as res:
        return json.load(res).get("ok", False)


def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    cfg = load("telegram.json", {"sources": ["sabanew.net"]})
    news = load("news.json", {})
    state = load("telegram_state.json", {"posted": []})
    posted = set(state.get("posted", []))
    fresh = [a for a in selected_articles(news, cfg)
             if a["id"] not in posted]
    if not token or not chat_id:
        print("Telegram secrets not set; %d new articles would post. "
              "Marking current selection as seen so enabling later "
              "does not flood the channel." % len(fresh))
        state["posted"] = sorted(posted | {a["id"] for a in fresh})[-3000:]
        with open("telegram_state.json", "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False)
        return
    sent = 0
    for art in fresh[:MAX_PER_RUN]:
        try:
            if send(token, chat_id, art):
                posted.add(art["id"])
                sent += 1
        except Exception as exc:
            print("send failed:", str(exc)[:120], file=sys.stderr)
            break
    state["posted"] = sorted(posted)[-3000:]
    with open("telegram_state.json", "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False)
    print("posted %d, remaining %d" % (sent, max(0, len(fresh) - sent)))


if __name__ == "__main__":
    main()
