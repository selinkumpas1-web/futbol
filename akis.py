"""Aşama 3 — canlı bilgi akışı.

Zamanlayıcının çağırdığı işler ve bunların ürettiği "olaylar":
  * fikstur_degisimleri : oran hareketi, başlama saati değişikliği, erteleme/iptal
  * canli_tara          : maç başladı, gol, maç bitti (+ sonucu hemen canli_sonuc'a yazar)
  * durum_tara          : sakat/cezalı listesi farkı (ESPN verirse) ve takım haberleri
  * tahmin_kaydet       : maç başlamadan önceki son tahmini saklar (model / piyasa /
                          birleşik / sakat düzeltmesiz ayrı ayrı)
  * karne_degerlendir   : biten maçlarda tahminleri gerçek sonuçla karşılaştırır
Tüm kayıtlar veri.db içinde; olaylar ekranda "Son Gelişmeler" sekmesinde listelenir.
"""
import json
import math
import threading
from datetime import date, datetime, timedelta, timezone

import model
import veri

log = veri.log
_kilit = threading.Lock()

ORAN_OLAY_ESIK = 0.05     # 1X2'den biri en az 5 puan oynarsa olay
ORAN_GUCLU_ESIK = 0.10    # 10 puan ve üstü "önemli"
ORAN_KAYIT_ESIK = 0.01    # oran geçmişine yazma eşiği
ERTELEME = ("postpon", "cancel", "suspend", "abandon", "ertelen", "iptal")

DDL = """
CREATE TABLE IF NOT EXISTS olaylar (
  id INTEGER PRIMARY KEY AUTOINCREMENT, zaman TEXT, tur TEXT, lig TEXT, mac TEXT,
  baslik TEXT, detay TEXT, onem INTEGER, okundu INTEGER DEFAULT 0, tekil TEXT UNIQUE);
CREATE INDEX IF NOT EXISTS idx_olay_zaman ON olaylar(zaman);
CREATE TABLE IF NOT EXISTS oran_gecmis (
  anahtar TEXT, zaman TEXT, p_ev REAL, p_ber REAL, p_dep REAL, cizgi REAL, p_ust REAL,
  PRIMARY KEY (anahtar, zaman));
CREATE TABLE IF NOT EXISTS mac_durum (
  anahtar TEXT PRIMARY KEY, lig TEXT, mac TEXT, kickoff TEXT, durum TEXT,
  durum_kod TEXT, skor TEXT, zaman TEXT);
CREATE TABLE IF NOT EXISTS durum_anlik (
  lig TEXT, takim TEXT, oyuncu TEXT, durum TEXT, zaman TEXT,
  PRIMARY KEY (lig, takim, oyuncu));
CREATE TABLE IF NOT EXISTS tahmin_kayit (
  anahtar TEXT PRIMARY KEY, lig TEXT, mac_tarihi TEXT, kickoff TEXT, ev TEXT, dep TEXT,
  ev_db TEXT, dep_db TEXT, guncelleme TEXT, kayit_sayisi INTEGER,
  m_ev REAL, m_ber REAL, m_dep REAL,
  p_ev REAL, p_ber REAL, p_dep REAL,
  b_ev REAL, b_ber REAL, b_dep REAL,
  h_ev REAL, h_ber REAL, h_dep REAL,
  ust25 REAL, kg REAL, risk REAL, guven INTEGER,
  sonuc_ev INTEGER, sonuc_dep INTEGER, degerlendirme TEXT);
"""


_hazir = set()


def kur():
    veri.db_kur()
    if str(veri.DB_PATH) in _hazir:
        return
    with _kilit:
        _hazir.add(str(veri.DB_PATH))
        conn = veri.db_ac()
        try:
            conn.executescript(DDL)
            # gecersiz: 1 = tahmin maç oynandıktan sonra güncellenmiş (saatsiz/yanlış
            # tarihli fikstür), 2 = sonuç kaynağı yok; ikisi de karneye girmez
            if "gecersiz" not in {r[1] for r in conn.execute("PRAGMA table_info(tahmin_kayit)")}:
                conn.execute("ALTER TABLE tahmin_kayit ADD COLUMN gecersiz INTEGER DEFAULT 0")
            conn.commit()
        finally:
            conn.close()


