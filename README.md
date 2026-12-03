# NORSOK – Kraken • Binance • Trading 212

Program do handlu (Trading 212, Kraken, Binance) z kategoriami CRYPTO / ETF / CFD i powiadomieniami WhatsApp / SMS.

## Pobierz i zainstaluj
1. Wejdź w **Releases** (po prawej stronie repozytorium).
2. Pobierz plik `NORSOK_Setup_X.Y.Z.exe`.
3. Uruchom go i przejdź przez kreator. Program pojawi się w menu Start (i na pulpicie, jeśli zaznaczysz).

Odinstalowanie: *Ustawienia → Aplikacje → NORSOK → Odinstaluj*.

> Windows może pokazać ostrzeżenie SmartScreen („Nieznany wydawca”), bo instalator nie ma płatnego podpisu cyfrowego.
> Kliknij **Więcej informacji → Uruchom mimo to**.

## Jak zbudować instalator na GitHubie
Instalator buduje się automatycznie (GitHub Actions, Windows):
- **Nowe wydanie:** *Releases → Draft a new release* → wpisz tag np. `v1.0.0` → *Publish release*.
  Po kilku minutach plik `NORSOK_Setup_1.0.0.exe` sam pojawi się w tym wydaniu.
- **Bez wydania:** zakładka *Actions → Buduj instalator NORSOK → Run workflow*.
  Gotowy plik jest na dole strony przebiegu w sekcji *Artifacts* (`NORSOK_Setup`).

## Budowanie na własnym komputerze
Uruchom `zbuduj_instalator.bat` (potrzebny Python 3.10+ i – do instalatora – Inno Setup 6).

## Uruchomienie bez instalacji
`install_windows.bat`, potem `start.bat`.

Ustawienia programu są zapisywane w `%APPDATA%\Trading212AutoBot` i zostają po aktualizacji.
Handel wiąże się z ryzykiem utraty kapitału – zaczynaj od trybu DEMO.
