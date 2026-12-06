# Memecoin-Daten (Branch meme-daten)

Hier sammelt der Memecoin-Bot in der Cloud seine Daten. Nur Daten, nichts wird gekauft.

- `daten/snap_*.csv` – jede Minute alle beobachteten Solana-Memecoins (DexScreener + RugCheck). Dateien aelter als 14 Tage werden geloescht.
- `lern_bericht.txt` / `lern_regeln.json` – Ergebnis vom naechtlichen Lernen (memecoin/meme_lernen.py im Branch main).
- `status.json` – kurzer Stand fuer das Cockpit im Second Brain.

Der Code liegt im Branch `main` im Ordner `memecoin/`, die Workflows in `.github/workflows/meme_*.yml`.
