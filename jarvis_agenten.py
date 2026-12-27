"""
Jarvis Agenten (laeuft jede Stunde auf GitHub, nach jarvis_paper.py)
===================================================================
Die Idee kommt aus dem "Day Trader skill" von Jake Schincariol
(github.com/Jakeschincariol/day-trader-skill, MIT-Lizenz). Dort sind die
Agenten fuer US-Aktien gebaut. Hier sind sie fuer Jarvis umgebaut:
Krypto, 24/7, Jarvis' 10 Coins, Jarvis' eigene Kursquelle (Binance, sonst
Coinbase) und Jarvis' Spielgeld-Trades.

Sechs Agenten schauen auf ALLE offenen Spielgeld-Trades (Haupt-Spur,
Kauf-Spur und Lern-Spuren):

  1. Chart-Screener   Trend, Ausbruch, RSI fuer jeden Coin (1h und 4h)
  2. News-Agent       neue Schlagzeilen pro Coin (Yahoo Finance RSS)
  3. Time Machine     10.000 Wiederholungen pro offenem Trade aus den
                      eigenen Kerzen des Coins: Ziel zuerst? Stop zuerst?
  4. Risiko-Manager   prueft jeden Trade gegen feste Regeln (OK / WARNUNG)
  5. Budget-Manager   rechnet Positionsgroesse und Einsatz aus
  6. Alarme           meldet, wenn ein Trade kurz vor Stop oder Ziel steht

Die Agenten HANDELN NICHT. Sie aendern keinen Trade und bewegen kein Geld.
Sie schreiben nur paper/agenten.json und paper/agenten.txt und schicken
Alarme und einen Tagesbericht per Telegram.

Lokal testen (ohne Telegram):  python jarvis_agenten.py --ohne-telegram
Schneller testen:              python jarvis_agenten.py --ohne-telegram --wiederholungen 2000
"""

import argparse
import json
import os
import random
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from jarvis_daten import COINS, DAUER_MS, ema, kerzen_laden

ORDNER = os.path.dirname(os.path.abspath(__file__))
PAPER = os.path.join(ORDNER, "paper")
AUSGABE_JSON = os.path.join(PAPER, "agenten.json")
AUSGABE_TXT = os.path.join(PAPER, "agenten.txt")

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

GEBUEHR = 0.001            # 0,1 % pro Seite, wie in jarvis_paper.py
WIEDERHOLUNGEN = 10000     # Time Machine
SEED = 19                  # gleiche Zahl = gleiches Ergebnis, wie im Original
POOL_TAGE = 60             # Kerzen-Pool: die letzten 60 Tage des Coins
HORIZONT = {"1h": 72, "4h": 30, "15m": 96}   # wie weit jede Wiederholung schaut (3 bzw. 5 Tage)
ALARM_R = 0.25             # Alarm, wenn der Preis naeher als 0,25 R an Stop oder Ziel ist
BERICHT_STUNDE_UTC = 7     # Tagesbericht um 8 Uhr deutscher Winterzeit

# Regeln fuer den Risiko-Manager (aus deinem Projektbuch und jarvis_paper.py)
REGELN = {
    "max_risiko_prozent": 1.5,     # Jarvis riskiert 1 % pro Trade, ab 1,5 % Warnung
    "min_chance_risiko": 1.5,      # Ziel mindestens 1,5 R
    "max_offen_pro_spur": 6,
    "max_gesamtrisiko_prozent": 6.0,
}


# ---------------------------------------------------------------- Helfer

def lesen(pfad, standard):
    if os.path.exists(pfad):
        with open(pfad, encoding="utf-8") as f:
            return json.load(f)
    return standard


def schreiben(pfad, daten):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad, "w", encoding="utf-8") as f:
        json.dump(daten, f, indent=1, ensure_ascii=False)


def kurz(coin):
    return coin.replace("USDT", "")


def preis(p):
    return f"{p:,.4f}" if p < 10 else f"{p:,.2f}" if p < 1000 else f"{p:,.0f}"


def telegram(text, an=True):
    print(text)
    if not (an and TELEGRAM_TOKEN and TELEGRAM_CHAT_ID):
        return
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
        daten = urllib.parse.urlencode({"chat_id": TELEGRAM_CHAT_ID, "text": text[:4000]}).encode()
        urllib.request.urlopen(url, daten, timeout=20).read()
    except Exception as fehler:
        print(f"Telegram-Fehler: {fehler}")