def _simdi():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def _kickoff(m):
    """Maçın başlama anı (UTC, aware). kickoff_utc yoksa yerel tarih+saat."""
    k = str(m.get("kickoff_utc") or "")
    if k and "T" in k:
        try:
            return datetime.fromisoformat(k.replace("Z", "+00:00")).astimezone(timezone.utc)
        except ValueError:
            pass
    md, saat = str(m.get("match_date") or "")[:10], str(m.get("time") or "")[:5]
    try:
        yerel = datetime.fromisoformat(f"{md}T{saat or '12:00'}")
        return yerel.astimezone().astimezone(timezone.utc)
    except ValueError:
        return None


def _yerel_saat(dt):
    return dt.astimezone().strftime("%d.%m %H:%M") if dt else "-"


def etiket(m):
    return f"{m.get('home_team', '')} - {m.get('away_team', '')}"


def mac_anahtari(m):
    lig = m.get("league", "")
    return "|".join((lig, veri.kanonik_ad(lig, m.get("home_team", "")),
                     veri.kanonik_ad(lig, m.get("away_team", "")), str(m.get("match_date", ""))[:10]))


def olay_ekle(conn, tur, baslik, detay="", lig="", mac="", onem=1, tekil=None, okundu=0):
    """Aynı 'tekil' anahtarlı olay ikinci kez yazılmaz. Dönüş: yazıldı mı."""
    cur = conn.execute(
        "INSERT OR IGNORE INTO olaylar (zaman, tur, lig, mac, baslik, detay, onem, okundu, tekil)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (datetime.now().isoformat(timespec="seconds"), tur, lig, mac, baslik, detay, onem, okundu,
         tekil or f"{tur}:{lig}:{mac}:{baslik}"),
    )
    if cur.rowcount:
        log.info("olay [%s] %s — %s", tur, baslik, detay)
    return bool(cur.rowcount)


def _yuzde(v):
    return f"%{v * 100:.0f}"


