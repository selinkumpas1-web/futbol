import csv
import difflib
import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from logging.handlers import RotatingFileHandler
import re
import sqlite3
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

import saglik

ROOT = Path(__file__).resolve().parent
VERI_DIR = ROOT / "veri"
TAKIM_DIR = VERI_DIR / "takimlar"
ALT_DIR = VERI_DIR / "alternatif"
MODEL_DIR = VERI_DIR / "modeller"
LOG_DIR = VERI_DIR / "log"
for _d in (VERI_DIR, TAKIM_DIR, ALT_DIR, MODEL_DIR, LOG_DIR):
    _d.mkdir(exist_ok=True)

# Günlük: veri/log/futbol.log (2 MB × 4 dosya). Düzey FUTBOL_LOG ortam
# değişkeniyle değişir (DEBUG ayrıntılı: her istek ve önbellek isabeti).
log = logging.getLogger("futbol")
if not log.handlers:
    _h = RotatingFileHandler(LOG_DIR / "futbol.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    _h.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s [%(threadName)s] %(message)s"))
    log.addHandler(_h)
    log.setLevel(os.environ.get("FUTBOL_LOG", "INFO").upper())
    log.propagate = False

DB_PATH = VERI_DIR / "veri.db"
saglik.db_yolu = lambda: DB_PATH   # testler DB_PATH'i değiştirince kayıt da oraya gider
CSV_PATH = VERI_DIR / "football_charts_matches.csv"
LEAGUES_PATH = VERI_DIR / "leagues.json"
FIXTURES_PATH = VERI_DIR / "fixtures.json"
LIMIT_PATH = VERI_DIR / "api_limit.json"

API = "https://api.football-charts.com/api/v1"
DATA_URLS = [
    "https://zenodo.org/records/23348754/files/football_charts_matches.csv?download=1",
    "https://zenodo.org/records/22295583/files/football_charts_matches.csv?download=1",
]
ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer"
TSD = "https://www.thesportsdb.com/api/v1/json/123"
OPEN = "https://raw.githubusercontent.com/openfootball/football.json/master"
UA = {"User-Agent": "Mozilla/5.0 (FutbolTahmin/1.0)"}
GUNLUK_LIMIT = 22
FC_MAX_ACILIS = 4
COLS = [
    "league", "league_name", "country", "season", "match_date", "time",
    "kickoff_utc", "home_team", "away_team", "ht_result", "ft_result",
    "home_goals", "away_goals", "total_goals", "result", "first_goal_time",
    "all_goal_times",
]

EUROPE = {
    "Albania", "Andorra", "Armenia", "Austria", "Azerbaijan", "Belarus",
    "Belgium", "Bosnia and Herzegovina", "Bosnia", "Bulgaria", "Croatia",
    "Cyprus", "Czech Republic", "Czechia", "Denmark", "England", "Estonia",
    "Faroe Islands", "Finland", "France", "Georgia", "Germany", "Gibraltar",
    "Greece", "Hungary", "Iceland", "Ireland", "Israel", "Italy", "Kazakhstan",
    "Kosovo", "Latvia", "Liechtenstein", "Lithuania", "Luxembourg", "Malta",
    "Moldova", "Montenegro", "Netherlands", "North Macedonia",
    "Northern Ireland", "Norway", "Poland", "Portugal", "Romania", "Russia",
    "San Marino", "Scotland", "Serbia", "Slovakia", "Slovenia", "Spain",
    "Sweden", "Switzerland", "Turkey", "Türkiye", "Turkiye",
    "Türkiye Cumhuriyeti", "Ukraine", "Wales",
}

DEFAULT_LEAGUES = [
    {"league": "premier", "name": "Premier League", "country": "England"},
    {"league": "cha", "name": "Championship", "country": "England"},
    {"league": "eng1", "name": "League One", "country": "England"},
    {"league": "eng2", "name": "League Two", "country": "England"},
    {"league": "spain1", "name": "LaLiga EA Sports", "country": "Spain"},
    {"league": "spain2", "name": "LaLiga Hypermotion", "country": "Spain"},
    {"league": "italy1", "name": "Serie A", "country": "Italy"},
    {"league": "italy2", "name": "Serie B", "country": "Italy"},
    {"league": "germany1", "name": "Bundesliga", "country": "Germany"},
    {"league": "germany2", "name": "2. Bundesliga", "country": "Germany"},
    {"league": "germany3", "name": "3. Liga", "country": "Germany"},
    {"league": "france1", "name": "Ligue 1", "country": "France"},
    {"league": "france2", "name": "Ligue 2", "country": "France"},
    {"league": "holland1", "name": "Eredivisie", "country": "Netherlands"},
    {"league": "holland2", "name": "Eerste Divisie", "country": "Netherlands"},
    {"league": "portugal1", "name": "Liga Portugal Betclic", "country": "Portugal"},
    {"league": "portugal2", "name": "Liga Portugal 2 Meu Super", "country": "Portugal"},
    {"league": "belgium1", "name": "Jupiler Pro League", "country": "Belgium"},
    {"league": "belgium2", "name": "Challenger Pro League", "country": "Belgium"},
    {"league": "turkey1", "name": "Trendyol Süper Lig", "country": "Turkey"},
    {"league": "turkey2", "name": "Trendyol 1. Lig", "country": "Turkey"},
    {"league": "scot-premier", "name": "Scottish Premiership", "country": "Scotland"},
    {"league": "greece1", "name": "Super League Greece", "country": "Greece"},
    {"league": "greece2", "name": "Super League Greece 2", "country": "Greece"},
]

PRIORITY = [x["league"] for x in DEFAULT_LEAGUES]

# ger.3, por.2, bel.2 ve gre.2 ESPN'de yok (teams 404, scoreboard/news 400): listede
# tutmak her otomatik kontrolde boş istek ve günlükte uyarı demekti. Bu ligler
# OpenLigaDB / OpenFootball / TheSportsDB / football-charts'tan beslenir.
ESPN_SLUG = {
    "premier": "eng.1", "cha": "eng.2", "eng1": "eng.3", "eng2": "eng.4",
    "spain1": "esp.1", "spain2": "esp.2", "italy1": "ita.1", "italy2": "ita.2",
    "germany1": "ger.1", "germany2": "ger.2",
    "france1": "fra.1", "france2": "fra.2", "holland1": "ned.1",
    "holland2": "ned.2", "portugal1": "por.1",
    "belgium1": "bel.1", "turkey1": "tur.1",
    "turkey2": "tur.2", "scot-premier": "sco.1", "greece1": "gre.1",
}

TSD_ID = {
    "premier": "4328", "cha": "4329", "scot-premier": "4330",
    "germany1": "4331", "italy1": "4332", "france1": "4334",
    "spain1": "4335", "greece1": "4336", "holland1": "4337",
    "belgium1": "4338", "turkey1": "4339", "turkey2": "4676",
}

OPEN_FILE = {
    "premier": "en.1", "cha": "en.2", "germany1": "de.1", "spain1": "es.1",
    "italy1": "it.1", "france1": "fr.1", "holland1": "nl.1", "portugal1": "pt.1",
}

WIKI_DIL = {"turkey1": "tr", "turkey2": "tr"}
WIKI_OZEL = {"turkey1": "Süper Lig", "turkey2": "1. Lig"}
OPENLIGA_ID = {"germany1": "bl1", "germany2": "bl2", "germany3": "bl3"}
OPENLIGA = "https://api.openligadb.de"
KAYNAK_LINK = {
    "ESPN": "https://www.espn.com/soccer/",
    "OpenLigaDB": "https://www.openligadb.de/",
    "TheSportsDB": "https://www.thesportsdb.com/",
    "Sofascore": "https://www.sofascore.com/tr",
    "FotMob": "https://www.fotmob.com/",
    "Transfermarkt": "https://www.transfermarkt.com.tr/",
    "FutbolVerileri": "https://www.futbolverileri.com/tr",
}

# --- Takım adı normalleştirme ---------------------------------------------
# Kaynaklar aynı takımı farklı yazar ("Arsenal FC" / "Arsenal", "Manchester Utd" /
# "Manchester United FC"). normalize_ad yalnız hukuki ekleri ve sayıları atar;
# "City", "United" gibi ayırt edici sözcükler KORUNUR (Man City ≠ Man United).
_HARF = str.maketrans({"ı": "i", "ß": "ss", "ø": "o", "æ": "ae", "đ": "d", "ł": "l"})
_ATILAN = {
    "fc", "afc", "cf", "sc", "ac", "as", "ss", "ssc", "us", "cfc", "bc", "club",
    "calcio", "cd", "ca", "rc", "rcd", "ud", "sv", "vfl", "vfb", "fsv", "tsg",
    "spvgg", "dsc", "sbv", "aj", "es", "ogc", "osc", "sco", "acf", "bsc", "sg",
    "sk", "fk", "nk", "gd", "cs", "pec", "the", "de", "da", "do", "di", "del",
    "of", "and", "e", "kv", "ksv", "fco",
}
_KISALTMA = {
    "utd": "united", "wed": "wednesday", "co": "county", "ath": "athletic",
    "atl": "atletico", "rw": "rot weiss", "munchen": "munich",
}
_ILK_KISALTMA = {"b": "borussia", "man": "manchester"}
# normalleştirilmiş tam ad -> veritabanındaki adın normal biçimi
_ESANLAM = {
    "paris saint germain": "psg", "internazionale milano": "inter",
    "internazionale": "inter", "inter milan": "inter", "athletic": "athletic bilbao",
    "olympique lyonnais": "lyon", "stade brestois": "brest", "stade rennais": "rennes",
    "queens park rangers": "qpr", "west bromwich albion": "west brom",
    "wolverhampton wanderers": "wolves", "wolverhampton": "wolves",
    "spurs": "tottenham", "heart midlothian": "hearts",
    "sporting clube portugal": "sporting cp", "sporting lisbon": "sporting cp",
    "sporting": "sporting cp", "nec": "nijmegen", "nec nijmegen": "nijmegen",
    "go ahead eagles": "ga eagles", "az": "az alkmaar",
    "espanyol barcelona": "espanyol", "bayern": "bayern munich",
    "nottm forest": "nottingham",
    # 07.12: sezon sonuç adı (ESPN) ≠ geçmiş adı; bunlar eşleşmeyince takımın bu
    # sezonki maçları ayrı bir takım gibi sayılıyordu
    "psv eindhoven": "psv", "standard liege": "st liege", "sint truidense": "st truiden",
    "union st gilloise": "royale union", "union saint gilloise": "royale union",
    "hellas verona": "verona", "ado den haag": "den haag", "heracles almelo": "heracles",
    "cologne": "koln", "milton keynes dons": "mk dons", "saint etienne": "st etienne",
    "hamburg": "hamburger", "energie cottbus": "cottbus", "top oss": "oss",
    "erzurum bb": "erzurumspor", "amed sfk": "amedspor", "bodrum": "bodrumspor",
    "deportivo": "dep a coruna", "deportivo la coruna": "dep a coruna",
    "fortuna dusseldorf": "dusseldorf",
}
# "çekirdek" karşılaştırmada atılan genel sözcükler (yalnız tek aday kalırsa geçerli)
_GENEL = {
    "city", "town", "united", "county", "rovers", "wanderers", "athletic",
    "albion", "hotspur", "alexandra", "stanley", "north", "end", "olympique",
    "stade", "racing", "borussia",
}
_YEDEK_EKI = {"ii", "b", "u19", "u21", "u23", "women", "w", "res"}
# Eşleme kuralları değişince artır: kayıtlı modeller (veri/modeller/*.pkl) yeniden eğitilir
ESLEME_SURUM = 4

_lock = threading.Lock()
_esleme_lock = threading.Lock()
_esleme_onbellek = {}
_lig_aday_onbellek = {}
_genel_dizin = None


class LimitError(Exception):
    pass


def bugun():
    return date.today().isoformat()


def sezon():
    today = date.today()
    return f"{today.year}-{str(today.year + 1)[2:]}" if today.month >= 7 else f"{today.year - 1}-{str(today.year)[2:]}"


def onceki_sezon():
    today = date.today()
    return f"{today.year - 1}-{str(today.year)[2:]}" if today.month >= 7 else f"{today.year - 2}-{str(today.year - 1)[2:]}"


def sezon_uzun():
    return f"{sezon()[:4]}-20{sezon()[-2:]}"


def _limit_yuku():
    try:
        data = json.loads(LIMIT_PATH.read_text(encoding="utf-8")) if LIMIT_PATH.exists() else {}
    except Exception:
        data = {}
    if data.get("date") != bugun():
        data = {"date": bugun(), "count": 0}
    return data