def rsi(werte, n=14):
    if len(werte) <= n:
        return None
    gew = verl = 0.0
    for i in range(1, n + 1):
        d = werte[i] - werte[i - 1]
        gew, verl = gew + max(d, 0), verl + max(-d, 0)
    gew, verl = gew / n, verl / n
    for i in range(n + 1, len(werte)):
        d = werte[i] - werte[i - 1]
        gew = (gew * (n - 1) + max(d, 0)) / n
        verl = (verl * (n - 1) + max(-d, 0)) / n
    return 100.0 if verl == 0 else 100 - 100 / (1 + gew / verl)


# ---------------------------------------------------------------- Trades einsammeln

def offene_trades():
    """Alle offenen Spielgeld-Trades aus allen Spuren, mit Konto der Spur."""
    trades, konten = [], {}
    quellen = [("Haupt-Spur", lesen(os.path.join(PAPER, "stand.json"), {})),
               ("Kauf-Spur", lesen(os.path.join(PAPER, "stand_kauf.json"), {}))]
    for name, stand in (lesen(os.path.join(PAPER, "lernspuren_stand.json"), {}).get("spuren") or {}).items():
        # voller Name: zwei Spuren koennen mit demselben Wort anfangen (z. B. zweimal "Keltner")
        quellen.append(("Lern-Spur " + name, stand))
    for spur, stand in quellen:
        if not stand:
            continue
        konten[spur] = stand.get("konto", 1000.0)
        for t in stand.get("offen", []):
            trades.append(dict(t, spur=spur))
    return trades, konten


# ---------------------------------------------------------------- 1. Chart-Screener

def screener(cache):
    out = []
    for coin in COINS:
        for iv in ("1h", "4h"):
            kerzen = cache.get((coin, iv)) or []
            if len(kerzen) < 210:
                continue
            closes = [k["close"] for k in kerzen]
            e200, e50 = ema(closes, 200)[-1], ema(closes, 50)[-1]
            c = closes[-1]
            hoch20 = max(k["high"] for k in kerzen[-21:-1])
            tief20 = min(k["low"] for k in kerzen[-21:-1])
            r = rsi(closes[-120:])
            signale = []
            if c > hoch20:
                signale.append("Ausbruch über 20-Kerzen-Hoch")
            if c < tief20:
                signale.append("Bruch unter 20-Kerzen-Tief")
            if r is not None and r < 30:
                signale.append("überverkauft (RSI < 30)")
            if r is not None and r > 70:
                signale.append("überkauft (RSI > 70)")
            if (closes[-2] < e50) != (c < e50):
                signale.append("kreuzt EMA50")
            out.append({"coin": kurz(coin), "intervall": iv, "preis": c,
                        "trend": "aufwärts" if c > e200 else "abwärts",
                        "abstand_ema200_prozent": round((c / e200 - 1) * 100, 2),
                        "rsi": round(r, 1) if r is not None else None, "signale": signale})
    return out


# ---------------------------------------------------------------- 2. News-Agent

def news(gesehen):
    neu, fehler = [], 0
    for coin in COINS:
        sym = kurz(coin) + "-USD"
        url = ("https://feeds.finance.yahoo.com/rss/2.0/headline?"
               + urllib.parse.urlencode({"s": sym, "region": "US", "lang": "en-US"}))
        try:
            anfrage = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 jarvis-bot"})
            with urllib.request.urlopen(anfrage, timeout=20) as a:
                xml = a.read().decode("utf-8", "replace")
        except Exception:
            fehler += 1
            continue
        for item in re.findall(r"<item>(.*?)</item>", xml, re.S)[:8]:
            titel = re.search(r"<title>(.*?)</title>", item, re.S)
            link = re.search(r"<link>(.*?)</link>", item, re.S)
            datum = re.search(r"<pubDate>(.*?)</pubDate>", item, re.S)
            if not titel:
                continue
            t = re.sub(r"<!\[CDATA\[|\]\]>", "", titel.group(1)).strip()
            schluessel = t.lower()[:120]
            if schluessel in gesehen:
                continue
            gesehen.append(schluessel)
            neu.append({"coin": kurz(coin), "titel": t,
                        "link": link.group(1).strip() if link else "",
                        "datum": datum.group(1).strip() if datum else ""})
        time.sleep(0.3)
    del gesehen[:-600]
    return neu, fehler


# ---------------------------------------------------------------- 3. Time Machine

def pool_bauen(kerzen):
    """Jede Kerze als vier Verhaeltnisse zum vorherigen Schlusskurs."""
    pool = []
    for a, b in zip(kerzen, kerzen[1:]):
        pc = a["close"]
        if pc > 0:
            pool.append((b["open"] / pc, b["high"] / pc, b["low"] / pc, b["close"] / pc))
    return pool