# --- 1) Fikstür değişimleri: oran, saat, erteleme ---------------------------
def fikstur_degisimleri(maclar=None):
    kur()
    maclar = maclar if maclar is not None else veri.tum_fiksturler()
    simdi = _simdi()
    yeni = 0
    with _kilit:
        conn = veri.db_ac()
        try:
            for m in maclar:
                ko = _kickoff(m)
                if not ko or ko < simdi - timedelta(hours=3) or ko > simdi + timedelta(days=14):
                    continue
                lig = m.get("league", "")
                eid = str(m.get("event_id") or "")
                anahtar = f"e:{eid}" if eid else mac_anahtari(m)
                et = etiket(m)
                # Oran hareketi
                p = model.piyasa_olasilik(m) if (m.get("odds") or {}).get("moneyline") else None
                if p:
                    son = conn.execute(
                        "SELECT p_ev, p_ber, p_dep, zaman FROM oran_gecmis WHERE anahtar=? ORDER BY zaman DESC LIMIT 1",
                        (anahtar,),
                    ).fetchone()
                    simdi_s = datetime.now().isoformat(timespec="seconds")
                    satir = (anahtar, simdi_s, p["home"], p["draw"], p["away"],
                             p.get("market_line"), p.get("market_over_line"))
                    if not son:
                        conn.execute("INSERT OR IGNORE INTO oran_gecmis VALUES (?,?,?,?,?,?,?)", satir)
                    else:
                        fark = max(abs(p["home"] - son[0]), abs(p["draw"] - son[1]), abs(p["away"] - son[2]))
                        if fark >= ORAN_KAYIT_ESIK:
                            conn.execute("INSERT OR IGNORE INTO oran_gecmis VALUES (?,?,?,?,?,?,?)", satir)
                        if fark >= ORAN_OLAY_ESIK and ko > simdi:
                            detay = (f"1 {_yuzde(son[0])}→{_yuzde(p['home'])} · X {_yuzde(son[1])}→{_yuzde(p['draw'])}"
                                     f" · 2 {_yuzde(son[2])}→{_yuzde(p['away'])} (son kayıt {son[3][11:16]})")
                            yeni += olay_ekle(conn, "oran", f"{et}: oran hareketi", detay, lig, et,
                                              3 if fark >= ORAN_GUCLU_ESIK else 2,
                                              tekil=f"oran:{anahtar}:{simdi_s}")
                # Saat / durum
                durum = str(m.get("status") or "")
                ko_s = _iso(ko)
                eski = conn.execute("SELECT kickoff, durum FROM mac_durum WHERE anahtar=?", (anahtar,)).fetchone()
                if eski is None:
                    conn.execute(
                        "INSERT INTO mac_durum (anahtar, lig, mac, kickoff, durum, zaman) VALUES (?,?,?,?,?,?)",
                        (anahtar, lig, et, ko_s, durum, datetime.now().isoformat(timespec="seconds")),
                    )
                    continue
                if eski[0] and eski[0] != ko_s and eid:
                    onceki = datetime.fromisoformat(eski[0].replace("Z", "+00:00"))
                    if abs((onceki - ko).total_seconds()) >= 30 * 60:
                        yeni += olay_ekle(conn, "saat", f"{et}: başlama saati değişti",
                                          f"{_yerel_saat(onceki)} → {_yerel_saat(ko)}", lig, et, 2,
                                          tekil=f"saat:{anahtar}:{ko_s}")
                if durum != (eski[1] or "") and any(k in durum.lower() for k in ERTELEME):
                    yeni += olay_ekle(conn, "erteleme", f"{et}: {durum}", f"Planlanan: {_yerel_saat(ko)}",
                                      lig, et, 3, tekil=f"erteleme:{anahtar}:{durum}")
                conn.execute("UPDATE mac_durum SET kickoff=?, durum=?, zaman=? WHERE anahtar=?",
                             (ko_s, durum, datetime.now().isoformat(timespec="seconds"), anahtar))
            conn.commit()
        finally:
            conn.close()
    return yeni


# --- 2) Canlı maçlar ---------------------------------------------------------
def canli_ligler(maclar=None, once=timedelta(minutes=20), sonra=timedelta(hours=2, minutes=45)):
    """Şu an oynanıyor olabilecek maçı olan ligler."""
    maclar = maclar if maclar is not None else veri.tum_fiksturler()
    simdi = _simdi()
    out = set()
    for m in maclar:
        ko = _kickoff(m)
        if ko and ko - once <= simdi <= ko + sonra and m.get("league") in veri.ESPN_SLUG:
            out.add(m["league"])
    return sorted(out)