def _limit_kaydet(data):
    LIMIT_PATH.write_text(json.dumps(data), encoding="utf-8")


def kota_durumu():
    with _lock:
        data = _limit_yuku()
    return {
        "date": data.get("date", bugun()),
        "used": data.get("count", 0),
        "limit": GUNLUK_LIMIT,
        "remaining": max(0, GUNLUK_LIMIT - data.get("count", 0)),
    }


def kalan_kota():
    return kota_durumu()["remaining"]


def _kota_al():
    with _lock:
        data = _limit_yuku()
        if data.get("count", 0) >= GUNLUK_LIMIT:
            raise LimitError("football-charts günlük kotası doldu; alternatif kaynaklar kullanılıyor.")
        data["count"] = data.get("count", 0) + 1
        _limit_kaydet(data)


def api_get(path):
    _kota_al()
    req = urllib.request.Request(API + path, headers=UA)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            ham = res.read()
        saglik.kaydet(API + path, "football-charts" + path, "ok", time.time() - t0, len(ham))
        return json.loads(ham.decode("utf-8"))
    except Exception as exc:
        saglik.kaydet(API + path, "football-charts" + path, "hata", time.time() - t0, exc=exc)
        if isinstance(exc, urllib.error.HTTPError) and exc.code == 429:
            raise LimitError("football-charts 429 döndürdü; alternatif kaynaklar kullanılıyor.") from exc
        raise


def _json_get(url, timeout=25, ad=""):
    req = urllib.request.Request(url, headers=UA)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            ham = res.read()
        data = json.loads(ham.decode("utf-8"))
    except Exception as exc:
        saglik.kaydet(url, ad, "hata", time.time() - t0, exc=exc)
        raise
    saglik.kaydet(url, ad, "ok", time.time() - t0, len(ham))
    return data


def _cache_yolu(ad):
    return ALT_DIR / (re.sub(r"[^A-Za-z0-9_.-]", "_", ad) + ".json")


def _cache_yaz(yol, data):
    yol.write_text(
        json.dumps({"_cached_at": datetime.now(timezone.utc).isoformat(), "data": data}, ensure_ascii=False),
        encoding="utf-8",
    )


def acik_get(url, ad, ttl=86400, force=False, donustur=None):
    """Önbellekli GET. `donustur` verilirse yanıt önbelleğe yazılmadan önce
    sadeleştirilir (ör. ESPN olaylarından yalnız gereken alanlar)."""
    yol = _cache_yolu(ad)
    if not force and yol.exists():
        try:
            paket = json.loads(yol.read_text(encoding="utf-8"))
            ts = datetime.fromisoformat(paket["_cached_at"])
            if (datetime.now(timezone.utc) - ts).total_seconds() < ttl:
                log.debug("önbellek %s", ad)
                saglik.onbellek_say(url)
                return paket["data"]
        except Exception as exc:
            log.debug("önbellek okunamadı %s: %s", ad, exc)
    t0 = time.time()
    try:
        data = _json_get(url, ad=ad)
        if donustur:
            data = donustur(data)
        _cache_yaz(yol, data)
        log.debug("indirildi %s (%.1f sn)", ad, time.time() - t0)
        return data
    except Exception as exc:
        kisa = url.split("?")[0]
        if yol.exists():
            try:
                eski = json.loads(yol.read_text(encoding="utf-8"))
                log.warning("kaynak hatası %s (%s): %s → eski önbellek kullanıldı (%s)",
                            ad, kisa, exc, eski.get("_cached_at", "?"))
                saglik.yedek_say(url)
                return eski["data"]
            except Exception as exc2:
                log.warning("kaynak hatası %s (%s): %s; önbellek de bozuk: %s", ad, kisa, exc, exc2)
        else:
            log.warning("kaynak hatası %s (%s): %s; önbellek yok", ad, kisa, exc)
        return None


def dosya_indir(url, hedef, ilerleme=None):
    tmp = hedef.with_suffix(hedef.suffix + ".tmp")
    son_hata = None
    for deneme in range(3):
        t0 = time.time()
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=60) as res:
                toplam = int(res.headers.get("Content-Length") or 0)
                okunan = 0
                with tmp.open("wb") as out:
                    while True:
                        parca = res.read(65536)
                        if not parca:
                            break
                        out.write(parca)
                        okunan += len(parca)
                        if ilerleme and toplam:
                            ilerleme(min(99, int(okunan * 100 / toplam)), f"{okunan // 1024} KB indirildi")
            tmp.replace(hedef)
            saglik.kaydet(url, hedef.name, "ok", time.time() - t0, okunan)
            if ilerleme:
                ilerleme(100, "İndirme tamamlandı")
            return
        except Exception as exc:
            son_hata = exc
            saglik.kaydet(url, hedef.name, "hata", time.time() - t0, exc=exc)
            if tmp.exists():
                try:
                    tmp.unlink()
                except Exception:
                    pass
            if deneme < 2:
                time.sleep(1 + deneme)
    raise son_hata


def db_ac():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


_db_hazir = set()


def db_kur():
    if str(DB_PATH) in _db_hazir:
        return
    conn = db_ac()
    cols = ", ".join(f"{c} TEXT" for c in COLS)
    conn.execute(f"CREATE TABLE IF NOT EXISTS matches ({cols})")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_league_date ON matches(league, match_date)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS team_alias ("
        " lig TEXT NOT NULL, kaynak_ad TEXT NOT NULL, db_ad TEXT, db_lig TEXT,"
        " yontem TEXT, skor REAL, guncelleme TEXT,"
        " PRIMARY KEY (lig, kaynak_ad))"
    )
    # Bu sezonun bitmiş maçları (ESPN/OpenLigaDB). Ham adlarla saklanır; modele
    # verilirken kanonik_ad ile eşlenir, böylece sonradan yapılan elle eşleme
    # geçmişe de uygulanır.
    conn.execute(
        "CREATE TABLE IF NOT EXISTS canli_sonuc ("
        " league TEXT NOT NULL, kaynak TEXT NOT NULL, event_id TEXT NOT NULL,"
        " season TEXT, match_date TEXT, time TEXT, kickoff_utc TEXT,"
        " home_raw TEXT, away_raw TEXT, home_goals INTEGER, away_goals INTEGER,"
        " ht_home INTEGER, ht_away INTEGER, guncelleme TEXT,"
        " PRIMARY KEY (league, kaynak, event_id))"
    )
    conn.commit()
    conn.close()
    _db_hazir.add(str(DB_PATH))


def db_say():
    db_kur()
    conn = db_ac()
    try:
        return conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
    finally:
        conn.close()