def time_machine(trade, start_preis, pool, schritte, n, seed):
    kauf = trade["richtung"] == "KAUF"
    stop, ziel = trade["stop"], trade["ziel"]
    risiko = abs(trade["einstieg"] - stop)
    if not pool or risiko <= 0:
        return None
    rng = random.Random(seed)
    ziel_zuerst = stop_zuerst = 0
    end_r = []
    k = len(pool)
    for _ in range(n):
        p = start_preis
        treffer = None
        for _ in range(schritte):
            o, h, l, c = pool[int(rng.random() * k)]
            hoch, tief = p * h, p * l
            if kauf:
                s, z = tief <= stop, hoch >= ziel
            else:
                s, z = hoch >= stop, tief <= ziel
            if s:                       # beide in einer Kerze: Stop zaehlt (vorsichtig)
                treffer = "stop"
                break
            if z:
                treffer = "ziel"
                break
            p *= c
        if treffer == "ziel":
            ziel_zuerst += 1
            end_r.append(abs(ziel - trade["einstieg"]) / risiko)
        elif treffer == "stop":
            stop_zuerst += 1
            end_r.append(-1.0)
        else:
            end_r.append((p - trade["einstieg"]) / risiko * (1 if kauf else -1))
    gebuehr_r = 2 * GEBUEHR * trade["einstieg"] / risiko
    mittel_r = sum(end_r) / n - gebuehr_r
    z, s = ziel_zuerst / n * 100, stop_zuerst / n * 100
    if mittel_r > 0.25:
        urteil = "Vorteil auf der Seite des Trades"
    elif mittel_r < -0.25:
        urteil = "eher gegen den Trade"
    else:
        urteil = "nahe am Münzwurf"
    return {"ziel_zuerst_prozent": round(z, 1), "stop_zuerst_prozent": round(s, 1),
            "offen_prozent": round(100 - z - s, 1), "mittel_r": round(mittel_r, 2),
            "wiederholungen": n, "kerzen_voraus": schritte, "seed": seed, "urteil": urteil}


# ---------------------------------------------------------------- 4. Risiko + 5. Budget

def risiko_check(trade, konto, offen_spur, risiko_spur_gesamt):
    gruende, status = [], "OK"
    risiko = abs(trade["einstieg"] - trade["stop"])
    kauf = trade["richtung"] == "KAUF"
    if not trade.get("stop") or risiko <= 0:
        return "BLOCK", ["kein gültiger Stop"]
    if (kauf and trade["stop"] >= trade["einstieg"]) or (not kauf and trade["stop"] <= trade["einstieg"]):
        return "BLOCK", ["Stop liegt auf der falschen Seite"]
    rr = round(abs(trade["ziel"] - trade["einstieg"]) / risiko, 2)
    if rr < REGELN["min_chance_risiko"]:
        status, gruende = "WARNUNG", gruende + [f"Ziel nur {rr:.1f} R (Regel: mind. {REGELN['min_chance_risiko']} R)"]
    rp = trade.get("risiko_usd", 0) / konto * 100 if konto else 0
    if rp > REGELN["max_risiko_prozent"]:
        status, gruende = "WARNUNG", gruende + [f"Risiko {rp:.1f} % des Kontos (Regel: max. {REGELN['max_risiko_prozent']} %)"]
    if offen_spur > REGELN["max_offen_pro_spur"]:
        status, gruende = "WARNUNG", gruende + [f"{offen_spur} offene Trades in der Spur (Regel: max. {REGELN['max_offen_pro_spur']})"]
    if konto and risiko_spur_gesamt / konto * 100 > REGELN["max_gesamtrisiko_prozent"]:
        status, gruende = "WARNUNG", gruende + [f"Gesamtrisiko der Spur {risiko_spur_gesamt / konto * 100:.1f} % (Regel: max. {REGELN['max_gesamtrisiko_prozent']} %)"]
    if not kauf:
        gruende.append("Verkauf (Short): mit echtem Geld nur über Futures und nur Hebel 1x")
    return status, gruende or ["alle Regeln eingehalten"]


def budget(trade):
    risiko = abs(trade["einstieg"] - trade["stop"])
    menge = trade.get("risiko_usd", 0) / risiko if risiko else 0
    einsatz = menge * trade["einstieg"]
    gebuehren = 2 * GEBUEHR * einsatz
    # zum Vergleich: dein geplanter Start mit echtem Geld (100 EUR Konto, 1 % Risiko)
    echt_menge = 1.0 / risiko if risiko else 0
    return {"menge": round(menge, 6), "einsatz_usd": round(einsatz, 2), "gebuehren_usd": round(gebuehren, 2),
            "beispiel_100_konto": {"risiko": 1.0, "menge": round(echt_menge, 6),
                                   "einsatz": round(echt_menge * trade["einstieg"], 2)}}


