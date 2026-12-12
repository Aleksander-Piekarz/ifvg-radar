# IFVG Radar

Detektor setupu **FVG → IFVG (inwersja) → retest** z potwierdzeniem **order flow** (delta, dywergencja CVD,
absorpcja) na danych tickowych z Binance, z wykresem na żywo w przeglądarce i alertami na Telegram.

Wszystko liczy się na **zamknięciu świecy**. Sygnał pojawia się, gdy zamyka się świeca retestu, nie w jej trakcie.

## Jak to działa

### Scalping złota i nauka

Strona `/` pobiera historię XAUUSDT futures z Binance i buduje świece M1 z bieżących transakcji. Dla tej konfiguracji filtr ocenia setupy IFVG i CISD po zamknięciu minuty. Sprawdza kierunek ukończonej świecy M5 względem EMA 20, nachylenie tej średniej, ATR 14 na M1 względem kosztu oraz średni wynik ostatnich rozliczonych okazji w danym kierunku. W panelu można porównać liczbę, trafność i średni wynik symulowanych wejść przed i po filtracji.

Symulacja zakłada otwarcie na początku kolejnej minuty i wyjście na SL, TP lub po `SCALP_HOLD` świecach. Każdy setup jest oceniany osobno. `SCALP_COST` określa łączny szacowany koszt w USDT na jednostkę. Wartość 0,30 jest przykładowa. Pamięć kierunku obejmuje do 50 wyników i odbudowuje się po restarcie z pobranej historii. Po rozgrzewce filtr może nadal nie wysyłać alertów. Ceny z Binance mogą różnić się od kwotowań GOLD w XTB.

Strona `/learn` odtwarza dane historyczne. Tryb **Sygnały radaru** stosuje ten sam detektor i filtr co na żywo. Wyniki mogą się różnić przy innej historii rozgrzewki lub konfiguracji. Tryb **Wszystkie setupy** pozwala przejrzeć również kandydatów badawczych. Quiz pozwala ocenić sytuację przed odsłonięciem kolejnych świec.

W istniejącej instancji Arcane ustaw `SYMBOL=XAUUSDT`, `MARKET=futures`, `TIMEFRAME=1m` i `FEED=binance`. Zmienne z Compose mają pierwszeństwo przed domyślną konfiguracją aplikacji. Po przebudowie obrazu sprawdź symbol i interwał w nagłówku radaru. Inne konfiguracje rynku i interwału korzystają z wcześniejszego detektora.

1. Strumień `aggTrade` (z flagą agresora) buduje świece z **deltą** i **CVD**. Historia startowa to klines
   z Binance, które zawierają `takerBuyBase`, więc delta historyczna jest dokładna.
2. **FVG**: luka trzech świec (`low[3] > high[1]` bycza, `high[3] < low[1]` niedźwiedzia), min. wysokość = `MIN_FVG_ATR`·ATR.
3. **IFVG**: świeca **zamyka się** za przeciwną krawędzią strefy. Strefa zmienia polaryzację (przebita bearish FVG = wsparcie).
4. **Sweep** (opcjonalny): przed inwersją zebrano płynność, czyli swing low (long) / swing high (short) został
   przebity knotem i odzyskany zamknięciem. To jest "SSL" z Twojego obrazka.
5. **Retest**: cena wraca do IFVG, dotyka strefy i zamyka się w kierunku setupu powyżej/poniżej środka strefy.
6. **Order flow** na świecy retestu, wymagane `OF_MIN` z 3: delta (|delta|/vol ≥ `DELTA_MIN`), dywergencja CVD
   względem ostatnich 10 świec, absorpcja (wolumen ≥ `ABS_VOL_MULT`·średnia przy małym zasięgu).
7. **Plan**: SL za punktem unieważnienia (dolna/górna krawędź strefy lub knot retestu + bufor ATR), TP na najbliższej
   niezebranej płynności (swing pivot lub PDH/PDL), filtr `MIN_RR`.

Na wykresie: świece, VWAP dzienny (UTC), PDH/PDL, strefy FVG (przerywane) i IFVG (żółte), strzałki sygnałów,
boxy SL/TP z RR oraz panel delta + CVD. Klik w sygnał w panelu przewija wykres do niego.

## Uruchomienie na Proxmoxie