def canli_tara(ligler):
    """ESPN günlük maç listesinden başladı/gol/bitti olayları. Biten maçı hemen
    canli_sonuc'a yazar. Dönüş: (olay sayısı, yazılan sonuç sayısı)."""
    if not ligler:
        return 0, 0
    kur()
    simdi = _simdi()
    gunler = {simdi.strftime("%Y%m%d")}
    if simdi.hour < 4:
        gunler.add((simdi - timedelta(days=1)).strftime("%Y%m%d"))
    olay = sonuc = 0
    for lig in ligler:
        olaylar_ = []
        for g in gunler:
            olaylar_.extend(veri._espn_olaylar(lig, g, ttl=45))
        with _kilit:
            conn = veri.db_ac()
            try:
                for e in olaylar_:
                    ev, dep = e["home"].get("name", ""), e["away"].get("name", "")
                    if not ev or not dep:
                        continue
                    anahtar, et = f"e:{e['id']}", f"{ev} - {dep}"
                    hs, as_ = veri._tam_sayi(e["home"].get("score")), veri._tam_sayi(e["away"].get("score"))
                    skor = f"{hs}-{as_}" if hs is not None and as_ is not None else ""
                    kod = "post" if e.get("completed") else (e.get("state") or "pre")
                    eski = conn.execute("SELECT durum_kod, skor FROM mac_durum WHERE anahtar=?", (anahtar,)).fetchone()
                    eski_kod, eski_skor = (eski[0], eski[1]) if eski else ("", "")
                    if kod == "in" and eski_kod not in ("in", "post"):
                        olay += olay_ekle(conn, "basladi", f"{et}: maç başladı", "", lig, et, 1,
                                          tekil=f"basladi:{anahtar}")
                    if kod == "in" and skor and eski_skor and skor != eski_skor:
                        olay += olay_ekle(conn, "gol", f"{et}: {skor}", f"önceki skor {eski_skor}", lig, et, 2,
                                          tekil=f"gol:{anahtar}:{skor}")
                    if kod == "post" and eski_kod != "post" and skor:
                        olay += olay_ekle(conn, "bitti", f"{et}: maç bitti {skor}", "", lig, et, 2,
                                          tekil=f"bitti:{anahtar}")
                        md = str(e["date"])[:10]
                        conn.execute(
                            "INSERT OR REPLACE INTO canli_sonuc VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (lig, "ESPN", e["id"], veri._sezon_csv(md), md, str(e["date"])[11:16], e["date"],
                             ev, dep, hs, as_, veri._tam_sayi(e["home"].get("ht")),
                             veri._tam_sayi(e["away"].get("ht")), datetime.now().isoformat(timespec="seconds")),
                        )
                        sonuc += 1
                    conn.execute(
                        "INSERT INTO mac_durum (anahtar, lig, mac, kickoff, durum, durum_kod, skor, zaman)"
                        " VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(anahtar) DO UPDATE SET"
                        " durum_kod=excluded.durum_kod, skor=excluded.skor, durum=excluded.durum, zaman=excluded.zaman",
                        (anahtar, lig, et, e["date"], e.get("status", ""), kod, skor,
                         datetime.now().isoformat(timespec="seconds")),
                    )
                conn.commit()
            finally:
                conn.close()
    if sonuc:
        log.info("canlı tarama: %d maç sonucu yazıldı", sonuc)
    return olay, sonuc


# --- 3) Sakat / haber --------------------------------------------------------
def durum_tara(ligler):
    """lig_durumu'nu tazeler, önceki anlık görüntüyle farkı olay yapar. İlk
    taramada mevcut liste ve haberler sessizce (okunmuş) kaydedilir."""
    kur()
    yeni = 0
    for lig in ligler:
        try:
            ld = veri.lig_durumu(lig, force=True)
        except Exception as exc:
            log.warning("durum taraması %s: %s", lig, exc)
            continue
        adlar = {str((t.get("team") or {}).get("id", "")): (t.get("team") or {}).get("displayName", "")
                 for t in ld.get("teams") or []}
        with _kilit:
            conn = veri.db_ac()
            try:
                ilk = conn.execute(
                    "SELECT COUNT(*) FROM durum_anlik WHERE lig=? AND oyuncu='__ilk__'", (lig,)
                ).fetchone()[0] == 0
                onceki = {(r[0], r[1]): r[2] for r in conn.execute(
                    "SELECT takim, oyuncu, durum FROM durum_anlik WHERE lig=? AND oyuncu<>'__ilk__'", (lig,))}
                simdiki = {}
                for tid, liste in (ld.get("players_by_team") or {}).items():
                    for o in liste:
                        simdiki[(adlar.get(tid, tid), o.get("name", "?"))] = o.get("status", "")
                for (takim, oyuncu), durum in simdiki.items():
                    if (takim, oyuncu) not in onceki:
                        yeni += olay_ekle(conn, "sakat", f"{takim}: {oyuncu} — {durum}", "yeni sakat/cezalı kaydı",
                                          lig, takim, 3, tekil=f"sakat:{lig}:{takim}:{oyuncu}:{durum}",
                                          okundu=int(ilk))
                for (takim, oyuncu), durum in onceki.items():
                    if (takim, oyuncu) not in simdiki:
                        yeni += olay_ekle(conn, "dondu", f"{takim}: {oyuncu} listeden çıktı", f"önceki: {durum}",
                                          lig, takim, 1, tekil=f"dondu:{lig}:{takim}:{oyuncu}:{datetime.now():%Y%m%d}")
                conn.execute("DELETE FROM durum_anlik WHERE lig=?", (lig,))
                zaman = datetime.now().isoformat(timespec="seconds")
                conn.executemany("INSERT INTO durum_anlik VALUES (?,?,?,?,?)",
                                 [(lig, t, o, d, zaman) for (t, o), d in simdiki.items()]
                                 + [(lig, "", "__ilk__", "", zaman)])
                haberler = list(ld.get("generic_news") or [])
                for liste in (ld.get("news_by_team") or {}).values():
                    haberler.extend(liste)
                for h in dict.fromkeys(haberler):
                    yeni += olay_ekle(conn, "haber", h, "ESPN sakatlık/ceza haberi", lig, "", 1,
                                      tekil=f"haber:{lig}:{h}", okundu=int(ilk))
                conn.commit()
            finally:
                conn.close()
    return yeni


