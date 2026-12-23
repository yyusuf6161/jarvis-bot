"""
Jarvis Lern-Spuren (laeuft jede Stunde auf GitHub, nach jarvis_paper.py)
========================================================================
Handelt die Strategien aus lernspuren.json (vom grossen Labor ausgesucht)
mit SPIELGELD. Jede Spur hat ihr eigenes Konto (1.000 $, 1 % Risiko pro
Trade). Strategien, die das Labor rauswirft, machen keine neuen Trades
mehr, ihre offenen Trades laufen aber zu Ende.

Startet GitHub den Bot zu spaet, werden verpasste Kerzen nachgeholt.

Es wird KEIN echtes Geld bewegt.
"""

import json
import os
import time

import jarvis_strategien as st
from jarvis_daten import (COINS, DAUER_MS, ema, kerzen_laden, nachgeholt_stunden,
                          verpasste_zeiten)

ORDNER = os.path.dirname(os.path.abspath(__file__))
SPUREN_DATEI = os.path.join(ORDNER, "lernspuren.json")
STAND_DATEI = os.path.join(ORDNER, "paper", "lernspuren_stand.json")
STARTKONTO = 1000.0
RISIKO_PROZENT = 1.0
# Gleiche Grenzen wie der Risiko-Manager in jarvis_agenten.py (REGELN):
MAX_OFFEN = 6                 # hoechstens so viele offene Trades pro Spur
MAX_GESAMTRISIKO_PROZENT = 6.0  # alle offenen Trades zusammen hoechstens so viel % vom Konto


def platz_fuer_neuen_trade(konto):
    """True, wenn ein weiterer Trade die Grenzen der Spur nicht ueberschreitet."""
    if len(konto["offen"]) >= MAX_OFFEN:
        return False
    neu = konto["konto"] * RISIKO_PROZENT / 100
    schon = sum(t["risiko_usd"] for t in konto["offen"])
    return (schon + neu) / konto["konto"] * 100 <= MAX_GESAMTRISIKO_PROZENT + 0.01


def lesen(pfad, standard):
    if os.path.exists(pfad):
        with open(pfad, encoding="utf-8") as f:
            return json.load(f)
    return standard


def schreiben(pfad, daten):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad, "w", encoding="utf-8") as f:
        json.dump(daten, f, indent=1, ensure_ascii=False)


def senden(text):
    try:
        from jarvis_paper import senden as paper_senden
        paper_senden(text)
    except Exception as fehler:
        print(text, f"(Telegram-Fehler: {fehler})")


def kurz(coin):
    return coin.replace("USDT", "")


def preis(p):
    return f"{p:,.4f}" if p < 10 else f"{p:,.2f}" if p < 1000 else f"{p:,.0f}"


def offene_pruefen(konto, kerzen_von, label, bis=None):
    """bis = nur Kerzen bis zu dieser Zeit anschauen (beim Nachholen)."""
    for t in list(konto["offen"]):
        kerzen = kerzen_von(t["coin"], t["intervall"])
        if bis is not None:
            kerzen = [x for x in kerzen if x["zeit"] <= bis]
        kauf = t["richtung"] == "KAUF"
        ergebnis = None
        for x in kerzen:
            if x["zeit"] <= t["geprueft_bis"]:
                continue
            t["geprueft_bis"] = x["zeit"]
            t["kerzen"] += 1
            if (kauf and x["low"] <= t["stop"]) or (not kauf and x["high"] >= t["stop"]):
                ergebnis, ausstieg = "STOP", t["stop"]
            elif (kauf and x["high"] >= t["ziel"]) or (not kauf and x["low"] <= t["ziel"]):
                ergebnis, ausstieg = "ZIEL", t["ziel"]
            elif t["kerzen"] >= st.MAX_WARTEN:
                ergebnis, ausstieg = "ZEIT", x["close"]
            if ergebnis:
                break
        if not ergebnis:
            continue
        risiko = abs(t["einstieg"] - t["stop"])
        r = (ausstieg - t["einstieg"]) / risiko * (1 if kauf else -1) - 2 * st.GEBUEHR * t["einstieg"] / risiko
        gewinn = r * t["risiko_usd"]
        konto["konto"] = round(konto["konto"] + gewinn, 2)
        t.update({"ergebnis": ergebnis, "ausstieg": ausstieg, "r": round(r, 3), "gewinn_usd": round(gewinn, 2)})
        konto["offen"].remove(t)
        konto["geschlossen"].append(t)
        zeichen = {"ZIEL": "✅ Ziel erreicht", "STOP": "❌ Stop-Loss", "ZEIT": "⏱️ Zeit abgelaufen"}[ergebnis]
        senden(f"🧪 {label}\n{zeichen}: {kurz(t['coin'])} {t['richtung']} {r:+.2f} R ({gewinn:+.2f} $)\n"
               f"Spielgeld-Konto dieser Spur: {konto['konto']:,.2f} $")


