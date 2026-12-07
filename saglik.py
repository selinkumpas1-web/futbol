"""Kaynak sağlığı: her dış isteğin sonucu, süresi ve hatası kaydedilir.

Kayıtlar önce bellekte birikir (8 thread aynı anda istek atarken her istekte
veritabanına yazmak kilitlenmeye yol açar), `bosalt()` ile toplu yazılır.
Önbellekten dönen yanıtlar yalnız bellekte sayılır.
"""
import atexit
import re
import sqlite3
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta
from urllib.parse import urlparse

db_yolu = None            # veri.py atar: lambda: DB_PATH
_kilit = threading.Lock()
_tampon = []
_onbellek = defaultdict(int)   # kaynak -> bu oturumda önbellekten dönen yanıt
_yedek = defaultdict(int)      # kaynak -> hata sonrası eski önbellek kullanıldı
_hazir = set()
_son_temizlik = [0.0]
SAKLAMA_GUN = 14

KAYNAKLAR = [  # (anahtar, ekranda görünen ad, açıklama)
    ("espn", "ESPN", "oranlar, canlı skor, sezon sonuçları, haberler, kadro"),
    ("openligadb", "OpenLigaDB", "Almanya ligleri: fikstür ve sonuçlar"),
    ("openfootball", "OpenFootball", "büyük ligler: sezon fikstürü"),
    ("thesportsdb", "TheSportsDB", "fikstür yedeği, kulüp bilgisi"),
    ("wikipedia", "Wikipedia", "puan durumu yedeği, kulüp özeti"),
    ("football-charts", "football-charts", "fikstür ve takım istatistiği (günlük kota)"),
    ("zenodo", "Zenodo", "geçmiş maç arşivi (CSV)"),
]
AD = {k: a for k, a, _ in KAYNAKLAR}

_ATLA = {"api", "v1", "v2", "json", "123", "w", "apis", "site", "sports", "soccer", "master",
         "records", "files", "openfootball", "football.json"}

DDL = """
CREATE TABLE IF NOT EXISTS kaynak_kayit (
  zaman TEXT, kaynak TEXT, uc TEXT, ad TEXT, sonuc TEXT, kod INTEGER,
  sure_ms INTEGER, boyut INTEGER, hata TEXT);
CREATE INDEX IF NOT EXISTS idx_kaynak_zaman ON kaynak_kayit(zaman);
"""


def kaynak_bul(url):
    h = (urlparse(url).hostname or "").lower()
    if "espn" in h:
        return "espn"
    if "openligadb" in h:
        return "openligadb"
    if "githubusercontent" in h or "github" in h:
        return "openfootball"
    if "thesportsdb" in h:
        return "thesportsdb"
    if "wikipedia" in h:
        return "wikipedia"
    if "football-charts" in h:
        return "football-charts"
    if "zenodo" in h:
        return "zenodo"
    return h or "?"


def uc_nokta(url):
    """İsteğin türü: '.../eng.1/scoreboard?dates=..' -> 'scoreboard'."""
    u = urlparse(url)
    parcalar = [p for p in u.path.split("/") if p]
    if "espn" in (u.hostname or ""):
        return parcalar[-1] if parcalar else "?"
    if "wikipedia" in (u.hostname or ""):
        m = re.search(r"(?:^|&)(list|prop|action)=([a-z]+)", u.query)
        return f"api ({m.group(2)})" if m else "api"
    for p in parcalar:
        if p.lower() in _ATLA or re.fullmatch(r"[\d.]+|[a-z]{2,3}\.\d", p.lower()):
            continue
        return p
    return parcalar[-1] if parcalar else "?"


def hata_kodu(exc):
    return getattr(exc, "code", None) if isinstance(getattr(exc, "code", None), int) else None


def kaydet(url, ad, sonuc, sure, boyut=0, exc=None):
    """sonuc: 'ok' | 'hata'. sure saniye."""
    satir = (datetime.now().isoformat(timespec="seconds"), kaynak_bul(url), uc_nokta(url), ad or "",
             sonuc, hata_kodu(exc), int(sure * 1000), int(boyut or 0),
             (f"{type(exc).__name__}: {exc}"[:300] if exc else None))
    with _kilit:
        _tampon.append(satir)
        dolu = len(_tampon) >= 40
    if dolu:
        bosalt()


def onbellek_say(url):
    _onbellek[kaynak_bul(url)] += 1


def yedek_say(url):
    _yedek[kaynak_bul(url)] += 1


def _baglan():
    yol = db_yolu() if callable(db_yolu) else db_yolu
    conn = sqlite3.connect(yol, timeout=15)
    conn.row_factory = sqlite3.Row
    if str(yol) not in _hazir:
        conn.executescript(DDL)
        _hazir.add(str(yol))
    return conn