# --- 4) Tahmin kaydı ve karne ------------------------------------------------
def _uc(d):
    d = d or {}
    return (d.get("home"), d.get("draw"), d.get("away")) if d else (None, None, None)


def tahmin_kaydet(itemler):
    """Başlamamış maçların son tahminini saklar (maç başlayınca donar)."""
    kur()
    simdi = _simdi()
    n = 0
    with _kilit:
        conn = veri.db_ac()
        try:
            for it in itemler:
                m = it["mac"]
                ko = _kickoff(m)
                if not ko or ko <= simdi:
                    continue
                # Saatsiz/yanlış tarihli fikstür: maç aslında oynanmışsa tahmin kaydedilmez
                if oynanmis_mi(conn, m.get("league", ""), it.get("ev_db", ""), it.get("dep_db", ""),
                               str(m.get("match_date", ""))[:10]):
                    continue
                anahtar = "|".join((m.get("league", ""), it.get("ev_db", ""), it.get("dep_db", ""),
                                    str(m.get("match_date", ""))[:10]))
                f = it["final"]
                deger = (
                    anahtar, m.get("league", ""), str(m.get("match_date", ""))[:10], _iso(ko),
                    m.get("home_team", ""), m.get("away_team", ""), it.get("ev_db", ""), it.get("dep_db", ""),
                    datetime.now().isoformat(timespec="seconds"),
                    *_uc(it.get("yerel")), *_uc(it.get("piyasa")), *_uc(f), *_uc(it.get("final_ham") or f),
                    f.get("over_2.5"), f.get("btts_yes"), it.get("risk", 0.0), it.get("guven", 0),
                )
                conn.execute(
                    "INSERT INTO tahmin_kayit (anahtar, lig, mac_tarihi, kickoff, ev, dep, ev_db, dep_db, guncelleme,"
                    " kayit_sayisi, m_ev, m_ber, m_dep, p_ev, p_ber, p_dep, b_ev, b_ber, b_dep, h_ev, h_ber, h_dep,"
                    " ust25, kg, risk, guven) VALUES (?,?,?,?,?,?,?,?,?,1,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(anahtar) DO UPDATE SET kickoff=excluded.kickoff, guncelleme=excluded.guncelleme,"
                    " kayit_sayisi=kayit_sayisi+1, m_ev=excluded.m_ev, m_ber=excluded.m_ber, m_dep=excluded.m_dep,"
                    " p_ev=excluded.p_ev, p_ber=excluded.p_ber, p_dep=excluded.p_dep,"
                    " b_ev=excluded.b_ev, b_ber=excluded.b_ber, b_dep=excluded.b_dep,"
                    " h_ev=excluded.h_ev, h_ber=excluded.h_ber, h_dep=excluded.h_dep,"
                    " ust25=excluded.ust25, kg=excluded.kg, risk=excluded.risk, guven=excluded.guven"
                    " WHERE tahmin_kayit.sonuc_ev IS NULL",
                    deger,
                )
                n += 1
            conn.commit()
        finally:
            conn.close()
    return n