# ---------------------------------------------------------------- Hauptablauf

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ohne-telegram", action="store_true")
    ap.add_argument("--ohne-news", action="store_true")
    ap.add_argument("--wiederholungen", type=int, default=WIEDERHOLUNGEN)
    ap.add_argument("--bericht", action="store_true", help="Tagesbericht jetzt schicken")
    args = ap.parse_args()
    tg = not args.ohne_telegram
    jetzt = int(time.time() * 1000)
    alt = lesen(AUSGABE_JSON, {})
    gemeldet = alt.get("alarme_gemeldet", [])
    gesehen = alt.get("news_gesehen", [])

    trades, konten = offene_trades()
    cache, quellen = {}, {}
    brauch = {(c, iv) for c in COINS for iv in ("1h", "4h")} | {(t["coin"], t["intervall"]) for t in trades}
    for coin, iv in sorted(brauch):
        if iv not in DAUER_MS:
            continue
        try:
            tage = max(POOL_TAGE, 230 * DAUER_MS[iv] / 86400000)
            cache[(coin, iv)], quellen[(coin, iv)] = kerzen_laden(coin, iv, tage)
        except Exception as fehler:
            print(f"{coin} {iv}: keine Daten ({fehler})")

    # 1 Screener
    scan = screener(cache)

    # 2 News
    neue_news, news_fehler = ([], 0) if args.ohne_news else news(gesehen)

    # 3-6 pro offenem Trade
    pro_spur = {}
    for t in trades:
        pro_spur.setdefault(t["spur"], []).append(t)
    ergebnisse, alarme = [], []
    for i, t in enumerate(trades):
        kerzen = cache.get((t["coin"], t["intervall"])) or []
        if not kerzen:
            continue
        aktuell = kerzen[-1]["close"]
        pool_kerzen = [k for k in kerzen if k["zeit"] >= jetzt - POOL_TAGE * 86400000]
        tm = time_machine(t, aktuell, pool_bauen(pool_kerzen), HORIZONT.get(t["intervall"], 72),
                          args.wiederholungen, SEED + i)
        spur_trades = pro_spur[t["spur"]]
        status, gruende = risiko_check(t, konten.get(t["spur"], 1000.0), len(spur_trades),
                                       sum(x.get("risiko_usd", 0) for x in spur_trades))
        risiko = abs(t["einstieg"] - t["stop"])
        kauf = t["richtung"] == "KAUF"
        r_jetzt = (aktuell - t["einstieg"]) / risiko * (1 if kauf else -1) if risiko else 0
        ziel_r = abs(t["ziel"] - t["einstieg"]) / risiko if risiko else 0
        e = {"spur": t["spur"], "coin": kurz(t["coin"]), "intervall": t["intervall"], "richtung": t["richtung"],
             "einstieg": t["einstieg"], "stop": t["stop"], "ziel": t["ziel"], "preis_jetzt": aktuell,
             "r_jetzt": round(r_jetzt, 2), "ziel_r": round(ziel_r, 2), "time_machine": tm,
             "risiko": {"status": status, "gruende": gruende}, "budget": budget(t)}
        ergebnisse.append(e)
        # 6 Alarme (jeder nur einmal pro Trade und Seite)
        tid = f"{t['spur']}|{t['coin']}|{t['intervall']}|{t['eroeffnet']}"
        for seite, abstand in (("Stop", r_jetzt + 1), ("Ziel", ziel_r - r_jetzt)):
            if 0 <= abstand <= ALARM_R and f"{tid}|{seite}" not in gemeldet:
                gemeldet.append(f"{tid}|{seite}")
                alarme.append(f"⚠️ {kurz(t['coin'])} {t['richtung']} ({t['spur']}) ist kurz vor dem {seite}: "
                              f"jetzt {preis(aktuell)} $, {seite} {preis(t['stop'] if seite == 'Stop' else t['ziel'])} $")
    gemeldet = gemeldet[-800:]

    bericht = bericht_text(ergebnisse, scan, neue_news, konten, news_fehler)
    schreiben(AUSGABE_JSON, {
        "erstellt": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "hinweis": "Nur Spielgeld. Die Agenten handeln nicht. Simulation, keine Vorhersage, keine Anlageberatung.",
        "konten": konten, "trades": ergebnisse, "screener": scan, "news": neue_news[:40],
        "alarme": alarme, "alarme_gemeldet": gemeldet, "news_gesehen": gesehen,
        "quellen": sorted({q for q in quellen.values()})})
    os.makedirs(PAPER, exist_ok=True)
    with open(AUSGABE_TXT, "w", encoding="utf-8") as f:
        f.write(bericht)

    for a in alarme:
        telegram(a, tg)
    stunde = datetime.now(timezone.utc).hour
    heute = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    von_hand = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and os.environ.get("VOM_WECKER") != "true"
    if args.bericht or von_hand or \
            (stunde == BERICHT_STUNDE_UTC and alt.get("bericht_tag") != heute):
        telegram(kurzbericht(ergebnisse, scan, neue_news), tg)
        daten = lesen(AUSGABE_JSON, {})
        daten["bericht_tag"] = heute
        schreiben(AUSGABE_JSON, daten)
    else:
        daten = lesen(AUSGABE_JSON, {})
        daten["bericht_tag"] = alt.get("bericht_tag")
        schreiben(AUSGABE_JSON, daten)


