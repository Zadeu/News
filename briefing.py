"""Morgenbriefing: sammelt RSS-Meldungen, lässt Claude filtern/zusammenfassen
und schickt das Ergebnis als Push (ntfy, optional Telegram)."""
import os
import sys
import calendar
import datetime as dt
from zoneinfo import ZoneInfo

import feedparser
import requests
from anthropic import Anthropic

# ---------------------------------------------------------------- Einstellungen
SEND_HOUR_BERLIN = 8          # Uhrzeit des Pushs (Europe/Berlin)
LOOKBACK_HOURS = 26           # nur Meldungen der letzten ~Tag
MAX_PER_FEED = 25
MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")

# Feed-URLs bei Bedarf anpassen/ergänzen. Defekte Feeds werden übersprungen.
FEEDS = {
    "Tagesschau Inland": "https://www.tagesschau.de/inland/index~rss2.xml",
    "Tagesschau Wirtschaft": "https://www.tagesschau.de/wirtschaft/index~rss2.xml",
    "Spiegel": "https://www.spiegel.de/schlagzeilen/index.rss",
    "Zeit": "https://newsfeed.zeit.de/index",
    "FAZ Wirtschaft": "https://www.faz.net/rss/aktuell/wirtschaft/",
    "Handelsblatt": "https://www.handelsblatt.com/contentexport/feed/top-themen",
    "Deutschlandfunk": "https://www.deutschlandfunk.de/nachrichten-100.rss",
    # Arbeitsrecht: eigene Feeds ergänzen, z. B. LTO, haufe.de, beck-aktuell
    # "LTO": "https://www.lto.de/...",
}

FILTERS = """\
1. ARBEITSRECHT: aktuelle Urteile (BAG, EuGH, LAG), Gesetzesvorhaben,
   Mindestlohn, Tarifrecht, Arbeitszeit, Homeoffice, Kündigungsschutz, Betriebsrat.
2. POLITIK DEUTSCHLAND: relevante Entscheidungen und Entwicklungen in Bundesregierung,
   Bundestag, Koalition, Haushalt, Gesetzgebung.
3. CORPORATE: Geschehnisse mit Einfluss auf Unternehmen: Konjunktur, Zinsen, Regulierung,
   Steuern, Lieferketten, Insolvenzen, Stellenabbau, M&A, EU-Recht, Energiepreise."""


def fetch_items():
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=LOOKBACK_HOURS)
    items = []
    for source, url in FEEDS.items():
        try:
            r = requests.get(url, timeout=20, headers={"User-Agent": "morgenbriefing/1.0"})
            r.raise_for_status()
            feed = feedparser.parse(r.content)
        except Exception as e:
            print(f"[warn] {source}: {e}", file=sys.stderr)
            continue
        for e in feed.entries[:MAX_PER_FEED]:
            ts = e.get("published_parsed") or e.get("updated_parsed")
            if ts:
                published = dt.datetime.fromtimestamp(calendar.timegm(ts), dt.timezone.utc)
                if published < cutoff:
                    continue
            items.append({
                "source": source,
                "title": e.get("title", "").strip(),
                "summary": (e.get("summary", "") or "")[:300].strip(),
            })
    return items


def summarize(items):
    lines = [f"- [{i['source']}] {i['title']} | {i['summary']}" for i in items]
    prompt = f"""Du erstellst ein Morgenbriefing für eine Fach- und Führungskraft im Corporate-Bereich.

Filter:
{FILTERS}

Regeln:
- Nutze AUSSCHLIESSLICH die unten gelieferten Meldungen. Nichts erfinden, nichts ergänzen.
- Pro Filter maximal 3 Punkte, jeweils 1-2 Sätze, sachlich, mit Quelle in Klammern.
- Gibt es zu einem Filter nichts Relevantes, schreibe "Nichts Relevantes".
- Format: Klartext, keine Markdown-Syntax. Abschnittsüberschriften mit Emoji:
  ⚖️ Arbeitsrecht / 🏛️ Politik DE / 🏢 Corporate
- Gesamtlänge unter 1800 Zeichen.

Meldungen:
{chr(10).join(lines)}"""
    client = Anthropic()  # liest ANTHROPIC_API_KEY
    resp = client.messages.create(
        model=MODEL, max_tokens=1200,
        messages=[{"role": "user", "content": prompt}],
    )
    return "".join(b.text for b in resp.content if b.type == "text").strip()


def push_ntfy(text, title):
    topic = os.getenv("NTFY_TOPIC")
    if not topic:
        return False
    server = os.getenv("NTFY_SERVER", "https://ntfy.sh")
    r = requests.post(
        f"{server}/{topic}", data=text.encode("utf-8"), timeout=20,
        headers={"Title": title, "Tags": "newspaper"},
    )
    r.raise_for_status()
    return True


def push_telegram(text):
    token, chat = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (token and chat):
        return False
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat, "text": text}, timeout=20,
    )
    r.raise_for_status()
    return True


def main():
    now = dt.datetime.now(ZoneInfo("Europe/Berlin"))
    # GitHub-Cron läuft in UTC; zwei Trigger decken Sommer-/Winterzeit ab.
    if not os.getenv("FORCE") and now.hour != SEND_HOUR_BERLIN:
        print(f"Berlin-Uhrzeit {now:%H:%M}, nicht {SEND_HOUR_BERLIN} Uhr. Überspringe.")
        return
    items = fetch_items()
    if not items:
        text = "Heute keine Meldungen abrufbar (Feeds prüfen)."
    else:
        text = summarize(items)
    title = f"Morgenbriefing {now:%d.%m.}"
    sent = push_ntfy(text, title)
    sent = push_telegram(f"{title}\n\n{text}") or sent
    print(text)
    if not sent:
        print("[warn] Kein Push-Kanal konfiguriert (NTFY_TOPIC oder Telegram).", file=sys.stderr)


if __name__ == "__main__":
    main()