def _sonuc_detay(conn, lig, ev_db, dep_db, tarih, gun=1):
    """canli_sonuc'ta maçın sonucu: {'hg', 'ag', 'kickoff'(UTC aware|None)} ya da None.
    Aynı iki takım bir hafta içinde ligde ikinci kez karşılaşmaz; ±gun pencere güvenli."""
    if not (ev_db and dep_db and tarih):
        return None
    try:
        d0 = date.fromisoformat(str(tarih)[:10])
    except ValueError:
        return None
    for r in conn.execute(
        "SELECT home_raw, away_raw, home_goals, away_goals, kickoff_utc FROM canli_sonuc"
        " WHERE league=? AND match_date BETWEEN ? AND ?",
        (lig, (d0 - timedelta(days=gun)).isoformat(), (d0 + timedelta(days=gun)).isoformat()),
    ):
        if veri.kanonik_ad(lig, r[0]) == ev_db and veri.kanonik_ad(lig, r[1]) == dep_db:
            return {"hg": r[2], "ag": r[3], "kickoff": _kickoff({"kickoff_utc": r[4]}) if r[4] else None}
    return None


def _sonuc_bul(conn, lig, ev_db, dep_db, tarih):
    s = _sonuc_detay(conn, lig, ev_db, dep_db, tarih)
    return (s["hg"], s["ag"]) if s else None


def oynanmis_mi(conn, lig, ev_db, dep_db, tarih):
    """Fikstür tarihinin 3 gün öncesine kadar bu eşleşmenin sonucu var mı?
    (Saatsiz fikstürler 'hafta sonu' tarihiyle gelir; maç cuma oynanmış olabilir.)"""
    return _sonuc_detay(conn, lig, ev_db, dep_db, tarih, gun=3) is not None


SONUC_BEKLEME = timedelta(days=3)   # bu süre içinde sonucu gelmeyen tahmin karneden düşer


def karne_degerlendir():
    """Sonucu gelmiş tahminleri işaretler; 'maç bitti' olayına tahmin isabetini ekler.
    Tahmini maçın gerçek başlama saatinden sonra güncellenmişse geçersiz sayılır."""
    kur()
    simdi = _simdi()
    sinir = _iso(simdi - timedelta(hours=2))
    n = 0
    with _kilit:
        conn = veri.db_ac()
        try:
            bekleyen = conn.execute(
                "SELECT anahtar, lig, mac_tarihi, ev, dep, ev_db, dep_db, b_ev, b_ber, b_dep, guncelleme, kickoff"
                " FROM tahmin_kayit WHERE sonuc_ev IS NULL AND COALESCE(gecersiz, 0)=0 AND kickoff < ?",
                (sinir,)).fetchall()
            for r in bekleyen:
                s = _sonuc_detay(conn, r[1], r[5], r[6], r[2], gun=3)
                if not s:
                    ko = _kickoff({"kickoff_utc": r[11]})
                    if ko and ko < simdi - SONUC_BEKLEME:
                        conn.execute("UPDATE tahmin_kayit SET gecersiz=2, degerlendirme=? WHERE anahtar=?",
                                     ("Sonuç kaynağı yok — karneye girmedi", r[0]))
                    continue
                hg, ag = s["hg"], s["ag"]
                try:
                    son_guncelleme = datetime.fromisoformat(r[10]).astimezone(timezone.utc)
                except (TypeError, ValueError):
                    son_guncelleme = None
                if s["kickoff"] and son_guncelleme and son_guncelleme > s["kickoff"]:
                    conn.execute(
                        "UPDATE tahmin_kayit SET sonuc_ev=?, sonuc_dep=?, gecersiz=1, degerlendirme=? WHERE anahtar=?",
                        (hg, ag, "Tahmin maç başladıktan sonra güncellenmiş (fikstür saati yanlıştı) — karneye girmedi",
                         r[0]))
                    continue
                gercek = 0 if hg > ag else (1 if hg == ag else 2)
                olas = [r[7], r[8], r[9]]
                tahmin = max(range(3), key=lambda k: olas[k] or 0)
                isabet = tahmin == gercek
                etiket_ = ["1", "X", "2"]
                ozet = (f"Tahmin {etiket_[tahmin]} ({_yuzde(olas[tahmin] or 0)}) · gerçek {etiket_[gercek]}"
                        f" · {'✓ isabet' if isabet else '✗ ıska'} · gerçekleşene verilen olasılık {_yuzde(olas[gercek] or 0)}")
                conn.execute("UPDATE tahmin_kayit SET sonuc_ev=?, sonuc_dep=?, degerlendirme=? WHERE anahtar=?",
                             (hg, ag, ozet, r[0]))
                et = f"{r[3]} - {r[4]}"
                guncel = conn.execute(
                    "UPDATE olaylar SET detay=? WHERE tur='bitti' AND lig=? AND mac=? AND detay=''",
                    (ozet, r[1], et)).rowcount
                if not guncel:
                    olay_ekle(conn, "karne", f"{et}: {hg}-{ag} · tahmin {'✓' if isabet else '✗'}", ozet,
                              r[1], et, 1, tekil=f"karne:{r[0]}")
                n += 1
            conn.commit()
        finally:
            conn.close()
    if n:
        log.info("karne: %d tahmin değerlendirildi", n)
    return n