def csv_ice_aktar(ilerleme=None):
    db_kur()
    conn = db_ac()
    try:
        conn.execute("DELETE FROM matches")
        with CSV_PATH.open("r", encoding="utf-8-sig", newline="") as fh:
            okuyucu = csv.DictReader(fh)
            tampon = []
            for i, satir in enumerate(okuyucu, 1):
                tampon.append(tuple(satir.get(c, "") for c in COLS))
                if len(tampon) >= 2000:
                    conn.executemany(f"INSERT INTO matches VALUES ({','.join('?' for _ in COLS)})", tampon)
                    tampon.clear()
                    if ilerleme and i % 10000 == 0:
                        ilerleme(50 + min(45, i // 2000), f"{i} maç işlendi")
            if tampon:
                conn.executemany(f"INSERT INTO matches VALUES ({','.join('?' for _ in COLS)})", tampon)
        conn.commit()
        return conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
    finally:
        conn.close()
        # Takım listesi değişmiş olabilir: otomatik eşlemeler yeniden hesaplansın
        eslemeleri_sifirla()


def gecmis_sagla(ilerleme=None, zorla=False):
    if zorla or not CSV_PATH.exists():
        son_hata = None
        for url in DATA_URLS:
            try:
                dosya_indir(url, CSV_PATH, ilerleme)
                son_hata = None
                break
            except Exception as exc:
                son_hata = exc
        if son_hata is not None and not CSV_PATH.exists():
            raise son_hata
    if db_say() == 0:
        return csv_ice_aktar(ilerleme)
    return db_say()


def ligler_sagla(zorla=False):
    guncel = False
    if LEAGUES_PATH.exists():
        try:
            guncel = (datetime.now(timezone.utc) - datetime.fromtimestamp(LEAGUES_PATH.stat().st_mtime, timezone.utc)).days < 7
        except Exception:
            guncel = False
    if zorla or not guncel:
        try:
            veri = api_get("/leagues/")
            LEAGUES_PATH.write_text(json.dumps(veri, ensure_ascii=False), encoding="utf-8")
            return veri.get("leagues", [])
        except Exception as exc:
            log.info("lig listesi football-charts'tan alınamadı: %s", exc)
    if LEAGUES_PATH.exists():
        try:
            return json.loads(LEAGUES_PATH.read_text(encoding="utf-8")).get("leagues", [])
        except Exception:
            pass
    return list(DEFAULT_LEAGUES)


def avrupa_ligleri():
    birlesik = {x["league"]: dict(x) for x in DEFAULT_LEAGUES}
    for lig in ligler_sagla():
        kod = lig.get("league")
        if kod:
            birlesik[kod] = {**lig, **birlesik.get(kod, {})}
    return [x for x in birlesik.values() if x.get("country") in EUROPE]


def _espn_puan(lig, force=False):
    slug = ESPN_SLUG.get(lig)
    if not slug:
        return []
    yil = sezon()[:4]
    url = f"https://site.api.espn.com/apis/v2/sports/soccer/{slug}/standings?season={yil}"
    veri = acik_get(url, f"puan_{lig}_{yil}", ttl=21600, force=force)
    if not veri:
        return []
    entries = []
    for cocuk in veri.get("children") or []:
        entries = (cocuk.get("standings") or {}).get("entries") or []
        if entries:
            break
    if not entries:
        entries = (veri.get("standings") or {}).get("entries") or []
    sonuc = []
    for sira, e in enumerate(entries, 1):
        ist = {s.get("name"): s for s in (e.get("stats") or [])}
        def deger(ad, varsayilan=""):
            s = ist.get(ad) or {}
            v = s.get("value")
            if v is None:
                return s.get("summary") or varsayilan
            return int(v) if float(v).is_integer() else v
        takim = e.get("team") or {}
        sonuc.append({
            "rank": deger("rank", sira),
            "team": takim.get("displayName") or takim.get("name") or "?",
            "played": deger("gamesPlayed", 0),
            "won": deger("wins", 0),
            "drawn": deger("ties", 0),
            "lost": deger("losses", 0),
            "goals_for": deger("pointsFor", 0),
            "goals_against": deger("pointsAgainst", 0),
            "goal_diff": deger("pointDifferential", 0),
            "points": deger("points", 0),
            "form": deger("overall", ""),
            "note": (e.get("note") or {}).get("description", ""),
            "_source": "ESPN",
        })
    return sonuc


class _WikiTablo(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self._table = None
        self._row = None
        self._cell = None
        self._link = None
        self._ignore = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script"):
            self._ignore += 1
        if tag == "table" and self._ignore == 0:
            self._table = {"headers": [], "rows": []}
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag in ("th", "td") and self._row is not None:
            self._cell = {"text": [], "link": [], "first": ""}
        elif tag == "a" and self._cell is not None:
            self._link = []

    def handle_data(self, data):
        if self._ignore or self._cell is None:
            return
        self._cell["text"].append(data)
        if self._link is not None:
            self._link.append(data)

    def handle_endtag(self, tag):
        if tag in ("style", "script") and self._ignore:
            self._ignore -= 1
        elif tag == "a" and self._cell is not None and self._link is not None:
            ad = " ".join("".join(self._link).split())
            if ad and not self._cell["first"]:
                self._cell["first"] = ad
            self._link = None
        elif tag in ("th", "td") and self._cell is not None and self._row is not None:
            metin = " ".join("".join(self._cell["text"]).split())
            self._row.append((tag, metin, self._cell["first"]))
            self._cell = None
        elif tag == "tr" and self._row is not None and self._table is not None:
            if not self._table["headers"] and any(x[0] == "th" for x in self._row):
                self._table["headers"] = [" ".join(x[1].split()) for x in self._row]
            elif self._table["headers"]:
                self._table["rows"].append([x[2] or x[1] for x in self._row])
            self._row = None
        elif tag == "table" and self._table is not None:
            self.tables.append(self._table)
            self._table = None


def _wiki_sayfa(lig, ad, force=False):
    dil = WIKI_DIL.get(lig, "en")
    yil = sezon()[:4]
    kisa = sezon()[-2:]
    ozel = WIKI_OZEL.get(lig)
    if ozel:
        return dil, f"{yil}-{kisa} {ozel}"
    adaylar = [f"{yil}–{kisa} {ad}", f"{yil}-{kisa} {ad}"]
    for baslik in adaylar:
        paket = acik_get(
            f"https://{dil}.wikipedia.org/w/api.php?" + urllib.parse.urlencode({
                "action": "parse", "page": baslik, "prop": "text",
                "format": "json", "formatversion": "2",
            }),
            f"wiki_{dil}_{_slug(baslik)}", ttl=21600, force=force,
        )
        if (paket or {}).get("parse", {}).get("text"):
            return dil, baslik
    arama = acik_get(
        f"https://{dil}.wikipedia.org/w/api.php?" + urllib.parse.urlencode({
            "action": "query", "list": "search",
            "srsearch": f"{yil} {ad} league table", "format": "json",
            "formatversion": "2", "srlimit": "3",
        }),
        f"wiki_arama_{dil}_{_slug(ad)}", ttl=86400, force=force,
    ) or {}
    for sonuc in (arama.get("query") or {}).get("search", []):
        baslik = sonuc.get("title", "")
        paket = acik_get(
            f"https://{dil}.wikipedia.org/w/api.php?" + urllib.parse.urlencode({
                "action": "parse", "page": baslik, "prop": "text",
                "format": "json", "formatversion": "2",
            }),
            f"wiki_{dil}_{_slug(baslik)}", ttl=21600, force=force,
        )
        if (paket or {}).get("parse", {}).get("text"):
            return dil, baslik
    return dil, ""


def _sayi(v):
    metin = re.sub(r"[^\d+-]", "", str(v or ""))
    try:
        return int(metin) if metin not in ("", "+", "-") else 0
    except ValueError:
        return 0


def _wiki_puan(lig, lig_adi, force=False):
    dil, baslik = _wiki_sayfa(lig, lig_adi, force=force)
    if not baslik:
        return []
    paket = acik_get(
        f"https://{dil}.wikipedia.org/w/api.php?" + urllib.parse.urlencode({
            "action": "parse", "page": baslik, "prop": "text",
            "format": "json", "formatversion": "2",
        }),
        f"wiki_{dil}_{_slug(baslik)}", ttl=21600, force=force,
    )
    html = (paket or {}).get("parse", {}).get("text", "")
    if not html:
        return []
    ayrıştırıcı = _WikiTablo()
    try:
        ayrıştırıcı.feed(html)
    except Exception:
        return []
    for tablo in ayrıştırıcı.tables:
        sonuc = _wiki_tablo_oku(tablo)
        if sonuc:
            return sonuc
    return []


def _wiki_basliklar_indeks(basliklar, *adlar, onek=True):
    """Önce birebir başlık, sonra (onek=True ise) önek eşleşmesi. Yoksa -1.
    Birebir tur ayrı yapılır: 'p' araması 'poz' başlığına takılmasın."""
    for ad in adlar:
        for i, b in enumerate(basliklar):
            if b == ad:
                return i
    if onek:
        for ad in adlar:
            if len(ad) < 3:
                continue  # 'o', 'g', 'p' gibi tek harflerde önek eşleşmesi yanıltıcı
            for i, b in enumerate(basliklar):
                if b.startswith(ad):
                    return i
    return -1


def _wiki_tablo_oku(tablo):
    """Türkçe (Sıra/Takım/O/G/B/M/AG/YG/AV/P) ve İngilizce
    (Pos/Team/Pld/W/D/L/GF/GA/GD/Pts) puan tablolarını okur."""
    basliklar = [x.lower().strip() for x in tablo["headers"]]
    ix = lambda *a, **k: _wiki_basliklar_indeks(basliklar, *a, **k)
    i_sira = ix("sıra", "sira", "poz", "pos", "rank")
    i_takim = ix("takım", "takim", "team", "club", "kulüp")
    i_p = ix("p", "pts", "puan", "points")
    if min(i_sira, i_takim, i_p) < 0:
        return []
    i_o = ix("o", "pld", "mp", "oyn", "played")
    i_g = ix("g", "w", "won")
    i_b = ix("b", "d", "drawn")
    i_m = ix("m", "l", "lost")
    i_ag = ix("ag", "gf", "atılan")
    i_yg = ix("yg", "ga", "yenilen")
    i_av = ix("av", "gd", "averaj")  # gol farkı: 'gf' (atılan gol) ASLA buraya düşmemeli
    i_not = ix("eleme", "küme", "kume", "qualification", "relegation")

    def al(satir, i):
        return _sayi(satir[i]) if 0 <= i < len(satir) else 0

    sonuc = []
    for satir in tablo["rows"]:
        if max(i_sira, i_takim, i_p) >= len(satir):
            continue
        ad = satir[i_takim].strip()
        if not ad or _sayi(satir[i_sira]) == 0:
            continue
        ag, yg = al(satir, i_ag), al(satir, i_yg)
        sonuc.append({
            "rank": _sayi(satir[i_sira]),
            "team": ad,
            "played": al(satir, i_o),
            "won": al(satir, i_g),
            "drawn": al(satir, i_b),
            "lost": al(satir, i_m),
            "goals_for": ag,
            "goals_against": yg,
            "goal_diff": al(satir, i_av) if i_av >= 0 else ag - yg,
            "points": _sayi(satir[i_p]),
            "form": "",
            "note": satir[i_not].strip() if 0 <= i_not < len(satir) else "",
            "_source": "Wikipedia",
        })
    return sonuc


def _tsd_puan(lig, force=False):
    lid = TSD_ID.get(lig)
    if not lid:
        return []
    veri = acik_get(
        f"{TSD}/lookuptable.php?l={lid}&s={sezon_uzun()}",
        f"tsd_puan_{lig}_{sezon_uzun()}", ttl=21600, force=force,
    ) or {}
    sonuc = []
    for sira, x in enumerate(veri.get("table") or [], 1):
        ad = x.get("strTeam") or ""
        if not ad:
            continue
        sonuc.append({
            "rank": _sayi(x.get("strRank") or sira),
            "team": ad,
            "played": _sayi(x.get("intPlayed")),
            "won": _sayi(x.get("intWin")),
            "drawn": _sayi(x.get("intDraw")),
            "lost": _sayi(x.get("intLoss")),
            "goals_for": _sayi(x.get("intGF")),
            "goals_against": _sayi(x.get("intGA")),
            "goal_diff": _sayi(x.get("intGD")),
            "points": _sayi(x.get("intPoints")),
            "form": x.get("strForm") or "",
            "note": re.sub(r"<[^>]+>", "", x.get("strDescription") or "").strip(),
            "_source": "TheSportsDB",
        })
    return sonuc


def _openliga_puan(lig, force=False):
    kod = OPENLIGA_ID.get(lig)
    if not kod:
        return []
    yil = sezon()[:4]
    veri = acik_get(
        f"{OPENLIGA}/getbltable/{kod}/{yil}",
        f"openliga_puan_{lig}_{yil}", ttl=21600, force=force,
    )
    if not isinstance(veri, list):
        return []
    sonuc = []
    for sira, x in enumerate(veri, 1):
        ad = x.get("teamName") or x.get("shortName") or ""
        if not ad:
            continue
        sonuc.append({
            "rank": sira,
            "team": ad,
            "played": _sayi(x.get("matches")),
            "won": _sayi(x.get("won")),
            "drawn": _sayi(x.get("draw")),
            "lost": _sayi(x.get("lost")),
            "goals_for": _sayi(x.get("goals")),
            "goals_against": _sayi(x.get("opponentGoals")),
            "goal_diff": _sayi(x.get("goalDiff")),
            "points": _sayi(x.get("points")),
            "form": "",
            "note": "",
            "_source": "OpenLigaDB",
        })
    return sonuc


def puan_durumu(lig, force=False):
    ad = next((x.get("name") for x in DEFAULT_LEAGUES if x.get("league") == lig), lig)
    for fn in (_espn_puan, _openliga_puan, lambda l, f: _wiki_puan(l, ad, f), _tsd_puan):
        try:
            satirlar = fn(lig, force)
        except Exception as exc:
            log.warning("puan durumu %s kaynağı hata verdi (%s): %s", getattr(fn, "__name__", "wiki"), lig, exc)
            satirlar = []
        if satirlar:
            log.debug("puan durumu %s: %s (%d takım)", lig, satirlar[0].get("_source"), len(satirlar))
            return satirlar
    log.info("puan durumu bulunamadı: %s", lig)
    return []


_fixtures_lock = threading.Lock()


def _fixtures_yuku():
    # Yazma sürerken okunursa boş liste dönmesin: kilit + birkaç deneme
    for deneme in range(4):
        if not FIXTURES_PATH.exists():
            break
        try:
            with _fixtures_lock:
                return json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))
        except Exception:
            time.sleep(0.2 * (deneme + 1))
    return {"leagues": {}}


def _fixtures_kaydet(data):
    metin = json.dumps(data, ensure_ascii=False)
    gecici = FIXTURES_PATH.with_suffix(".json.tmp")
    with _fixtures_lock:
        gecici.write_text(metin, encoding="utf-8")
        for deneme in range(5):
            try:
                gecici.replace(FIXTURES_PATH)
                return
            except PermissionError:
                time.sleep(0.2 * (deneme + 1))
        FIXTURES_PATH.write_text(metin, encoding="utf-8")


def _slug(ad):
    return re.sub(r"[^a-z0-9]+", "-", str(ad).lower()).strip("-")


def _gelecek(md):
    try:
        return date.fromisoformat(str(md)[:10]) >= date.today() - timedelta(days=1)
    except Exception:
        return True


def _normal_mac(row, code, lig_adi, ulke, kaynak):
    ev = row.get("home_team") or row.get("strHomeTeam") or row.get("team1") or ""
    dep = row.get("away_team") or row.get("strAwayTeam") or row.get("team2") or ""
    md = str(row.get("match_date") or row.get("dateEvent") or row.get("date") or "")[:10]
    saat = str(row.get("time") or row.get("strTime") or "").strip()[:5]
    if "T" in md:
        parca = md.split("T")
        md = parca[0]
        if not saat and len(parca) > 1:
            saat = parca[1][:5]
    return {
        "slug": f"{_slug(ev)}-{_slug(dep)}-{md}".strip("-"),
        "home_team": ev,
        "away_team": dep,
        "match_date": md,
        "time": saat,
        "kickoff_utc": row.get("strTimestamp") or row.get("kickoff_utc") or f"{md}T{saat or '00:00'}:00Z",
        "status": row.get("status") or "SCHEDULED",
        "league": code,
        "country": ulke,
        "real_league_name": lig_adi,
        "model_predictions": row.get("model_predictions") or {},
        "event_id": row.get("event_id", ""),
        "odds": row.get("odds") or {},
        "form": row.get("form") or {},
        "_source": kaynak,
    }


def openfootball_fikstur(code, lig_adi, ulke, force=False):
    dosya = OPEN_FILE.get(code)
    if not dosya:
        return []
    maclar = []
    for sez in (sezon(), onceki_sezon()):
        url = f"{OPEN}/{sez}/{dosya}.json"
        data = acik_get(url, f"open_{code}_{sez}", ttl=86400, force=force)
        if data and data.get("matches"):
            maclar = [m for m in data["matches"] if _gelecek(m.get("date", ""))]
            break
    return [_normal_mac(m, code, lig_adi, ulke, "OpenFootball") for m in maclar]


def tsd_fikstur(code, lig_adi, ulke, force=False):
    lid = TSD_ID.get(code)
    if not lid:
        return []
    events = []
    for gun in range(3):
        tarih = (date.today() + timedelta(days=gun)).isoformat()
        url = f"{TSD}/eventsday.php?d={tarih}&s=Soccer&l={lid}"
        data = acik_get(url, f"tsd_{code}_{tarih}", ttl=43200, force=force)
        events.extend((data or {}).get("events") or [])
    gorulen = set()
    maclar = []
    for e in events:
        if not _gelecek(e.get("dateEvent", "")):
            continue
        anahtar = (e.get("dateEvent", ""), e.get("strHomeTeam", ""), e.get("strAwayTeam", ""))
        if anahtar in gorulen:
            continue
        gorulen.add(anahtar)
        maclar.append(_normal_mac(e, code, lig_adi, ulke, "TheSportsDB"))
    return maclar


def openliga_fikstur(code, lig_adi, ulke, force=False):
    kod = OPENLIGA_ID.get(code)
    if not kod:
        return []
    yil = sezon()[:4]
    veri = acik_get(
        f"{OPENLIGA}/getmatchdata/{kod}/{yil}",
        f"openliga_{code}_{yil}", ttl=21600, force=force,
    )
    if not isinstance(veri, list):
        return []
    maclar = []
    for m in veri:
        utc = str(m.get("matchDateTimeUTC") or m.get("matchDateTime") or "")
        if not _gelecek(utc) or m.get("matchIsFinished"):
            continue
        ev = (m.get("team1") or {}).get("teamName") or ""
        dep = (m.get("team2") or {}).get("teamName") or ""
        if not ev or not dep:
            continue
        maclar.append(_normal_mac({
            "home_team": ev, "away_team": dep,
            "match_date": utc, "time": utc[11:16],
            "kickoff_utc": utc,
            "status": "SCHEDULED",
            "event_id": str(m.get("matchID") or ""),
        }, code, lig_adi, ulke, "OpenLigaDB"))
    return maclar


def espn_fikstur(code, lig_adi, ulke, force=False):
    slug = ESPN_SLUG.get(code)
    if not slug:
        return []
    out = []
    for gun in (date.today(),):
        url = f"{ESPN}/{slug}/scoreboard?dates={gun.strftime('%Y%m%d')}"
        data = acik_get(url, f"espn_fikstur_{code}_{gun.isoformat()}", ttl=3600, force=force)
        for event in (data or {}).get("events", []):
            comp = (event.get("competitions") or [{}])[0]
            ev = dep = ""
            form = {}
            for c in comp.get("competitors", []):
                ad = (c.get("team") or {}).get("displayName", "")
                if c.get("homeAway") == "home":
                    ev = ad
                    form["home"] = c.get("form", "")
                elif c.get("homeAway") == "away":
                    dep = ad
                    form["away"] = c.get("form", "")
            if ev and dep:
                out.append(_normal_mac({
                    "home_team": ev, "away_team": dep,
                    "match_date": event.get("date", ""),
                    "status": (event.get("status") or {}).get("type", {}).get("description", "SCHEDULED"),
                    "event_id": event.get("id", ""),
                    "odds": (comp.get("odds") or [{}])[0],
                    "form": form,
                }, code, lig_adi, ulke, "ESPN"))
    return out


# --- ESPN maç listesi: sonuç eşitleme + fikstür zenginleştirme ---------------
def _temiz(x):
    if isinstance(x, dict):
        return {k: _temiz(v) for k, v in x.items() if k not in ("link", "links", "tracking", "logos")}
    if isinstance(x, list):
        return [_temiz(v) for v in x]
    return x


def _oran_sade(o):
    if not o:
        return {}
    return _temiz({
        "moneyline": o.get("moneyline") or {},
        "total": o.get("total") or {},
        "overUnder": o.get("overUnder"),
        "details": o.get("details", ""),
        "provider": (o.get("provider") or {}).get("name", ""),
    })


def _espn_olay_sade(e):
    comp = (e.get("competitions") or [{}])[0]
    st = (e.get("status") or {}).get("type") or {}
    taraf = {}
    for c in comp.get("competitors", []):
        ls = [x.get("value") for x in (c.get("linescores") or [])]
        taraf[c.get("homeAway")] = {
            "name": (c.get("team") or {}).get("displayName", ""),
            "score": c.get("score"), "form": c.get("form", ""),
            "ht": ls[0] if ls else None,
        }
    odds = comp.get("odds") or []
    return {
        "id": str(e.get("id", "")), "date": e.get("date", ""),
        "completed": bool(st.get("completed")), "state": st.get("state", ""),
        "status": st.get("description") or st.get("name", ""),
        "home": taraf.get("home", {}), "away": taraf.get("away", {}),
        "odds": _oran_sade(odds[0] if odds else {}),
    }


def _espn_sade(data):
    return {"events": [_espn_olay_sade(e) for e in (data or {}).get("events", [])]}


def _espn_olaylar(lig, donem, ttl, force=False):
    """donem: '2026' (yıl, en çok 1000 maç) ya da '202612' (ay)."""
    slug = ESPN_SLUG.get(lig)
    if not slug:
        return []
    limit = 1000 if len(donem) == 4 else 300
    data = acik_get(
        f"{ESPN}/{slug}/scoreboard?dates={donem}&limit={limit}",
        f"espn_sb_{lig}_{donem}", ttl=ttl, force=force, donustur=_espn_sade,
    )
    return (data or {}).get("events") or []


def _tam_sayi(v):
    try:
        return int(float(v))
    except Exception:
        return None


def _yerel_zaman(utc):
    """'2026-12-02T19:30Z' -> ('2026-12-02', '22:30') bilgisayarın saat diliminde."""
    try:
        d = datetime.fromisoformat(str(utc).replace("Z", "+00:00")).astimezone()
        return d.date().isoformat(), d.strftime("%H:%M")
    except Exception:
        return str(utc)[:10], str(utc)[11:16]


def _openliga_sonuclar(lig, force=False):
    kod = OPENLIGA_ID.get(lig)
    if not kod:
        return []
    yil = sezon()[:4]
    veri_ = acik_get(f"{OPENLIGA}/getmatchdata/{kod}/{yil}", f"openliga_{lig}_{yil}", ttl=10800, force=force)
    out = []
    for m in veri_ if isinstance(veri_, list) else []:
        if not m.get("matchIsFinished"):
            continue
        son = next((r for r in m.get("matchResults") or [] if r.get("resultTypeID") == 2), None)
        ara = next((r for r in m.get("matchResults") or [] if r.get("resultTypeID") == 1), None)
        if not son:
            continue
        out.append({
            "kaynak": "OpenLigaDB", "event_id": str(m.get("matchID", "")),
            "utc": str(m.get("matchDateTimeUTC") or ""),
            "home": (m.get("team1") or {}).get("teamName", ""),
            "away": (m.get("team2") or {}).get("teamName", ""),
            "hg": _tam_sayi(son.get("pointsTeam1")), "ag": _tam_sayi(son.get("pointsTeam2")),
            "hth": _tam_sayi((ara or {}).get("pointsTeam1")), "hta": _tam_sayi((ara or {}).get("pointsTeam2")),
        })
    return out


def _lig_sonuclari(lig, force=False):
    bugun_ = date.today()
    yillar = sorted({int(sezon()[:4]), bugun_.year})
    out = []
    for yil in yillar:
        ttl = 3 * 3600 if yil == bugun_.year else 30 * 86400
        for e in _espn_olaylar(lig, str(yil), ttl, force):
            if not e.get("completed"):
                continue
            hg, ag = _tam_sayi(e["home"].get("score")), _tam_sayi(e["away"].get("score"))
            if hg is None or ag is None or not e["home"].get("name") or not e["away"].get("name"):
                continue
            out.append({
                "kaynak": "ESPN", "event_id": e["id"], "utc": e["date"],
                "home": e["home"]["name"], "away": e["away"]["name"], "hg": hg, "ag": ag,
                "hth": _tam_sayi(e["home"].get("ht")), "hta": _tam_sayi(e["away"].get("ht")),
            })
    if not out:
        out = _openliga_sonuclar(lig, force)
    return out


def sonuclari_esitle(ligler=None, force=False, ilerleme=None):
    """Bitmiş maç sonuçlarını canli_sonuc tablosuna yazar.
    Dönüş: {'yeni': n, 'toplam': n, 'ligler': {lig: n}}"""
    if ligler is None:
        ligler = [x["league"] for x in DEFAULT_LEAGUES if x["league"] in ESPN_SLUG or x["league"] in OPENLIGA_ID]
    db_kur()
    conn = db_ac()
    try:
        once = conn.execute("SELECT COUNT(*) FROM canli_sonuc").fetchone()[0]
    finally:
        conn.close()
    sonuc = {}
    simdi = datetime.now().isoformat(timespec="seconds")
    with ThreadPoolExecutor(max_workers=8) as havuz:
        isler = {havuz.submit(_lig_sonuclari, lig, force): lig for lig in ligler}
        for i, islem in enumerate(as_completed(isler), 1):
            lig = isler[islem]
            try:
                satirlar = islem.result()
            except Exception as exc:
                log.warning("sonuç eşitleme %s hata: %s", lig, exc)
                satirlar = []
            if satirlar:
                kayitlar = []
                for s in satirlar:
                    md, saat = str(s["utc"])[:10], str(s["utc"])[11:16]
                    kayitlar.append((
                        lig, s["kaynak"], s["event_id"], _sezon_csv(md), md, saat, s["utc"],
                        s["home"], s["away"], s["hg"], s["ag"], s["hth"], s["hta"], simdi,
                    ))
                with _esleme_lock:
                    conn = db_ac()
                    try:
                        conn.executemany(
                            "INSERT OR REPLACE INTO canli_sonuc VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", kayitlar
                        )
                        conn.commit()
                    finally:
                        conn.close()
            sonuc[lig] = len(satirlar)
            if ilerleme:
                ilerleme(min(99, i * 100 // max(1, len(ligler))), f"Sonuçlar: {lig} {len(satirlar)} maç")
    conn = db_ac()
    try:
        sonra = conn.execute("SELECT COUNT(*) FROM canli_sonuc").fetchone()[0]
    finally:
        conn.close()
    log.info("sonuç eşitleme: %d kayıt (%+d); boş ligler: %s", sonra, sonra - once,
             ", ".join(k for k, v in sonuc.items() if not v) or "-")
    if sonra != once:
        # Yeni takım adları gelmiş olabilir: otomatik eşlemeler yeniden hesaplansın
        eslemeleri_sifirla()
    return {"yeni": sonra - once, "toplam": sonra, "ligler": sonuc}


def _espn_yakin(lig, force=False):
    bugun_ = date.today()
    aylar = [bugun_.strftime("%Y%m")]
    ileri = bugun_ + timedelta(days=10)
    if ileri.strftime("%Y%m") not in aylar:
        aylar.append(ileri.strftime("%Y%m"))
    olaylar = []
    for ay in aylar:
        olaylar.extend(_espn_olaylar(lig, ay, ttl=1800, force=force))
    sinir = (bugun_ - timedelta(days=1)).isoformat()
    return [e for e in olaylar if not e.get("completed") and str(e.get("date", ""))[:10] >= sinir]


def _gun_farki(a, b):
    try:
        return abs((date.fromisoformat(str(a)[:10]) - date.fromisoformat(str(b)[:10])).days)
    except Exception:
        return 99


def _lig_zenginlestir(lig, kayit, force=False):
    """ESPN'deki yakın maçları fikstürle eşler: oran, form, kesin saat, durum ekler;
    fikstürde olmayan ESPN maçlarını ekler. Dönüş: (maçlar, eşlenen, eklenen)."""
    olaylar = _espn_yakin(lig, force)
    maclar_ = list(kayit.get("matches", []))
    if not olaylar:
        return maclar_, 0, 0
    lig_bilgi = next((x for x in DEFAULT_LEAGUES if x["league"] == lig), {})
    dizin = {}
    for i, m in enumerate(maclar_):
        anahtar = (kanonik_ad(lig, m.get("home_team", "")), kanonik_ad(lig, m.get("away_team", "")))
        dizin.setdefault(anahtar, []).append(i)
    eslenen = eklenen = 0
    for e in olaylar:
        ev, dep = e["home"].get("name", ""), e["away"].get("name", "")
        if not ev or not dep:
            continue
        md, saat = _yerel_zaman(e["date"])
        ek = {
            "odds": e.get("odds") or {},
            "form": {"home": e["home"].get("form", ""), "away": e["away"].get("form", "")},
            "status": e.get("status") or "SCHEDULED",
            "event_id": e["id"], "kickoff_utc": e["date"],
        }
        anahtar = (kanonik_ad(lig, ev), kanonik_ad(lig, dep))
        hedef = next((i for i in dizin.get(anahtar, []) if _gun_farki(maclar_[i].get("match_date"), md) <= 1), None)
        if hedef is not None:
            m = dict(maclar_[hedef])
            m.update(ek)
            m["match_date"], m["time"] = md, saat
            kaynak = m.get("_source") or kayit.get("source", "")
            if "ESPN" not in kaynak:
                m["_source"] = f"{kaynak}+ESPN" if kaynak else "ESPN"
            maclar_[hedef] = m
            eslenen += 1
        else:
            yeni = _normal_mac({"home_team": ev, "away_team": dep, "match_date": md, "time": saat},
                               lig, lig_bilgi.get("name", lig), lig_bilgi.get("country", ""), "ESPN")
            yeni.update(ek)
            maclar_.append(yeni)
            dizin.setdefault(anahtar, []).append(len(maclar_) - 1)
            eklenen += 1
    return maclar_, eslenen, eklenen


def fikstur_zenginlestir(data=None, force=False, ilerleme=None):
    data = data or _fixtures_yuku()
    ligler = [x["league"] for x in DEFAULT_LEAGUES if x["league"] in ESPN_SLUG]
    ozet = {"eslenen": 0, "eklenen": 0, "oranli": 0}
    with ThreadPoolExecutor(max_workers=8) as havuz:
        isler = {
            havuz.submit(_lig_zenginlestir, lig, data["leagues"].get(lig, {}), force): lig
            for lig in ligler
        }
        for islem in as_completed(isler):
            lig = isler[islem]
            try:
                maclar_, eslenen, eklenen = islem.result()
            except Exception as exc:
                log.warning("ESPN zenginleştirme %s hata: %s", lig, exc)
                continue
            kayit = data["leagues"].setdefault(lig, {"fetched": "", "checked": "", "matches": [], "source": "ESPN"})
            kayit["matches"] = maclar_
            kayit["enriched"] = datetime.now().isoformat(timespec="seconds")
            if not kayit.get("source"):
                kayit["source"] = "ESPN"
            ozet["eslenen"] += eslenen
            ozet["eklenen"] += eklenen
            if ilerleme:
                ilerleme(99, f"ESPN: {lig} {eslenen} eşlendi, {eklenen} eklendi")
    ozet["oranli"] = sum(
        1 for k in data["leagues"].values() for m in k.get("matches", []) if (m.get("odds") or {}).get("moneyline")
    )
    log.info("ESPN zenginleştirme: %s", ozet)
    _fixtures_kaydet(data)
    return ozet


def _fikstur_tek(item, zorla, fc_kalan, fc_lock):
    code = item.get("league")
    lig_adi = item.get("name") or item.get("league_name") or code
    ulke = item.get("country", "")
    for fn in (openfootball_fikstur, tsd_fikstur, openliga_fikstur, espn_fikstur):
        try:
            maclar = fn(code, lig_adi, ulke, force=zorla)
        except Exception as exc:
            log.warning("fikstür %s kaynağı hata verdi (%s): %s", fn.__name__, code, exc)
            maclar = []
        if maclar:
            kaynak = {
                "openfootball_fikstur": "OpenFootball",
                "tsd_fikstur": "TheSportsDB",
                "espn_fikstur": "ESPN",
                "openliga_fikstur": "OpenLigaDB",
            }.get(fn.__name__, fn.__name__)
            return code, maclar, kaynak
    with fc_lock:
        if fc_kalan[0] <= 0:
            return code, [], ""
        fc_kalan[0] -= 1
    try:
        sonuc = api_get(f"/leagues/{code}/fixtures/")
        return code, sonuc.get("matches", []), "football-charts"
    except Exception as exc:
        log.info("football-charts fikstür %s alınamadı: %s", code, exc)
        with fc_lock:
            fc_kalan[0] += 1
        return code, [], ""


def fikstur_sagla(ilerleme=None, zorla=False, max_fc=None):
    ligler = avrupa_ligleri()
    data = _fixtures_yuku()
    bugunku = bugun()
    sirali = sorted(ligler, key=lambda x: PRIORITY.index(x["league"]) if x.get("league") in PRIORITY else 999)
    eski = data["leagues"]
    bekleyen = [
        x for x in sirali
        if x.get("league") and (zorla or eski.get(x["league"], {}).get("checked") != bugunku)
    ]
    fc_kalan = [min(kalan_kota(), GUNLUK_LIMIT if max_fc is None else max_fc)]
    fc_lock = threading.Lock()
    guncellenen = 0
    toplam = max(1, len(bekleyen))
    with ThreadPoolExecutor(max_workers=8) as havuz:
        isler = [havuz.submit(_fikstur_tek, item, zorla, fc_kalan, fc_lock) for item in bekleyen]
        for islem in as_completed(isler):
            try:
                code, maclar, kaynak = islem.result()
            except Exception as exc:
                log.warning("fikstür işi hata verdi: %s", exc)
                continue
            kayit = eski.get(code, {})
            if maclar:
                eski[code] = {
                    "fetched": bugunku, "checked": bugunku,
                    "matches": maclar, "source": kaynak,
                }
                guncellenen += 1
            else:
                eski[code] = {
                    "fetched": kayit.get("fetched", ""), "checked": bugunku,
                    "matches": kayit.get("matches", []), "source": kayit.get("source", ""),
                }
            if ilerleme:
                ilerleme(min(99, guncellenen * 100 // toplam), f"{code}: {kaynak or 'önbellek'}")
    _fixtures_kaydet(data)
    # ESPN her çağrıda (30 dk önbellekle) oran / saat / durum ekler
    try:
        fikstur_zenginlestir(data, force=zorla, ilerleme=ilerleme)
    except Exception:
        log.exception("ESPN zenginleştirme başarısız")
    return tum_fiksturler(data)


def tum_fiksturler(data=None):
    data = data or _fixtures_yuku()
    out = []
    for code, kayit in data.get("leagues", {}).items():
        for mac in kayit.get("matches", []):
            row = dict(mac)
            row["league"] = code
            row["league_name"] = mac.get("real_league_name") or code
            row["_fetched"] = kayit.get("fetched", "")
            row["_source"] = mac.get("_source") or kayit.get("source", "")
            out.append(row)
    out = _ciftleri_ayikla(out)
    out.sort(key=lambda x: (x.get("match_date", ""), x.get("time", "")))
    return out


def _ciftleri_ayikla(out, gun=4):
    """Aynı maç iki kaynaktan gelebilir (ESPN saatli + OpenFootball saatsiz/hafta sonu
    tarihli). ESPN kaydı (event_id'li) varsa aynı lig + aynı iki takım ±gun içindeki
    diğer kayıt atılır; yoksa saatsiz kopyanın tahmini maçtan sonra da güncelleniyordu."""
    gruplar = {}
    for i, m in enumerate(out):
        lig = m.get("league", "")
        k = (lig, kanonik_ad(lig, m.get("home_team", "")), kanonik_ad(lig, m.get("away_team", "")))
        gruplar.setdefault(k, []).append(i)

    def gun_(m):
        try:
            return date.fromisoformat(str(m.get("match_date", ""))[:10])
        except ValueError:
            return None

    at = set()
    for idx in gruplar.values():
        if len(idx) < 2:
            continue
        espn = [gun_(out[j]) for j in idx if out[j].get("event_id")]
        for i in idx:
            if out[i].get("event_id"):
                continue
            d = gun_(out[i])
            if d and any(e and abs((d - e).days) <= gun for e in espn):
                at.add(i)
    return [m for i, m in enumerate(out) if i not in at] if at else out


def lig_fikstur_sayilari():
    data = _fixtures_yuku()
    return {k: len(v.get("matches", [])) for k, v in data.get("leagues", {}).items()}


def _sezon_csv(md):
    """Tarihin CSV biçimindeki sezonu: '2026-2027'."""
    try:
        d = date.fromisoformat(str(md)[:10])
    except Exception:
        return ""
    y = d.year if d.month >= 7 else d.year - 1
    return f"{y}-{y + 1}"


def _canli_satirlar(conn, lig=None):
    """canli_sonuc satırlarını matches biçimine çevirir.
    - CSV'nin son tarihinden SONRAKİ maçlar doğrudan alınır.
    - CSV'nin kapsadığı dönemdeki maçlar yalnız CSV'de gerçekten yoksa alınır
      (aynı lig + aynı iki takım ± 1 gün). O dönemde CSV esas kaynaktır: iki takım
      adı da CSV adına eşlenemiyorsa satır alınmaz (aynı takım iki adla bölünmesin)."""
    if lig:
        csv_son = {lig: (conn.execute("SELECT MAX(match_date) FROM matches WHERE league=?", (lig,)).fetchone()[0] or "")}
        rows = conn.execute("SELECT * FROM canli_sonuc WHERE league=?", (lig,)).fetchall()
    else:
        csv_son = {r[0]: r[1] or "" for r in conn.execute("SELECT league, MAX(match_date) FROM matches GROUP BY league")}
        rows = conn.execute("SELECT * FROM canli_sonuc").fetchall()
    rows = [dict(r) for r in rows]
    ortusen = [r for r in rows if r["match_date"] <= csv_son.get(r["league"], "")]
    csv_anahtar = set()
    if ortusen:
        en_eski = (date.fromisoformat(min(r["match_date"] for r in ortusen)[:10]) - timedelta(days=1)).isoformat()
        for c in conn.execute(
            "SELECT league, home_team, away_team, match_date FROM matches WHERE match_date >= ?"
            + (" AND league=?" if lig else ""),
            (en_eski, lig) if lig else (en_eski,),
        ):
            csv_anahtar.add((c[0], c[1], c[2], str(c[3])[:10]))
    adlar = {x["league"]: x for x in DEFAULT_LEAGUES}
    out = []
    for r in rows:
        if r["match_date"] <= csv_son.get(r["league"], ""):
            ev_b = kanonik_bilgi(r["league"], r["home_raw"])
            dep_b = kanonik_bilgi(r["league"], r["away_raw"])
            if ev_b.get("yontem") in ("eslesmedi", "sezon_adi") or dep_b.get("yontem") in ("eslesmedi", "sezon_adi"):
                continue
            d0 = date.fromisoformat(r["match_date"][:10])
            if any(
                (r["league"], ev_b["db_ad"], dep_b["db_ad"], (d0 + timedelta(days=k)).isoformat()) in csv_anahtar
                for k in (-1, 0, 1)
            ):
                continue
        hg, ag = r["home_goals"], r["away_goals"]
        ht = f"{r['ht_home']}:{r['ht_away']}" if r["ht_home"] is not None and r["ht_away"] is not None else ""
        bilgi = adlar.get(r["league"], {})
        out.append({
            "league": r["league"], "league_name": bilgi.get("name", r["league"]),
            "country": bilgi.get("country", ""), "season": r["season"],
            "match_date": r["match_date"], "time": r["time"], "kickoff_utc": r["kickoff_utc"],
            "home_team": kanonik_ad(r["league"], r["home_raw"]),
            "away_team": kanonik_ad(r["league"], r["away_raw"]),
            "ht_result": ht, "ft_result": f"{hg}:{ag}",
            "home_goals": str(hg), "away_goals": str(ag), "total_goals": str(hg + ag),
            "result": "H" if hg > ag else ("D" if hg == ag else "A"),
            "first_goal_time": "", "all_goal_times": "", "_kaynak": r["kaynak"],
        })
    return out


def maclar(lig=None):
    """Geçmiş maçlar: CSV (matches) + bu sezonun canlı eşitlenen sonuçları."""
    db_kur()
    conn = db_ac()
    try:
        if lig and lig != "Tümü":
            rows = [dict(r) for r in conn.execute("SELECT * FROM matches WHERE league=? ORDER BY match_date", (lig,))]
            rows += _canli_satirlar(conn, lig)
        else:
            rows = [dict(r) for r in conn.execute("SELECT * FROM matches ORDER BY match_date")]
            rows += _canli_satirlar(conn)
    finally:
        conn.close()
    rows.sort(key=lambda x: (x.get("match_date", ""), x.get("time", "")))
    return rows


def veri_imzasi():
    """Model önbelleği için: geçmiş veri ya da elle eşleme değişince değişir."""
    db_kur()
    conn = db_ac()
    try:
        csv_n = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
        c = conn.execute("SELECT COUNT(*), MAX(match_date) FROM canli_sonuc").fetchone()
        e = conn.execute("SELECT COUNT(*), MAX(guncelleme) FROM team_alias WHERE yontem='elle'").fetchone()
    finally:
        conn.close()
    return f"{csv_n}+{c[0]}@{c[1] or '-'}~{e[0]}@{e[1] or '-'}~v{ESLEME_SURUM}"


def takim_adlari(lig=None):
    db_kur()
    conn = db_ac()
    try:
        if lig:
            rows = conn.execute(
                "SELECT home_team AS ad FROM matches WHERE league=? UNION SELECT away_team AS ad FROM matches WHERE league=?",
                (lig, lig),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT home_team AS ad FROM matches UNION SELECT away_team AS ad FROM matches"
            ).fetchall()
        return sorted({r["ad"] for r in rows if r["ad"]})
    finally:
        conn.close()


def normalize_ad(ad):
    """Kaynaktan bağımsız karşılaştırma biçimi: küçük harf, aksansız, hukuki
    ekler/sayılar atılmış, kısaltmalar açılmış. Ayırt edici sözcükler korunur."""
    s = str(ad or "").lower().translate(_HARF)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.replace("&", " and ").replace(".", "")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    out = []
    for p in s.split():
        if p.isdigit() or p in _ATILAN:
            continue
        if not out and p in _ILK_KISALTMA:
            p = _ILK_KISALTMA[p]
        else:
            p = _KISALTMA.get(p, p)
        out.extend(p.split())
    s = " ".join(out)
    return _ESANLAM.get(s, s)


def _cekirdek(norm):
    kalan = [x for x in norm.split() if x not in _GENEL]
    return " ".join(kalan) or norm


def ad_esle(ad, adaylar, gevsek=True):
    """`ad`ı `adaylar` listesindeki bir adla eşleştirir.
    Dönüş: (eşleşen_ad | None, yöntem, skor). `adaylar` yeniden eskiye sıralı
    verilirse aynı normal biçimdeki adlardan en güncel olanı seçilir.
    gevsek=False iken yalnız birebir / normal / çekirdek eşleşme yapılır."""
    hedef = normalize_ad(ad)
    if not hedef:
        return None, "eslesmedi", 0.0
    norm = [(a, normalize_ad(a)) for a in adaylar if a]
    for a, _ in norm:
        if a == ad:
            return a, "birebir", 1.0
    for a, n in norm:
        if n == hedef:
            return a, "normal", 1.0
    cek = _cekirdek(hedef)
    cek_adaylar = {a for a, n in norm if n and _cekirdek(n) == cek}
    if len(cek_adaylar) == 1:
        return cek_adaylar.pop(), "cekirdek", 0.95
    if not gevsek:
        return None, "eslesmedi", 0.0
    ht = set(hedef.split())
    # Aday adın tüm sözcükleri kaynak adda var: "Brighton" ⊆ "Brighton Hove Albion"
    kap = [(len(n.split()), a) for a, n in norm
           if n and set(n.split()) <= ht and len(n.replace(" ", "")) >= 4]
    if kap:
        en = max(k for k, _ in kap)
        sec = {a for k, a in kap if k == en}
        if len(sec) == 1:
            return sec.pop(), "kapsama", 0.9
    # Kaynak ad aday adın içinde: "Hertha" ⊂ "Hertha Berlin" (II/U21 takımları hariç)
    if len(hedef.replace(" ", "")) >= 3:
        ters = {a for a, n in norm
                if ht < set(n.split()) and not ((set(n.split()) - ht) & _YEDEK_EKI)}
        if len(ters) == 1:
            return ters.pop(), "ters_kapsama", 0.85
    skorlar = sorted(
        ((difflib.SequenceMatcher(None, hedef, n).ratio(), a) for a, n in norm if n),
        reverse=True,
    )
    if skorlar and skorlar[0][0] >= 0.88 and (len(skorlar) == 1 or skorlar[0][0] - skorlar[1][0] >= 0.04):
        return skorlar[0][1], "benzerlik", round(skorlar[0][0], 3)
    return None, "eslesmedi", 0.0


def _lig_adaylari(lig):
    """Ligin veritabanındaki takım adları, son oynadığı maça göre yeniden eskiye."""
    if lig in _lig_aday_onbellek:
        return _lig_aday_onbellek[lig]
    db_kur()
    conn = db_ac()
    try:
        rows = conn.execute(
            "SELECT ad, MAX(md) AS son FROM ("
            " SELECT home_team AS ad, match_date AS md FROM matches WHERE league=?"
            " UNION ALL SELECT away_team, match_date FROM matches WHERE league=?)"
            " WHERE ad <> '' GROUP BY ad ORDER BY son DESC",
            (lig, lig),
        ).fetchall()
    finally:
        conn.close()
    adlar = [r["ad"] for r in rows]
    _lig_aday_onbellek[lig] = adlar
    return adlar


def _genel_dizin_al():
    """Tüm liglerdeki adlar için normal ve çekirdek dizin (lig değiştiren takımlar için)."""
    global _genel_dizin
    if _genel_dizin is not None:
        return _genel_dizin
    db_kur()
    conn = db_ac()
    try:
        rows = conn.execute(
            "SELECT ad, league, MAX(md) AS son FROM ("
            " SELECT home_team AS ad, league, match_date AS md FROM matches"
            " UNION ALL SELECT away_team, league, match_date FROM matches)"
            " WHERE ad <> '' GROUP BY ad, league ORDER BY son DESC"
        ).fetchall()
    finally:
        conn.close()
    normal, cekirdek, lig_by_ad = {}, {}, {}
    for r in rows:
        lig_by_ad.setdefault(r["ad"], r["league"])
        n = normalize_ad(r["ad"])
        if not n:
            continue
        normal.setdefault(n, []).append((r["ad"], r["league"]))
        cekirdek.setdefault(_cekirdek(n), set()).add(r["ad"])
    _genel_dizin = {"normal": normal, "cekirdek": cekirdek, "lig": lig_by_ad}
    return _genel_dizin


def _esleme_hesapla(lig, ad):
    db_ad, yontem, skor = ad_esle(ad, _lig_adaylari(lig))
    if db_ad:
        return {"db_ad": db_ad, "db_lig": lig, "yontem": yontem, "skor": skor}
    # Lige yeni çıkan/düşen takım: geçmişi başka ligde. Sezon adına düşmeden ÖNCE
    # bakılır; yoksa sezon sonuç adı kendisiyle eşleşip takımın geçmişi kopuyordu.
    diger = _diger_lig_esle(ad, lig)
    if diger:
        return diger
    # Geçmişte hiç yok (ilk kez bu lige gelen): sezon sonuçlarındaki adla birleştir;
    # fikstür adı ile sonuç adı aynı takımı gösterir.
    sezon_adlari = _sezon_ham_adlari(lig)
    if sezon_adlari:
        ham, yontem, skor = ad_esle(ad, sezon_adlari)
        if ham:
            if ham != ad:
                b = kanonik_bilgi(lig, ham)
                if b.get("db_ad"):
                    return {**b, "yontem": "sezon_adi"}
            return {"db_ad": ham, "db_lig": lig, "yontem": "sezon_adi", "skor": skor}
    # Son çare (eski davranış): ülkeden bağımsız birebir normal / tek çekirdek
    dizin = _genel_dizin_al()
    n = normalize_ad(ad)
    if n in dizin["normal"]:
        a, l = dizin["normal"][n][0]
        return {"db_ad": a, "db_lig": l, "yontem": "diger_lig", "skor": 0.9}
    cek = dizin["cekirdek"].get(_cekirdek(n)) or set()
    if len(cek) == 1:
        a = next(iter(cek))
        return {"db_ad": a, "db_lig": dizin["lig"].get(a, ""), "yontem": "diger_lig", "skor": 0.85}
    return {"db_ad": "", "db_lig": "", "yontem": "eslesmedi", "skor": 0.0}


_ULKE_ON = (
    ("premier", "eng"), ("cha", "eng"), ("national", "eng"), ("eng", "eng"),
    ("spain", "esp"), ("segunda", "esp"), ("primera", "esp"), ("scot", "sco"),
)


def _ulke(lig):
    """Lig kodundan ülke: 'spain2' -> 'esp', 'cha' -> 'eng', 'holland1' -> 'holland'."""
    lig = str(lig or "").lower()
    for on, u in _ULKE_ON:
        if lig.startswith(on):
            return u
    return re.sub(r"[0-9].*$", "", lig)


def _diger_lig_esle(ad, lig):
    """Aynı ülkenin diğer liglerindeki geçmiş adlarda güvenli eşleşme: normal biçim,
    tek çekirdek ya da tek kapsama ("Bolton" ⊆ "Bolton Wanderers").
    Kadın/altyapı takımları hiçbir yönde birleştirilmez."""
    dizin = _genel_dizin_al()
    n = normalize_ad(ad)
    if not n:
        return None
    ulke = _ulke(lig)
    yedek = _YEDEK_EKI | {"jong", "u20", "u18"}
    ht = set(n.split())
    if ht & yedek or str(lig).startswith("w"):
        return None

    def uygun(a, l):
        return _ulke(l) == ulke and not str(l).startswith("w") and not (set(normalize_ad(a).split()) & yedek)

    adaylar = [(a, l) for a, l in dizin["normal"].get(n, []) if uygun(a, l)]
    if adaylar:
        a, l = adaylar[0]
        return {"db_ad": a, "db_lig": l, "yontem": "diger_lig", "skor": 0.9}
    cek = {a for a in (dizin["cekirdek"].get(_cekirdek(n)) or set()) if uygun(a, dizin["lig"].get(a, ""))}
    if len(cek) == 1:
        a = next(iter(cek))
        return {"db_ad": a, "db_lig": dizin["lig"].get(a, ""), "yontem": "diger_lig", "skor": 0.85}
    kap = {}
    for norm, adlar in dizin["normal"].items():
        ks = set(norm.split())
        # Artan sözcükler yalnız genel ekler olmalı: "Hull City" -> "Hull" olur,
        # "Fortuna Köln" -> "Köln" olmaz
        if not (ks <= ht) or len(norm.replace(" ", "")) < 4 or not ((ht - ks) <= _GENEL):
            continue
        uy = [(a, l) for a, l in adlar if uygun(a, l)]
        if uy:
            kap.setdefault(len(ks), {})[norm] = uy[0]
    if kap:
        en = kap[max(kap)]
        if len(en) == 1:
            a, l = next(iter(en.values()))
            return {"db_ad": a, "db_lig": l, "yontem": "diger_lig", "skor": 0.8}
    return None


def _sezon_ham_adlari(lig):
    anahtar = ("sezon", lig)
    if anahtar in _lig_aday_onbellek:
        return _lig_aday_onbellek[anahtar]
    db_kur()
    conn = db_ac()
    try:
        rows = conn.execute(
            "SELECT ad, MAX(md) son FROM (SELECT home_raw ad, match_date md FROM canli_sonuc WHERE league=?"
            " UNION ALL SELECT away_raw, match_date FROM canli_sonuc WHERE league=?)"
            " WHERE ad <> '' GROUP BY ad ORDER BY son DESC",
            (lig, lig),
        ).fetchall()
    finally:
        conn.close()
    adlar = [r["ad"] for r in rows]
    _lig_aday_onbellek[anahtar] = adlar
    return adlar


def kanonik_bilgi(lig, ad):
    """Kaynak adının veritabanı karşılığı: {db_ad, db_lig, yontem, skor}.
    Sonuç team_alias tablosunda saklanır; elle girilen eşleme her zaman önceliklidir."""
    ad = str(ad or "").strip()
    anahtar = (lig, ad)
    if anahtar in _esleme_onbellek:
        return _esleme_onbellek[anahtar]
    if not ad:
        return {"db_ad": "", "db_lig": "", "yontem": "eslesmedi", "skor": 0.0}
    db_kur()
    conn = db_ac()
    try:
        r = conn.execute(
            "SELECT db_ad, db_lig, yontem, skor FROM team_alias WHERE lig=? AND kaynak_ad=?",
            (lig, ad),
        ).fetchone()
    finally:
        conn.close()
    if r:
        bilgi = dict(r)
    else:
        bilgi = _esleme_hesapla(lig, ad)
    # "Eşleşmedi" kalıcı yazılmaz: yeni veri gelince her açılışta yeniden denenir
    if not r and bilgi["yontem"] != "eslesmedi":
        with _esleme_lock:
            conn = db_ac()
            try:
                conn.execute(
                    "INSERT OR IGNORE INTO team_alias VALUES (?,?,?,?,?,?,?)",
                    (lig, ad, bilgi["db_ad"], bilgi["db_lig"], bilgi["yontem"], bilgi["skor"],
                     datetime.now().isoformat(timespec="seconds")),
                )
                conn.commit()
            finally:
                conn.close()
    _esleme_onbellek[anahtar] = bilgi
    return bilgi


# --- Transfermarkt: YALNIZ BAĞLANTI ------------------------------------------
# Transfermarkt kullanım koşulları 11.1 metin ve veri madenciliği hakkını açıkça
# saklı tutuyor (UrhG §44b) ve robots.txt yapay zekâ botlarını engelliyor. Bu yüzden
# program oradan veri ÇEKMEZ; kullanıcı kendi tarayıcısında açsın diye bağlantı verir.
TM_LIG = {
    "turkey1": ("super-lig", "TR1"), "turkey2": ("1-lig", "TR2"),
    "premier": ("premier-league", "GB1"), "cha": ("championship", "GB2"),
    "eng1": ("league-one", "GB3"), "eng2": ("league-two", "GB4"),
    "spain1": ("laliga", "ES1"), "spain2": ("laliga2", "ES2"),
    "italy1": ("serie-a", "IT1"), "italy2": ("serie-b", "IT2"),
    "germany1": ("bundesliga", "L1"), "germany2": ("2-bundesliga", "L2"), "germany3": ("3-liga", "L3"),
    "france1": ("ligue-1", "FR1"), "france2": ("ligue-2", "FR2"),
    "holland1": ("eredivisie", "NL1"), "holland2": ("keuken-kampioen-divisie", "NL2"),
    "portugal1": ("liga-portugal", "PO1"), "portugal2": ("liga-portugal-2", "PO2"),
    "belgium1": ("jupiler-pro-league", "BE1"), "belgium2": ("challenger-pro-league", "BE2"),
    "scot-premier": ("scottish-premiership", "SC1"), "greece1": ("super-league-1", "GR1"),
}
TM_KOK = "https://www.transfermarkt.com.tr"


def transfermarkt_linkleri(lig, takim=None):
    """[(etiket, url)] — tarayıcıda açılmak için; program bu adreslere istek atmaz."""
    out = []
    if lig in TM_LIG:
        slug, kod = TM_LIG[lig]
        out.append(("Transfermarkt: ligin sakat oyuncuları", f"{TM_KOK}/{slug}/verletztespieler/wettbewerb/{kod}"))
    if takim:
        out.append((f"Transfermarkt: {takim} (kadro, cezalılar)",
                    f"{TM_KOK}/schnellsuche/ergebnis/schnellsuche?query={urllib.parse.quote(takim)}"))
    return out


def kanonik_ad(lig, ad):
    """Modele verilecek ad: eşleşme varsa veritabanındaki ad, yoksa kaynak adı."""
    return kanonik_bilgi(lig, ad).get("db_ad") or ad


def lig_db_adlari(lig):
    """Takım Eşleme penceresi için: ligin veritabanı adları + diğer liglerin adları."""
    kendi = list(_lig_adaylari(lig))
    diger = sorted(a for a in _genel_dizin_al()["lig"] if a not in set(kendi))
    return kendi, diger


def elle_esle(lig, kaynak_ad, db_ad):
    """Kullanıcı eşlemesi. db_ad boş ise 'veritabanında yok' olarak işaretlenir."""
    db_ad = str(db_ad or "").strip()
    db_lig = ""
    if db_ad:
        db_lig = lig if db_ad in _lig_adaylari(lig) else _genel_dizin_al()["lig"].get(db_ad, "")
    db_kur()
    with _esleme_lock:
        conn = db_ac()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO team_alias VALUES (?,?,?,?,?,?,?)",
                (lig, kaynak_ad, db_ad, db_lig, "elle", 1.0, datetime.now().isoformat(timespec="seconds")),
            )
            conn.commit()
        finally:
            conn.close()
    _esleme_onbellek.pop((lig, kaynak_ad), None)


def eslemeleri_sifirla():
    """Otomatik eşlemeleri siler (elle girilenler kalır); aday önbelleklerini temizler."""
    global _genel_dizin
    db_kur()
    with _esleme_lock:
        conn = db_ac()
        try:
            conn.execute("DELETE FROM team_alias WHERE yontem <> 'elle'")
            conn.commit()
        finally:
            conn.close()
    _esleme_onbellek.clear()
    _lig_aday_onbellek.clear()
    _genel_dizin = None


def eslesme_raporu():
    """Fikstürdeki tüm takım adları ve veritabanı karşılıkları."""
    gorulen = set()
    rapor = []
    for mac in tum_fiksturler():
        lig = mac.get("league", "")
        for ad in (mac.get("home_team", ""), mac.get("away_team", "")):
            if not ad or (lig, ad) in gorulen:
                continue
            gorulen.add((lig, ad))
            b = kanonik_bilgi(lig, ad)
            rapor.append({"lig": lig, "kaynak_ad": ad, "kaynak": mac.get("_source", ""), **b})
    rapor.sort(key=lambda x: (x["lig"], x["kaynak_ad"]))
    return rapor


def espn_takimlar(lig, force=False):
    slug = ESPN_SLUG.get(lig)
    if not slug:
        return []
    data = acik_get(f"{ESPN}/{slug}/teams", f"espn_takimlar_{lig}", ttl=604800, force=force)
    try:
        return data["sports"][0]["leagues"][0]["teams"]
    except Exception:
        return []


def espn_takim_bul(lig, ad):
    if not normalize_ad(ad):
        return None
    takimlar = {}
    for item in espn_takimlar(lig):
        t = item.get("team") or {}
        for alan in ("displayName", "name", "shortDisplayName"):
            if t.get(alan):
                takimlar.setdefault(t[alan], t)
    if not takimlar:
        return None
    adaylar = list(takimlar)
    # Kaynak adı ESPN adına uymazsa veritabanı karşılığıyla da dene
    denenecek = [ad]
    db_ad = kanonik_bilgi(lig, ad).get("db_ad")
    if db_ad and db_ad != ad:
        denenecek.append(db_ad)
    for aday_ad in denenecek:
        bulunan, _, _ = ad_esle(aday_ad, adaylar)
        if bulunan:
            return takimlar[bulunan]
    return None


# Sözcük sınırlı desenler: "out" artık "without"/"about" içinde eşleşmez.
_AGIR_DESEN = re.compile(r"\b(suspend\w*|ban|banned|red card|ceza\w*|out)\b")
_ORTA_DESEN = re.compile(r"\b(doubt\w*|questionable|sakat\w*|injur\w*)\b")
_HAFIF_DESEN = re.compile(r"\b(day-to-day|gtd|risk\w*)\b")
_HABER_DESEN = re.compile(
    r"\b(injur\w*|suspen\w*|ban|banned|doubt\w*|ruled out|out for|sidelined|sakat\w*|ceza\w*|red card)\b"
)


def _durum_agirligi(durum):
    d = str(durum or "").lower()
    if _AGIR_DESEN.search(d):
        return 1.0
    if _ORTA_DESEN.search(d):
        return 0.65
    if _HAFIF_DESEN.search(d):
        return 0.4
    return 0.5


def lig_durumu(lig, force=False):
    yol = _cache_yolu(f"lig_durum_{lig}")
    if not force and yol.exists():
        try:
            paket = json.loads(yol.read_text(encoding="utf-8"))
            ts = datetime.fromisoformat(paket["_cached_at"])
            if (datetime.now(timezone.utc) - ts).total_seconds() < 21600:
                return paket["data"]
        except Exception:
            pass
    sonuc = {
        "league": lig, "teams": [], "players_by_team": {}, "news_by_team": {},
        "generic_news": [], "source": "ESPN", "note": "", "updated": bugun(),
    }
    slug = ESPN_SLUG.get(lig)
    if not slug:
        sonuc["note"] = "Bu lig için ESPN durum akışı yok"
        _cache_yaz(yol, sonuc)
        return sonuc
    takimlar = espn_takimlar(lig, force=force)
    injuries = acik_get(f"{ESPN}/{slug}/injuries", f"espn_injuries_{lig}", ttl=21600, force=force) or {}
    news = acik_get(f"{ESPN}/{slug}/news?limit=12", f"espn_news_{lig}", ttl=10800, force=force) or {}
    sonuc["teams"] = takimlar
    for a in injuries.get("injuries", []):
        tid = str((a.get("team") or {}).get("id") or "")
        if not tid:
            continue
        parcalar = [str(x.get("status") or x.get("type") or x.get("details") or "") for x in (a.get("injuries") or [])]
        if not parcalar and (a.get("status") or {}).get("type") in (None, "active"):
            continue
        aciklama = " ".join(parcalar) or (a.get("status") or {}).get("description", "Sakat")
        sonuc["players_by_team"].setdefault(tid, []).append({
            "name": a.get("displayName") or a.get("fullName") or "?",
            "status": aciklama, "weight": _durum_agirligi(aciklama),
        })
    genel = []
    for article in news.get("articles", []):
        baslik = article.get("headline", "")
        if not _HABER_DESEN.search(baslik.lower()):
            continue
        genel.append(baslik)
        for item in takimlar:
            t = item.get("team") or {}
            ad = t.get("displayName") or t.get("name") or ""
            kisa = t.get("shortDisplayName") or t.get("abbreviation") or ""
            eslesdi = (ad and ad.lower() in baslik.lower()) or (len(kisa) > 2 and kisa.lower() in baslik.lower())
            if eslesdi:
                sonuc["news_by_team"].setdefault(str(t.get("id", "")), []).append(baslik)
    sonuc["generic_news"] = genel[:5]
    _cache_yaz(yol, sonuc)
    return sonuc


def durumlari_sagla(ligler=None, force=False, max_workers=8):
    if ligler is None:
        ligler = [x["league"] for x in avrupa_ligleri() if x.get("league")]
    with ThreadPoolExecutor(max_workers=max_workers) as havuz:
        list(havuz.map(lambda lig: lig_durumu(lig, force=force), ligler))
    return True


def takim_durumu(lig, takim, force=False, roster=False):
    yol = _cache_yolu(f"durum_{lig}_{_slug(takim)}" + ("_roster" if roster else ""))
    if not force and yol.exists():
        try:
            paket = json.loads(yol.read_text(encoding="utf-8"))
            ts = datetime.fromisoformat(paket["_cached_at"])
            if (datetime.now(timezone.utc) - ts).total_seconds() < 21600:
                return paket["data"]
        except Exception:
            pass
    sonuc = {
        "team": takim, "team_id": "", "team_name": "", "logo": "",
        "players": [], "squad": [], "news": [],
        "risk": 0.0, "source": "ESPN", "note": "", "updated": bugun(),
    }
    ld = lig_durumu(lig, force=force)
    t = espn_takim_bul(lig, takim)
    if not t:
        sonuc["note"] = ld.get("note") or "ESPN takım eşleşmesi bulunamadı"
        _cache_yaz(yol, sonuc)
        return sonuc
    tid = str(t.get("id", ""))
    sonuc["team_id"] = tid
    sonuc["team_name"] = t.get("displayName") or t.get("name") or takim
    sonuc["logo"] = t.get("logo") or ((t.get("logos") or [{}])[0].get("href") or "")
    oyuncular = list(ld.get("players_by_team", {}).get(tid, []))
    if roster:
        slug = ESPN_SLUG.get(lig, "eng.1")
        kadro = acik_get(f"{ESPN}/{slug}/teams/{tid}/roster", f"espn_roster_{lig}_{tid}", ttl=21600, force=force) or {}
        var = {x["name"] for x in oyuncular}
        for a in kadro.get("athletes", []):
            durum = a.get("status") or {}
            inj = a.get("injuries") or []
            ad = a.get("displayName") or a.get("fullName") or ""
            if not ad:
                continue
            aciklama = " ".join(str(x.get("details") or x.get("type") or x.get("status") or "") for x in inj)
            aciklama = aciklama or durum.get("description") or durum.get("name") or "Sağlam"
            sonuc["squad"].append({
                "name": ad,
                "position": (a.get("position") or {}).get("abbreviation") or (a.get("position") or {}).get("name") or "",
                "age": a.get("age") or "",
                "status": aciklama,
                "weight": _durum_agirligi(aciklama) if inj else 0.0,
            })
            if ad in var or not inj:
                continue
            oyuncular.append({"name": ad, "status": aciklama, "weight": _durum_agirligi(aciklama)})
            var.add(ad)
    # Yalnız bu takımın adı geçen haberler riske sayılır. Eskiden takıma özel haber
    # yoksa ligin genel sakatlık haberi HER takıma yazılıp 0,25 risk veriyordu.
    haberler = list(ld.get("news_by_team", {}).get(tid, []))
    sonuc["players"] = oyuncular[:12]
    sonuc["news"] = haberler[:5]
    sonuc["league_news"] = [h for h in (ld.get("generic_news") or []) if h not in haberler][:2]
    sonuc["risk"] = round(min(4.0, sum(x["weight"] for x in sonuc["players"]) + 0.25 * len(haberler)), 2)
    _cache_yaz(yol, sonuc)
    return sonuc


def takim_sluglari(lig):
    dosya = TAKIM_DIR / f"{lig}_liste.json"
    fc = []
    if dosya.exists():
        try:
            fc = json.loads(dosya.read_text(encoding="utf-8"))
        except Exception:
            fc = []
    if not fc and kalan_kota() > 0:
        try:
            veri = api_get(f"/leagues/{lig}/teams/")
            fc = veri.get("teams", [])
            dosya.write_text(json.dumps(fc, ensure_ascii=False), encoding="utf-8")
        except Exception as exc:
            log.info("football-charts takım listesi %s alınamadı: %s", lig, exc)
            fc = []
    out = [dict(x) for x in fc]
    var = {normalize_ad(x.get("team", "")) for x in out}
    for item in espn_takimlar(lig):
        t = item.get("team") or {}
        ad = t.get("displayName") or t.get("name") or ""
        if ad and normalize_ad(ad) not in var:
            out.append({"team": ad, "slug": str(t.get("id", "")), "source": "ESPN"})
            var.add(normalize_ad(ad))
    return out


def takim_sezon_ozeti(lig, ad):
    """Puan durumu + bu sezonun maçlarından takım istatistikleri (ağdan yalnız
    önbellekli puan durumu okunur)."""
    hedef = kanonik_ad(lig, ad)
    sezon_ = _sezon_csv(date.today().isoformat())
    satirlar = [
        m for m in maclar(lig)
        if m.get("season") == sezon_ and hedef in (m.get("home_team"), m.get("away_team"))
    ]
    puan = {}
    try:
        tablo = puan_durumu(lig)
        bulunan, _, _ = ad_esle(ad, [s.get("team", "") for s in tablo])
        if not bulunan and hedef != ad:
            bulunan, _, _ = ad_esle(hedef, [s.get("team", "") for s in tablo])
        if bulunan:
            puan = next(s for s in tablo if s.get("team") == bulunan)
    except Exception as exc:
        log.warning("takım sezon özeti puan durumu %s/%s: %s", lig, ad, exc)
    if not satirlar and not puan:
        return {}
    g = b = m_ = ag = yg = cs = ust = 0
    form = []
    for m in satirlar:
        hg, aw = _sayi(m.get("home_goals")), _sayi(m.get("away_goals"))
        atilan, yenilen = (hg, aw) if m.get("home_team") == hedef else (aw, hg)
        ag += atilan
        yg += yenilen
        cs += int(yenilen == 0)
        ust += int(hg + aw >= 3)
        sonuc = "G" if atilan > yenilen else ("B" if atilan == yenilen else "M")
        g += sonuc == "G"
        b += sonuc == "B"
        m_ += sonuc == "M"
        form.append(sonuc)
    n = len(satirlar)

    def sec(anahtar, yerel):
        v = puan.get(anahtar)
        return v if v not in (None, "") else yerel

    return {
        "source": "Puan durumu + yerel" if puan else "Yerel",
        "ranking": {
            "position": sec("rank", "-"),
            "played": sec("played", n),
            "won": sec("won", g), "drawn": sec("drawn", b), "lost": sec("lost", m_),
            "goals_for": sec("goals_for", ag), "goals_against": sec("goals_against", yg),
            "points": sec("points", 3 * g + b),
            "last_5_form": "".join(form[-5:]) or "-",
            "clean_sheets": cs if n else "-",
            "over_25_percentage": round(100 * ust / n) if n else "-",
            "expected_points": "-", "luck_category": "-",
            "season_matches": n,
            "standings_source": puan.get("_source", ""),
        },
    }


def takim_detay(lig, slug, ad=None):
    dosya = TAKIM_DIR / f"{re.sub(r'[^A-Za-z0-9_-]', '_', lig)}_{re.sub(r'[^A-Za-z0-9_-]', '_', str(slug))}.json"
    if dosya.exists():
        try:
            kayitli = json.loads(dosya.read_text(encoding="utf-8"))
            # Eski sürüm ESPN'den yalnız tire dolu kayıt yazıyordu: onları yok say
            if kayitli.get("source") != "ESPN":
                return kayitli
        except Exception:
            pass
    detay = takim_sezon_ozeti(lig, ad or str(slug))
    if detay:
        return detay
    if kalan_kota() > 0:
        try:
            veri = api_get(f"/leagues/{lig}/teams/{slug}/")
            dosya.write_text(json.dumps(veri, ensure_ascii=False), encoding="utf-8")
            return veri
        except Exception as exc:
            log.info("football-charts takım detayı %s/%s alınamadı: %s", lig, slug, exc)
    return {}


def takim_gecmis(lig, ad, limit=12):
    hedef = kanonik_ad(lig, ad)
    if not hedef:
        return {}
    satirlar = [m for m in maclar(lig) if hedef in (m.get("home_team"), m.get("away_team"))]
    bulunan = []
    for mac in satirlar:
        ev = mac.get("home_team", "")
        dep = mac.get("away_team", "")
        if hedef not in (ev, dep):
            continue
        ev_gol = _sayi(mac.get("home_goals"))
        dep_gol = _sayi(mac.get("away_goals"))
        if ev == hedef:
            gol, yenilen = ev_gol, dep_gol
        else:
            gol, yenilen = dep_gol, ev_gol
        sonuc = "G" if gol > yenilen else ("B" if gol == yenilen else "M")
        bulunan.append({
            "tarih": mac.get("match_date", ""),
            "rakip": mac.get("away_team", "") if ev == hedef else mac.get("home_team", ""),
            "skor": f"{ev_gol}-{dep_gol}" if ev == hedef else f"{dep_gol}-{ev_gol}",
            "sonuc": sonuc,
            "gol": gol,
            "yenilen": yenilen,
        })
    bulunan.sort(key=lambda x: x["tarih"], reverse=True)
    secilen = bulunan[:limit]
    return {
        "oynanan": len(bulunan),
        "galibiyet": sum(1 for x in secilen if x["sonuc"] == "G"),
        "beraberlik": sum(1 for x in secilen if x["sonuc"] == "B"),
        "maglubiyet": sum(1 for x in secilen if x["sonuc"] == "M"),
        "gol": sum(x["gol"] for x in secilen),
        "yenilen": sum(x["yenilen"] for x in secilen),
        "form": "".join(x["sonuc"] for x in reversed(secilen)),
        "son_maclar": secilen,
    }


def _tsd_takim_bul(ad, force=False):
    arama = acik_get(
        f"{TSD}/searchteams.php?t={urllib.parse.quote(ad)}",
        f"tsd_arama_{_slug(ad)}", ttl=604800, force=force,
    ) or {}
    hedef = normalize_ad(ad)
    en_iyi = None
    en_yuksek = 0.0
    for item in arama.get("teams") or []:
        aday = normalize_ad(item.get("strTeam") or "")
        if aday == hedef:
            return item
        oran = difflib.SequenceMatcher(None, hedef, aday).ratio()
        if oran > en_yuksek:
            en_yuksek, en_iyi = oran, item
    return en_iyi if en_yuksek >= 0.62 else None


def wiki_ozet(ad, force=False, diller=("tr", "en")):
    hedef = normalize_ad(ad)
    for dil in diller:
        arama = f"{ad} futbol kulübü" if dil == "tr" else f"{ad} football club"
        paket = acik_get(
            f"https://{dil}.wikipedia.org/w/api.php?" + urllib.parse.urlencode({
                "action": "query", "list": "search", "srsearch": arama,
                "srlimit": "6", "format": "json", "formatversion": "2",
            }),
            f"wiki_ozet_ara_{dil}_{_slug(ad)}", ttl=604800, force=force,
        ) or {}
        en_iyi, en_skor = "", -1.0
        for x in (paket.get("query") or {}).get("search", []):
            baslik = x.get("title") or ""
            dusuk = baslik.lower()
            aday = normalize_ad(baslik)
            skor = difflib.SequenceMatcher(None, hedef, aday).ratio()
            if hedef and (hedef in aday or aday in hedef):
                skor += 0.2
            if any(k in dusuk for k in ("futbol", "football", "club", "kulüp", "spor")):
                skor += 0.15
            if re.search(r"\b(19|20)\d{2}\b", dusuk) or "sezon" in dusuk or "season" in dusuk:
                skor -= 0.5
            if any(k in dusuk for k in ("basketbol", "basketball", "u21", "u19", "akademi", "academy", "tarihi", "history")):
                skor -= 0.4
            if skor > en_skor:
                en_skor, en_iyi = skor, baslik
        if not en_iyi or en_skor < 0.35:
            continue
        detay = acik_get(
            f"https://{dil}.wikipedia.org/w/api.php?" + urllib.parse.urlencode({
                "action": "query", "titles": en_iyi, "prop": "extracts",
                "exintro": "1", "explaintext": "1",
                "format": "json", "formatversion": "2",
            }),
            f"wiki_ozet_{dil}_{_slug(en_iyi)}", ttl=604800, force=force,
        ) or {}
        sayfalar = (detay.get("query") or {}).get("pages") or []
        if not sayfalar:
            continue
        sayfa = sayfalar[0]
        ozet = re.sub(r"\s+", " ", sayfa.get("extract") or "").strip()
        if not ozet:
            continue
        return {
            "title": sayfa.get("title") or en_iyi,
            "summary": ozet[:1200],
            "lang": dil,
            "url": f"https://{dil}.wikipedia.org/wiki/{urllib.parse.quote(en_iyi.replace(' ', '_'))}",
            "source": "Wikipedia",
        }
    return {}


def takim_bilgi(lig, ad, force=False):
    sonuc = {
        "team": ad, "league": lig, "updated": bugun(),
        "espn": {}, "tsd": {}, "local": {}, "wiki": {},
        "standings": None, "links": {},
    }
    try:
        sonuc["espn"] = takim_durumu(lig, ad, force=force, roster=True)
    except Exception as exc:
        sonuc["espn"] = {"note": str(exc)}
    try:
        adaylar = [ad]
        espn_ad = (sonuc.get("espn") or {}).get("team_name")
        if espn_ad and normalize_ad(espn_ad) != normalize_ad(ad):
            adaylar.append(espn_ad)
        tsd = None
        for aday in adaylar:
            tsd = _tsd_takim_bul(aday, force=force)
            if tsd:
                break
        if tsd:
            tid = str(tsd.get("idTeam") or "")
            detay = acik_get(
                f"{TSD}/lookupteam.php?id={tid}", f"tsd_takim_{tid}",
                ttl=604800, force=force,
            ) or {}
            oyuncular = acik_get(
                f"{TSD}/lookup_all_players.php?id={tid}", f"tsd_oyuncular_{tid}",
                ttl=604800, force=force,
            ) or {}
            t = ((detay.get("teams") or [{}])[0]) or tsd
            aciklama = t.get("strDescriptionTR") or t.get("strDescriptionEN") or ""
            sonuc["tsd"] = {
                "id": tid,
                "name": t.get("strTeam") or ad,
                "league": t.get("strLeague") or "",
                "country": t.get("strCountry") or "",
                "stadium": t.get("strStadium") or "",
                "formed": t.get("intFormedYear") or "",
                "website": t.get("strWebsite") or "",
                "logo": t.get("strTeamBadge") or t.get("strTeamLogo") or "",
                "description": re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", aciklama)).strip()[:900],
                "players": [
                    {"name": x.get("strPlayer") or "", "position": x.get("strPosition") or ""}
                    for x in (oyuncular.get("player") or [])[:18]
                ],
                "source": "TheSportsDB",
            }
    except Exception as exc:
        sonuc["tsd"] = {"note": str(exc)}
    try:
        sonuc["local"] = takim_gecmis(lig, ad)
    except Exception as exc:
        sonuc["local"] = {"note": str(exc)}
    try:
        diller = ("tr", "en") if str(lig).startswith("turkey") else ("en", "tr")
        sonuc["wiki"] = wiki_ozet(ad, force=force, diller=diller)
    except Exception as exc:
        sonuc["wiki"] = {"note": str(exc)}
    try:
        puan = puan_durumu(lig)
        bulunan, _, _ = ad_esle(ad, [s.get("team", "") for s in puan])
        if bulunan:
            sonuc["standings"] = next(s for s in puan if s.get("team") == bulunan)
    except Exception:
        pass
    soru = urllib.parse.quote(ad)
    sonuc["logo"] = (sonuc.get("espn") or {}).get("logo") or (sonuc.get("tsd") or {}).get("logo") or ""
    sonuc["links"] = {
        "Wikipedia": f"https://tr.wikipedia.org/w/index.php?search={soru}",
        **dict(transfermarkt_linkleri(lig, ad)),
        **KAYNAK_LINK,
    }
    return sonuc