Najprościej: **LXC Debian 12** (unprivileged, w opcjach kontenera włącz `nesting=1` i `keyctl=1` dla Dockera),
1 vCPU i 512 MB RAM w zupełności wystarczą.

```bash
apt update && apt install -y docker.io docker-compose-plugin git unzip
unzip ifvg-radar.zip && cd ifvg-radar
cp .env.example .env        # ustaw SYMBOL/TIMEFRAME, opcjonalnie Telegram
docker compose up -d --build
```

Wykres: `http://<ip-lxc>:8000`. Logi: `docker compose logs -f`. Sygnały są dopisywane do `signals.jsonl` w wolumenie `ifvg_data` (w kontenerze `/data`).

**Bez Dockera** (LXC/VM):

```bash
apt install -y python3-venv && python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Do systemd wystarczy unit z `ExecStart=/opt/ifvg-radar/.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000`
i `EnvironmentFile=/opt/ifvg-radar/.env`.

Serwer musi mieć wyjście na `fapi.binance.com`, `fstream.binance.com` (futures) lub `api.binance.com`,
`stream.binance.com` (spot). Binance blokuje część regionów (np. USA, HTTP 451). Wystawianie na świat tylko
przez reverse proxy z autoryzacją/VPN. Aplikacja sama nie ma logowania.

## Wdrożenie przez Arcane (Projects -> From Git Repo)

Kreator zwykłego projektu w Arcane ma tylko edytor `docker-compose.yml` i `.env` (bez wgrywania plików), a ten
compose używa `build: .`, więc kod musi przyjść z repozytorium Git.

1. Wrzuć zawartość tego katalogu do repozytorium Git (`.gitignore` pilnuje, żeby `.env` nie trafił do repo).
   Prywatne repo wymaga w Arcane danych dostępowych (token) do repozytorium.
2. Arcane -> **Projekty -> Utwórz Projekt (strzałka obok) -> From Git Repo**: podaj adres repo, gałąź `main`
   i plik compose `docker-compose.yml`, nazwa projektu np. `ifvg-radar`.
3. W edytorze `.env` projektu ustaw to, co chcesz zmienić (`SYMBOL`, `TIMEFRAME`, `HOST_PORT`, opcjonalnie
   `TELEGRAM_TOKEN`/`TELEGRAM_CHAT_ID`); wzór w `.env.example`. Bez `.env` ruszą wartości domyślne.
4. **Uruchom / Deploy** z budowaniem obrazu. Po zmianach w repo: synchronizacja Git, potem ponowny build.
5. Nginx Proxy Manager: nowy **Proxy Host** (np. `radar.twojadomena`) -> Forward `http://<IP-hosta-docker>:<HOST_PORT>`,
   zaznacz **Websockets Support** (wykres używa `/ws`), SSL z Let's Encrypt, a dostęp ogranicz **Access List** (aplikacja
   nie ma własnego logowania).

## Tryb testowy

`FEED=mock` uruchamia syntetyczny rynek (czas przyspieszony 60×, świeca 5m zamyka się co ~5 s), więc możesz
oglądać UI i detektor bez giełdy: `FEED=mock uvicorn app.main:app --port 8000`.

## Backtest

Ten sam silnik co na żywo, na historii z `data.binance.vision` (1m klines z `takerBuy`, więc delta jest dokładna,
przeliczone na Twój TF). Uruchom na serwerze, który ma dostęp do internetu:

```bash
docker compose run --rm ifvg-radar python -m app.backtest --symbol BTCUSDT --tf 5m \
    --start 2026-06-01 --end 2026-11-30 --csv /data/trades.csv
# albo bez Dockera: python -m app.backtest --start ... --end ...
```

Raport zawiera: liczbę transakcji, win%, średnie R, PF, max drawdown w R, wynik **out-of-sample** (ostatnie 30%
okresu, `--oos`) oraz **ablację filtrów** (pełny setup vs bez order flow vs bez sweepa), czyli odpowiedź na pytanie,
czy order flow w ogóle coś dodaje. Symulacja jest ostrożna: przy SL i TP w jednej świecy liczy SL, jedna pozycja
naraz, koszty `--fee-bps` + `--slip-bps` na stronę, timeout `--max-hold` świec. Patrz na `n`: kilkanaście
transakcji nie dowodzi niczego.

## Nauka: tryb ślepy, dziennik i dziennik prób

Strona `/learn` ma trzy narzędzia do **nauki obserwowania struktury**, a nie do szukania przewagi.