def bekleyen_tahmin_sayisi():
    kur()
    conn = veri.db_ac()
    try:
        return conn.execute("SELECT COUNT(*) FROM tahmin_kayit WHERE sonuc_ev IS NULL"
                            " AND COALESCE(gecersiz, 0)=0").fetchone()[0]
    finally:
        conn.close()


def bekleyen_tahminler(limit=200):
    """Sonucu henüz gelmemiş kayıtlı tahminler, en yakın başlama saati önce."""
    kur()
    conn = veri.db_ac()
    try:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM tahmin_kayit WHERE sonuc_ev IS NULL AND COALESCE(gecersiz, 0)=0"
            " ORDER BY kickoff LIMIT ?", (limit,))]
    finally:
        conn.close()


def karne_ozet(son_gun=None):
    """Kaynak başına doğruluk / log-kayıp / Brier (yalnız sonucu bilinen kayıtlar)."""
    kur()
    conn = veri.db_ac()
    try:
        q = "SELECT * FROM tahmin_kayit WHERE sonuc_ev IS NOT NULL AND COALESCE(gecersiz, 0)=0"
        par = ()
        if son_gun:
            q += " AND mac_tarihi >= ?"
            par = ((date.today() - timedelta(days=son_gun)).isoformat(),)
        rows = [dict(r) for r in conn.execute(q + " ORDER BY kickoff DESC", par)]
    finally:
        conn.close()
    kaynaklar = [("Birleşik (ekrandaki)", "b"), ("Birleşik, sakat düzeltmesiz", "h"),
                 ("Yerel model (Dixon-Coles)", "m"), ("Piyasa (ESPN oranı)", "p")]
    ozet = []
    for ad, on in kaynaklar:
        n = dogru = 0
        ll = brier = 0.0
        for r in rows:
            p = [r[f"{on}_ev"], r[f"{on}_ber"], r[f"{on}_dep"]]
            if any(v is None for v in p):
                continue
            g = 0 if r["sonuc_ev"] > r["sonuc_dep"] else (1 if r["sonuc_ev"] == r["sonuc_dep"] else 2)
            n += 1
            dogru += int(max(range(3), key=lambda k: p[k]) == g)
            ll += -math.log(max(1e-9, p[g]))
            brier += sum((p[k] - (1.0 if k == g else 0.0)) ** 2 for k in range(3))
        ozet.append({"kaynak": ad, "n": n, "dogruluk": dogru / n if n else None,
                     "logloss": ll / n if n else None, "brier": brier / n if n else None})
    return {"ozet": ozet, "son": rows[:60], "toplam": len(rows)}