def neue_signale(konto, spur, coin, k, stand):
    v = spur["variante"]
    if len(k) < 260 or any(t["coin"] == coin for t in konto["offen"]):
        return
    if not platz_fuer_neuen_trade(konto):
        return  # Spur ist voll: erst wenn ein Trade zu ist, kommt ein neuer dazu
    s, tjr_stops = st.roh_signale(k, v["familie"], v["p"])
    i = len(k) - 1
    sig_id = f"{spur['id']}|{coin}|{k[i]['zeit']}"
    if sig_id in stand["gemeldet"]:
        return
    t = st.einstieg_bei(k, i, s, v, st.atr(k), ema([x["close"] for x in k], v["trend_ema"] or 200), tjr_stops)
    if not t:
        return
    stand["gemeldet"] = (stand["gemeldet"] + [sig_id])[-3000:]
    kauf, einstieg, stop, ziel = t
    trade = {"coin": coin, "intervall": spur["intervall"], "richtung": "KAUF" if kauf else "VERKAUF",
             "einstieg": einstieg, "stop": stop, "ziel": ziel,
             "risiko_usd": round(konto["konto"] * RISIKO_PROZENT / 100, 2),
             "eroeffnet": k[i]["zeit"], "geprueft_bis": k[i]["zeit"], "kerzen": 0}
    spaet = nachgeholt_stunden(k[i]["zeit"], spur["intervall"])
    if spaet:
        trade["nachgeholt_std"] = spaet
    konto["offen"].append(trade)
    senden(f"🧪 {spur['id']}\n{'🟢' if kauf else '🔴'} Spielgeld-Trade: {trade['richtung']} {kurz(coin)}\n"
           f"Einstieg {preis(einstieg)} $ · Stop {preis(stop)} $ · Ziel {preis(ziel)} $\n"
           f"Risiko {trade['risiko_usd']:.0f} $ Spielgeld"
           + (f"\n⏪ Nachgeholt: Signal ist {spaet:g} Std. alt" if spaet else ""))


def main(laden=kerzen_laden):
    spuren = lesen(SPUREN_DATEI, {"spuren": []}).get("spuren", [])
    stand = lesen(STAND_DATEI, {"spuren": {}, "gemeldet": []})
    cache = {}

    def kerzen_von(coin, intervall):
        if (coin, intervall) not in cache:
            try:
                tage = 520 * DAUER_MS[intervall] / 86400000
                cache[(coin, intervall)] = laden(coin, intervall, tage)[0]
            except Exception as fehler:
                print(f"{coin} {intervall}: keine Daten ({fehler})")
                cache[(coin, intervall)] = []
        return cache[(coin, intervall)]

    aktive = {s["id"]: s for s in spuren}
    for sid, s in aktive.items():
        if sid not in stand["spuren"]:
            stand["spuren"][sid] = {"konto": STARTKONTO, "offen": [], "geschlossen": [],
                                    "start": int(time.time() * 1000)}
            senden(f"🧪 Neue Lern-Spur startet mit 1.000 $ Spielgeld:\n{sid}")
    for sid, konto in stand["spuren"].items():
        if sid not in aktive:
            konto.pop("geprueft_kerze", None)   # kommt sie wieder, startet sie bei der neuesten Kerze
            offene_pruefen(konto, kerzen_von, sid)
            continue
        intervall = aktive[sid]["intervall"]
        geprueft = konto.setdefault("geprueft_kerze", {})
        dran = {}   # kerzenzeit -> Coins, bei denen diese Kerze noch nicht geprueft ist
        for coin in COINS:
            kerzen = kerzen_von(coin, intervall)
            for zeit in verpasste_zeiten(kerzen, geprueft.get(coin)):
                dran.setdefault(zeit, []).append(coin)
            if kerzen:
                geprueft[coin] = kerzen[-1]["zeit"]
        for zeit in sorted(dran):
            offene_pruefen(konto, kerzen_von, sid, zeit)
            for coin in dran[zeit]:
                neue_signale(konto, aktive[sid], coin,
                             [x for x in kerzen_von(coin, intervall) if x["zeit"] <= zeit], stand)
        offene_pruefen(konto, kerzen_von, sid)
    schreiben(STAND_DATEI, stand)
    print(zusammenfassung(stand, aktive))


def zusammenfassung(stand=None, aktive=None):
    stand = stand or lesen(STAND_DATEI, {"spuren": {}})
    if aktive is None:
        aktive = {s["id"] for s in lesen(SPUREN_DATEI, {"spuren": []}).get("spuren", [])}
    if not stand["spuren"]:
        return "🧪 Lern-Spuren: noch keine."
    z = ["🧪 Lern-Spuren (Spielgeld, je 1.000 $ Start):"]
    for sid, k in stand["spuren"].items():
        g = k["geschlossen"]
        treffer = sum(1 for t in g if t["r"] > 0)
        status = "aktiv" if sid in aktive else "raus (nur noch offene Trades)"
        z.append(f"• {sid} [{status}]\n  {len(g)} Trades, {treffer} Treffer, "
                 f"{sum(t['r'] for t in g):+.1f} R, Konto {k['konto']:,.2f} $, offen {len(k['offen'])}")
    return "\n".join(z)


if __name__ == "__main__":
    main()