**Tryb ślepy** (włącz „tryb quiz”, potem „ślepy: najpierw Twoja decyzja”). Po wybraniu setupu wykres kończy się na
świecy sygnału. Nie widać kierunku, wejścia, SL, TP, flag ani wyniku (lista też jest neutralna, filtr kierunku
wyłączony, „+1 świeca” i „pokaż wynik” zablokowane). Najpierw zaznaczasz **strukturę** (wzrostowa / range /
spadkowa), **decyzję** (LONG / SHORT / pomijam), pewność 1-3 i opcjonalnie jedno zdanie „dlaczego”. Po zatwierdzeniu
radar pokazuje swój plan i **auto-strukturę**, a wynik odsłaniasz sam („+1 świeca” albo „pokaż wynik”).

**Auto-struktura** („struktura (auto)” + szerokość swingu k): pivoty z k świecami po obu stronach, etykiety
HH/HL/LH/LL i bias (HH+HL = wzrostowa, LH+LL = spadkowa, reszta = range). Liczona tylko ze świec widocznych na
wykresie, pivot potrzebuje k świec po prawej, więc nic z przyszłości nie wycieka. Działa też poza quizem, jako
nakładka do przeglądania historii.

**Twój dziennik** (`DATA_DIR/journal.jsonl`, eksport: `/api/journal.csv`). Setup można ocenić **raz**: druga odpowiedź
po zobaczeniu wyniku mierzyłaby pamięć. Wycena: zgodnie z radarem = wejście, jego R jest Twoje; „pomijam” jest trafne,
gdy setup radaru przegrał; przeciw radarowi nie jest wyceniane w R (SL i TP byłyby inne). Statystyki: trafność,
średnie R Twoich wejść kontra wszystkie setupy radaru (czy Twój wybór coś dodaje), zgodność struktury z auto oraz
podziały po rodzaju setupu, sesji (UTC), ocenie A/B/C i pewności. Panel zawsze mówi, ile to prób: poniżej 30 to
anegdota, 30-99 orientacyjnie, od 100 sensowna próba (nadal jeden okres rynku).

**Dziennik prób** (`DATA_DIR/reports/trials.csv`). Każdy wariant przetestowany przez `python -m app.backtest` i
`python -m app.research` trafia tam automatycznie, także porażki (wyłączenie: `--no-trials`). Próg zaufania rośnie z
liczbą **unikalnych** pomysłów: `max(3.0, oczekiwane maksimum z N czystych szumów)`, np. 3,0 przy ≤ 10, ok. 3,2 przy
1000, ok. 3,8 przy 10 000. Wynik „przechodzi” tylko z ≥ 100 transakcji i t ≥ próg, gdzie t = średnie R / odch. std. *
√n. To sito przesiewowe, nie dowód. Podsumowanie: `python -m app.trials` (`--tail 20` pokazuje ostatnie wiersze).
Ten sam pomysł na innym podziale (train / OOS / holdout) liczy się jako jedna próba, inny symbol już jako nowa.

Aplikacja nie ma logowania. Dziennik i API są dostępne dla każdego, kto dotrze do portu, więc trzymaj ją za Access
List w NPM albo w Tailscale, tak jak reszta.

## Testy

```bash
pip install pytest && python -m pytest tests -q
```

## Ograniczenia, o których warto wiedzieć

- Delta i CVD pochodzą z **jednej giełdy** (Binance USD-M). Spot, Bybit i OKX mogą pokazywać co innego.
- Domyślne progi to punkt wyjścia, nie wynik optymalizacji. **Nie ma tu backtestu** ani dowodu na przewagę.
  Zanim zaczniesz na tym handlować, sprawdź setup na danych historycznych (`data.binance.vision` ma aggTrades).
- Po rozłączeniu WebSocketu luka jest łatana z REST (klines), ale świeca w trakcie może mieć drobne różnice.
- Ścieżka na żywo (Binance WS + REST) nie była testowana na prawdziwej giełdzie w środowisku, w którym powstał kod
  (brak dostępu). Parsowanie klines jest pokryte testem, a UI i detektor działają na danych syntetycznych.
- Futures `aggTrade` działa od marca 2026 pod `wss://fstream.binance.com/market/ws/...` (stary `/ws/` już nie).

Wykres: TradingView Lightweight Charts™ (Apache-2.0).