# --- Veri tazeliği (Kaynak Sağlığı ekranı) --------------------------------------
def tazelik_ozeti(gun=7):
    """Lig başına fikstür durumu + sonuç/olay/karne tazeliği."""
    kur()
    data = veri._fixtures_yuku()
    bugun_ = date.today().isoformat()
    sinir = (date.today() + timedelta(days=gun)).isoformat()
    ligler = []
    for kod, k in data.get("leagues", {}).items():
        maclar = k.get("matches") or []
        yakin = [m for m in maclar if bugun_ <= str(m.get("match_date", ""))[:10] <= sinir]
        ligler.append({
            "lig": kod, "kaynak": k.get("source", "") or "-", "mac": len(maclar), "yakin": len(yakin),
            "oranli": sum(1 for m in yakin if (m.get("odds") or {}).get("moneyline")),
            "kontrol": k.get("checked", "") or "-", "zengin": str(k.get("enriched", "") or "-")[:16],
            "espn": kod in veri.ESPN_SLUG,
        })
    conn = veri.db_ac()
    try:
        cs = conn.execute("SELECT COUNT(*), MAX(match_date), MAX(guncelleme) FROM canli_sonuc").fetchone()
        ol = conn.execute("SELECT COUNT(*), MAX(zaman) FROM olaylar").fetchone()
        tk = conn.execute("SELECT SUM(sonuc_ev IS NOT NULL), SUM(sonuc_ev IS NULL), MAX(guncelleme)"
                          " FROM tahmin_kayit").fetchone()
    finally:
        conn.close()
    dosya = veri.FIXTURES_PATH
    return {
        "ligler": sorted(ligler, key=lambda x: (-x["yakin"], x["lig"])),
        "fikstur_dosya": datetime.fromtimestamp(dosya.stat().st_mtime).isoformat(timespec="minutes")
        if dosya.exists() else None,
        "sonuc": {"n": cs[0], "son_mac": cs[1], "guncelleme": cs[2]},
        "olay": {"n": ol[0], "son": ol[1]},
        "karne": {"degerlendirilen": tk[0] or 0, "bekleyen": tk[1] or 0, "son_kayit": tk[2]},
    }


# --- Olay listesi ----------------------------------------------------------------
def olaylar(limit=300, tur=None, yalniz_okunmamis=False):
    kur()
    conn = veri.db_ac()
    try:
        q, par = "SELECT * FROM olaylar WHERE 1=1", []
        if tur:
            q += " AND tur=?"
            par.append(tur)
        if yalniz_okunmamis:
            q += " AND okundu=0"
        q += " ORDER BY id DESC LIMIT ?"
        par.append(limit)
        return [dict(r) for r in conn.execute(q, par)]
    finally:
        conn.close()


def canli_sayisi():
    """Şu an oynanan maç sayısı (canlı taramada son 10 dakikada 'in' görülen)."""
    kur()
    sinir = (datetime.now() - timedelta(minutes=10)).isoformat(timespec="seconds")
    conn = veri.db_ac()
    try:
        return conn.execute("SELECT COUNT(*) FROM mac_durum WHERE durum_kod='in' AND zaman >= ?",
                            (sinir,)).fetchone()[0]
    finally:
        conn.close()


def okunmamis_sayisi():
    kur()
    conn = veri.db_ac()
    try:
        return conn.execute("SELECT COUNT(*) FROM olaylar WHERE okundu=0").fetchone()[0]
    finally:
        conn.close()


def okundu_isaretle(idler=None):
    kur()
    with _kilit:
        conn = veri.db_ac()
        try:
            if idler:
                conn.executemany("UPDATE olaylar SET okundu=1 WHERE id=?", [(i,) for i in idler])
            else:
                conn.execute("UPDATE olaylar SET okundu=1 WHERE okundu=0")
            conn.commit()
        finally:
            conn.close()


def oran_gecmisi(m):
    """Bir maçın oran geçmişi (detay ekranı için)."""
    kur()
    eid = str(m.get("event_id") or "")
    anahtar = f"e:{eid}" if eid else mac_anahtari(m)
    conn = veri.db_ac()
    try:
        return [dict(r) for r in conn.execute(
            "SELECT zaman, p_ev, p_ber, p_dep, cizgi, p_ust FROM oran_gecmis WHERE anahtar=? ORDER BY zaman",
            (anahtar,))]
    finally:
        conn.close()