def bosalt():
    with _kilit:
        satirlar = _tampon[:]
        _tampon.clear()
    if not satirlar or db_yolu is None:
        return 0
    try:
        conn = _baglan()
        try:
            conn.executemany("INSERT INTO kaynak_kayit VALUES (?,?,?,?,?,?,?,?,?)", satirlar)
            if time.time() - _son_temizlik[0] > 3600:
                sinir = (datetime.now() - timedelta(days=SAKLAMA_GUN)).isoformat(timespec="seconds")
                conn.execute("DELETE FROM kaynak_kayit WHERE zaman < ?", (sinir,))
                _son_temizlik[0] = time.time()
            conn.commit()
        finally:
            conn.close()
    except Exception:
        with _kilit:  # yazılamadıysa kaybetme, sonra tekrar denenir
            _tampon[:0] = satirlar
        return 0
    return len(satirlar)


def _kalici(kod):
    """400/404: o lig/uç nokta kaynakta yok demek; geçici arıza sayılmaz."""
    return kod in (400, 404, 410)


def durum_etiketi(n, basari, son_ok):
    if n == 0:
        return "Kullanılmadı", "bos"
    if basari >= 0.9:
        return "Sağlıklı", "iyi"
    if basari >= 0.5 or son_ok:
        return "Sorunlu", "orta"
    return "Çalışmıyor", "kotu"


def ozet(saat=24):
    """Kaynak başına son `saat` saatin özeti + desteklenmeyen uç noktalar."""
    bosalt()
    sinir = (datetime.now() - timedelta(hours=saat)).isoformat(timespec="seconds")
    try:
        conn = _baglan()
    except Exception:
        return {"kaynaklar": [], "desteksiz": [], "son_hatalar": []}
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM kaynak_kayit WHERE zaman >= ? ORDER BY zaman", (sinir,))]
        son_ok_tum = {r[0]: r[1] for r in conn.execute(
            "SELECT kaynak, MAX(zaman) FROM kaynak_kayit WHERE sonuc='ok' GROUP BY kaynak")}
    finally:
        conn.close()
    grup = defaultdict(list)
    for r in rows:
        grup[r["kaynak"]].append(r)
    kaynaklar = []
    for anahtar, ad, aciklama in KAYNAKLAR:
        liste = grup.get(anahtar, [])
        sayilan = [r for r in liste if not (r["sonuc"] == "hata" and _kalici(r["kod"]))]
        ok = [r for r in sayilan if r["sonuc"] == "ok"]
        hatalar = [r for r in sayilan if r["sonuc"] == "hata"]
        n = len(sayilan)
        basari = len(ok) / n if n else 0.0
        son_ok = son_ok_tum.get(anahtar)
        etiket, sinif = durum_etiketi(n, basari, bool(ok))
        sureler = sorted(r["sure_ms"] for r in ok)
        kaynaklar.append({
            "anahtar": anahtar, "ad": ad, "aciklama": aciklama, "durum": etiket, "sinif": sinif,
            "istek": n, "basari": basari, "hata": len(hatalar),
            "desteksiz": sum(1 for r in liste if r["sonuc"] == "hata" and _kalici(r["kod"])),
            "ort_ms": int(sum(sureler) / len(sureler)) if sureler else None,
            "yavas_ms": sureler[int(len(sureler) * 0.9)] if sureler else None,
            "son_ok": son_ok, "son_hata": hatalar[-1]["hata"] if hatalar else None,
            "son_hata_zaman": hatalar[-1]["zaman"] if hatalar else None,
            "onbellek": _onbellek.get(anahtar, 0), "yedek": _yedek.get(anahtar, 0),
            "veri_kb": sum(r["boyut"] for r in ok) // 1024,
        })
    desteksiz = defaultdict(lambda: {"n": 0, "kod": None, "ornek": ""})
    for r in rows:
        if r["sonuc"] == "hata" and _kalici(r["kod"]):
            d = desteksiz[(r["kaynak"], r["uc"])]
            d["n"] += 1
            d["kod"] = r["kod"]
            d["ornek"] = r["ad"]
    son_hatalar = [r for r in rows if r["sonuc"] == "hata" and not _kalici(r["kod"])][-15:][::-1]
    return {
        "kaynaklar": kaynaklar,
        "desteksiz": sorted(({"kaynak": AD.get(k, k), "uc": u, **v} for (k, u), v in desteksiz.items()),
                            key=lambda x: -x["n"]),
        "son_hatalar": son_hatalar,
        "toplam": len(rows),
    }


atexit.register(bosalt)