def kurzbericht(ergebnisse, scan, neue_news):
    zeilen = ["🦀 Jarvis-Agenten: Tagesbericht (Spielgeld)"]
    if not ergebnisse:
        zeilen.append("Keine offenen Trades.")
    for e in ergebnisse[:12]:
        tm = e["time_machine"] or {}
        zeilen.append(f"{'🟢' if e['richtung'] == 'KAUF' else '🔴'} {e['coin']} {e['intervall']} ({e['spur']}): "
                      f"{e['r_jetzt']:+.2f} R · Ziel zuerst {tm.get('ziel_zuerst_prozent', '-')} % · "
                      f"Stop zuerst {tm.get('stop_zuerst_prozent', '-')} % · {e['risiko']['status']}")
    aus = [s for s in scan if s["signale"]]
    if aus:
        zeilen.append("📈 Screener: " + "; ".join(f"{s['coin']} {s['intervall']}: {', '.join(s['signale'])}" for s in aus[:6]))
    if neue_news:
        zeilen.append(f"📰 {len(neue_news)} neue Schlagzeilen, z. B.: " + " | ".join(f"{n['coin']}: {n['titel'][:80]}" for n in neue_news[:3]))
    zeilen.append("Simulation aus den letzten 60 Tagen, keine Vorhersage.")
    return "\n".join(zeilen)


def bericht_text(ergebnisse, scan, neue_news, konten, news_fehler):
    z = [f"JARVIS-AGENTEN · {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
         "Nur Spielgeld. Die Agenten handeln nicht. Simulation, keine Vorhersage.", ""]
    z.append("KONTEN")
    for spur, k in konten.items():
        z.append(f"  {spur:<28} {k:>10,.2f} $")
    z += ["", f"OFFENE TRADES ({len(ergebnisse)})"]
    for e in ergebnisse:
        tm = e["time_machine"] or {}
        b = e["budget"]
        z.append(f"  {e['coin']} {e['intervall']} {e['richtung']} · {e['spur']}")
        z.append(f"    Einstieg {preis(e['einstieg'])} · Stop {preis(e['stop'])} · Ziel {preis(e['ziel'])} · jetzt {preis(e['preis_jetzt'])} ({e['r_jetzt']:+.2f} R)")
        if tm:
            z.append(f"    Time Machine ({tm['wiederholungen']:,}x, {tm['kerzen_voraus']} Kerzen): Ziel zuerst {tm['ziel_zuerst_prozent']} % · "
                     f"Stop zuerst {tm['stop_zuerst_prozent']} % · offen {tm['offen_prozent']} % · Ø {tm['mittel_r']:+.2f} R → {tm['urteil']}")
        z.append(f"    Risiko: {e['risiko']['status']} – {'; '.join(e['risiko']['gruende'])}")
        z.append(f"    Budget: {b['menge']} Stück, Einsatz {b['einsatz_usd']:,.2f} $, Gebühren ca. {b['gebuehren_usd']:.2f} $")
    z += ["", "SCREENER"]
    for s in scan:
        z.append(f"  {s['coin']:<5} {s['intervall']}  {preis(s['preis']):>12}  Trend {s['trend']:<8} EMA200 {s['abstand_ema200_prozent']:+6.2f} %  RSI {s['rsi']}  {', '.join(s['signale'])}")
    z += ["", f"NEWS ({len(neue_news)} neu{', ' + str(news_fehler) + ' Quellen nicht erreichbar' if news_fehler else ''})"]
    for n in neue_news[:30]:
        z.append(f"  {n['coin']}: {n['titel']}")
    return "\n".join(z) + "\n"


if __name__ == "__main__":
    main()
