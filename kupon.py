"""Kupon Kontrol: kullanıcının iddaa.com'dan KENDİSİNİN kopyalayıp yapıştırdığı kupon
metnini çözer, maçları fikstürle eşler ve her seçimi bizim tahminimizle karşılaştırır.

ÖNEMLİ: iddaa.com Üyelik Sözleşmesi robot / crawler / veri madenciliğini yasaklıyor.
Bu modül hiçbir siteye istek atmaz; yalnız yapıştırılan metinle çalışır.
"""
import re
from datetime import date, datetime, timedelta

import model
import veri

# --------------------------------------------------------------------------- çözümleme
_ORAN = re.compile(r"^\d{1,4}[.,]\d{1,2}$")
_SAAT = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
_MAC = re.compile(r"^(.+?)\s+[-–]\s+(.+)$")
_ATLA = {"paylaş", "kuponu oyna", "kral oran ile daha çok kazan!", "toplam", "oran:", "kez oynandı",
         "iddaa.com’da", "iddaa.com'da", "giriş", "üye ol", "unuttum", "beni hatırla", "şifremi göster"}
_GUN = {"pzt": 0, "pazartesi": 0, "sal": 1, "salı": 1, "çar": 2, "çarşamba": 2, "per": 3, "perşembe": 3,
        "cum": 4, "cuma": 4, "cmt": 5, "cumartesi": 5, "paz": 6, "pazar": 6}


def _sayi(s):
    return float(s.replace(",", "."))


def _tarih_coz(satir, bugun):
    """'Bugün 19:00' / 'Yarın 13:30' / '07.12 20:00' / 'Cmt 19:00' -> (date|None, 'HH:MM'|None)."""
    s = satir.strip().lower()
    m = _SAAT.search(s)
    saat = f"{int(m.group(1)):02d}:{m.group(2)}" if m else None
    if s.startswith("bugün"):
        return bugun, saat
    if s.startswith("yarın"):
        return bugun + timedelta(days=1), saat
    d = re.search(r"\b(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\b", s)
    if d:
        yil = int(d.group(3)) if d.group(3) else bugun.year
        if yil < 100:
            yil += 2000
        try:
            t = date(yil, int(d.group(2)), int(d.group(1)))
            if not d.group(3) and t < bugun - timedelta(days=180):
                t = date(yil + 1, t.month, t.day)
            return t, saat
        except ValueError:
            pass
    ilk = s.split()[0] if s.split() else ""
    if ilk in _GUN:
        fark = (_GUN[ilk] - bugun.weekday()) % 7
        return bugun + timedelta(days=fark), saat
    return None, saat


def _tarih_satiri_mi(s):
    k = s.strip().lower()
    return bool(_SAAT.search(k)) and len(k) <= 24 and ("-" not in k or re.match(r"^\d", k) is not None)


def coz(metin, bugun=None):
    """Yapıştırılan metni kuponlara böler.
    Dönüş: [{"baslik", "aciklama", "satirlar": [{"ev","dep","tarih","saat","pazar","secim","oran","kral"}],
             "toplam": float|None, "toplam_kral": float|None}]"""
    bugun = bugun or date.today()
    satirlar = [s.strip() for s in str(metin or "").replace("\r", "").split("\n")]
    # "2.54 2.60" ya da "Toplam Oran: 3.59 3.86" gibi tek satıra düşen sayıları ayır
    parcalar = []
    for s in satirlar:
        if not s:
            continue
        kel = s.split()
        if len(kel) >= 2 and all(_ORAN.match(k) for k in kel):
            parcalar.extend(kel)
            continue
        m = re.match(r"^toplam\s*oran\s*:?\s*(.*)$", s, re.I)
        if m:
            parcalar.append("§TOPLAM")
            parcalar.extend(k for k in m.group(1).split() if _ORAN.match(k))
            continue
        parcalar.append(s)

    kuponlar = []
    kupon = None
    satir = None
    toplam_bekle = False

    def yeni_kupon(baslik):
        nonlocal kupon, satir
        kupon = {"baslik": baslik, "aciklama": "", "satirlar": [], "toplam": None, "toplam_kral": None}
        kuponlar.append(kupon)
        satir = None

    for i, s in enumerate(parcalar):
        k = s.lower()
        if s == "§TOPLAM" or k == "toplam" or k.startswith("toplam oran"):
            toplam_bekle = True
            continue
        if _ORAN.match(s):
            deger = _sayi(s)
            if toplam_bekle and kupon is not None:
                if kupon["toplam"] is None:
                    kupon["toplam"] = deger
                elif kupon["toplam_kral"] is None:
                    kupon["toplam_kral"] = deger
                    toplam_bekle = False
            elif satir is not None and satir.get("pazar"):
                if satir["oran"] is None:
                    satir["oran"] = deger
                elif satir["kral"] is None:
                    satir["kral"] = deger
            continue
        if k in _ATLA or k.endswith("kez oynandı") or re.fullmatch(r"\d+", k):
            continue
        if toplam_bekle and k in ("oran:", "oran"):
            continue
        toplam_bekle = False
        # Kupon başlığı: "Taraf Kuponu", "Popüler Kupon", "Yüksek Risk Kuponu"
        if re.search(r"\bkupon(u)?$", k) and ":" not in s and len(s) <= 40 and k != "hazır kuponlar":
            yeni_kupon(s)
            continue
        if _tarih_satiri_mi(s) and satir is not None and satir["tarih"] is None and satir["saat"] is None:
            satir["tarih"], satir["saat"] = _tarih_coz(s, bugun)
            continue
        if ":" in s and satir is not None and not satir.get("pazar") and not _SAAT.fullmatch(s.strip()):
            pazar, _, secim = s.rpartition(":")
            satir["pazar"], satir["secim"] = pazar.strip(), secim.strip()
            continue
        m = _MAC.match(s)
        if m and ":" not in s and not _ORAN.match(m.group(2)):
            if kupon is None:
                yeni_kupon("Kupon")
            satir = {"ev": m.group(1).strip(), "dep": m.group(2).strip(), "tarih": None, "saat": None,
                     "pazar": None, "secim": None, "oran": None, "kral": None}
            kupon["satirlar"].append(satir)
            continue
        if kupon is not None and not kupon["satirlar"] and not kupon["aciklama"]:
            kupon["aciklama"] = s
    # Bahis satırı olmayan "maçlar" (ör. altbilgideki "© 2019 - Tüm Hakları Saklıdır") atılır;
    # sayfa döner şerit olduğu için aynı kupon iki kez kopyalanabilir: tekrarlar atılır.
    sonuc, gorulen = [], set()
    for kp in kuponlar:
        kp["satirlar"] = [s for s in kp["satirlar"] if s.get("pazar")]
        imza = (kp["baslik"], tuple((s["ev"], s["dep"], s["pazar"], s["secim"]) for s in kp["satirlar"]))
        if kp["satirlar"] and imza not in gorulen:
            gorulen.add(imza)
            sonuc.append(kp)
    return sonuc


# --------------------------------------------------------------------------- pazar → olasılık
_TR = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")


def _sade(s):
    """Pazar/seçim karşılaştırması için: küçük harf, Türkçe harfler sadeleşmiş."""
    return str(s or "").translate(_TR).lower().strip()


def _cizgi(metin):
    m = re.search(r"(\d+)[.,](\d)", metin or "")
    return float(f"{m.group(1)}.{m.group(2)}") if m else None


def _matris(final):
    lam = final.get("expected_home_goals", 1.4)
    mu = final.get("expected_away_goals", 1.2)
    return model.skor_matrisi(lam, mu, final.get("rho", 0.0), 10)


def _ms_kosul(sonuc):
    return {"1": lambda i, j: i > j, "0": lambda i, j: i == j, "x": lambda i, j: i == j,
            "2": lambda i, j: i < j}.get(sonuc)


def olasilik(final, pazar, secim):
    """Bizim olasılığımız. Dönüş: (p | None, açıklama). Desteklenmeyen pazarda None."""
    pz = _sade(pazar)
    sc = _sade(secim)
    ms = {"1": final.get("home"), "x": final.get("draw"), "0": final.get("draw"), "2": final.get("away")}

    if "ilk yari" in pz or "devre" in pz or "oyuncu" in pz or "korner" in pz or "kart" in pz \
            or "handikap" in pz or "skor" in pz or "tek/cift" in pz or "tek-cift" in pz:
        return None, "Modelimiz bu bahis türünü hesaplamıyor"

    # Maç Sonucu ve Karşılıklı Gol: "2 ve Var"
    if "mac sonucu" in pz and "karsilikli" in pz:
        m = re.match(r"^(1|x|0|2)\s+ve\s+(var|yok)$", sc)
        if not m:
            return None, "Seçim anlaşılamadı"
        kos = _ms_kosul(m.group(1))
        kg_var = m.group(2) == "var"
        mat = _matris(final)
        ortak = sum(p for p, i, j in mat if kos(i, j) and ((i > 0 and j > 0) == kg_var))
        ms_mat = sum(p for p, i, j in mat if kos(i, j))
        if ms_mat <= 0:
            return None, "Hesaplanamadı"
        return ms[m.group(1)] * ortak / ms_mat, "Maç sonucu × skor matrisinden KG payı"

    # Maç Sonucu ve Altı/Üstü 2,5: "1 ve Üst"
    if "mac sonucu" in pz and ("alti" in pz or "ustu" in pz):
        m = re.match(r"^(1|x|0|2)\s+ve\s+(ust|alt)", sc)
        cz = _cizgi(pazar) or 2.5
        if not m:
            return None, "Seçim anlaşılamadı"
        kos = _ms_kosul(m.group(1))
        ust = m.group(2) == "ust"
        mat = _matris(final)
        ortak = sum(p for p, i, j in mat if kos(i, j) and ((i + j > cz) == ust))
        ms_mat = sum(p for p, i, j in mat if kos(i, j))
        return (ms[m.group(1)] * ortak / ms_mat if ms_mat > 0 else None), "Maç sonucu × skor matrisinden gol payı"

    if "cifte sans" in pz:
        sc2 = sc.replace("-", "").replace("/", "").replace(" ", "")
        harita = {"1x": ("1", "x"), "x1": ("1", "x"), "12": ("1", "2"), "21": ("1", "2"),
                  "x2": ("x", "2"), "2x": ("x", "2"), "10": ("1", "x"), "02": ("x", "2")}
        if sc2 not in harita:
            return None, "Seçim anlaşılamadı"
        a, b = harita[sc2]
        return ms[a] + ms[b], "Maç sonucu olasılıklarının toplamı"

    if "mac sonucu" in pz:
        if sc in ms and ms[sc] is not None:
            return ms[sc], "Birleşik maç sonucu tahmini"
        return None, "Seçim anlaşılamadı"

    if "karsilikli" in pz or pz.strip() in ("kg", "kg var/yok"):
        if sc in ("var", "evet"):
            return final.get("btts_yes"), "Birleşik KG tahmini"
        if sc in ("yok", "hayir"):
            return 1 - final.get("btts_yes", 0.5), "Birleşik KG tahmini"
        return None, "Seçim anlaşılamadı"

    if "alti" in pz or "ustu" in pz or "alt/ust" in pz:
        if "takim" in pz or "ev sahibi" in pz or "deplasman" in pz:
            return None, "Takım gol çizgisi hesaplanmıyor"
        cz = _cizgi(pazar) or _cizgi(secim) or 2.5
        ust = sc.startswith("ust")
        if not ust and not sc.startswith("alt"):
            return None, "Seçim anlaşılamadı"
        if abs(cz - 2.5) < 1e-9:
            p = final.get("over_2.5")
            aciklama = "Birleşik 2,5 üst tahmini"
        else:
            p = sum(pp for pp, i, j in _matris(final) if i + j > cz)
            aciklama = f"Gol beklentisinden {str(cz).replace('.', ',')} çizgisi"
        return (p if ust else 1 - p), aciklama

    return None, "Modelimiz bu bahis türünü hesaplamıyor"


# --------------------------------------------------------------------------- maç eşleme
def mac_bul(satir, fiksturler, bugun=None):
    """Kupon satırını fikstürdeki maçla eşler. Dönüş: (mac | None, açıklama)."""
    bugun = bugun or date.today()
    hedef = satir.get("tarih")
    pencere = []
    for m in fiksturler:
        try:
            t = date.fromisoformat(str(m.get("match_date", ""))[:10])
        except ValueError:
            continue
        if hedef:
            if abs((t - hedef).days) <= 1:
                pencere.append(m)
        elif bugun - timedelta(days=1) <= t <= bugun + timedelta(days=7):
            pencere.append(m)
    if not pencere:
        return None, "Bu tarihte fikstürde maç yok"

    def esit(ad, aday):
        return veri.ad_esle(ad, [aday])[0] is not None

    iki = [m for m in pencere if esit(satir["ev"], m.get("home_team", "")) and esit(satir["dep"], m.get("away_team", ""))]
    if len(iki) == 1:
        return iki[0], "iki takım eşleşti"
    if len(iki) > 1:
        ayni = [m for m in iki if satir.get("saat") and m.get("time") == satir["saat"]]
        return (ayni or iki)[0], "iki takım eşleşti"
    # Tek takım + aynı saat (ör. "Amed Sportif Faaliyetler" ↔ "Amed")
    tek = [m for m in pencere
           if (esit(satir["ev"], m.get("home_team", "")) or esit(satir["dep"], m.get("away_team", "")))
           and (not satir.get("saat") or m.get("time") == satir["saat"])
           and (not hedef or m.get("match_date", "")[:10] == hedef.isoformat())]
    if len(tek) == 1:
        return tek[0], "tek takım + saat eşleşti"
    return None, "Fikstürde eşleşen maç bulunamadı"


# --------------------------------------------------------------------------- değerlendirme
def degerlendir(kuponlar, tahmin_fn, fiksturler, bugun=None):
    """Her satıra bizim olasılık, oranın ima ettiği olasılık ve değer ekler.
    tahmin_fn(mac) -> _mac_tahmini çıktısı (içinde 'final')."""
    onbellek = {}
    for kp in kuponlar:
        carpim, tam = 1.0, True
        for s in kp["satirlar"]:
            mac, esleme = mac_bul(s, fiksturler, bugun)
            s["mac"], s["esleme"] = mac, esleme
            s["bizim"], s["aciklama"] = None, esleme
            oran = s.get("kral") or s.get("oran")
            s["kullanilan_oran"] = oran
            s["ima"] = (1 / oran) if oran else None
            if mac is not None:
                anahtar = (mac.get("league"), mac.get("home_team"), mac.get("away_team"), mac.get("match_date"))
                if anahtar not in onbellek:
                    onbellek[anahtar] = tahmin_fn(mac)
                s["tahmin"] = onbellek[anahtar]
                s["bizim"], s["aciklama"] = olasilik(s["tahmin"]["final"], s.get("pazar"), s.get("secim"))
            s["deger"] = (s["bizim"] * oran - 1) if (s["bizim"] is not None and oran) else None
            if s["bizim"] is None:
                tam = False
            else:
                carpim *= s["bizim"]
        kp["bizim_toplam"] = carpim if tam and kp["satirlar"] else None
        toplam = kp.get("toplam_kral") or kp.get("toplam")
        if not toplam and all(s.get("kullanilan_oran") for s in kp["satirlar"]):
            toplam = 1.0
            for s in kp["satirlar"]:
                toplam *= s["kullanilan_oran"]
        kp["kullanilan_toplam"] = toplam
        kp["ima_toplam"] = (1 / toplam) if toplam else None
        kp["deger"] = (kp["bizim_toplam"] * toplam - 1) if (kp["bizim_toplam"] is not None and toplam) else None
    return kuponlar


def kisa_secim(pazar, secim):
    """Dar tablo için kısa yazım: 'Maç Sonucu ve Karşılıklı Gol: 2 ve Var' -> 'MS+KG 2 & Var'."""
    pz, sc = _sade(pazar), str(secim or "").strip()
    if "mac sonucu" in pz and "karsilikli" in pz:
        return "MS+KG " + sc.replace(" ve ", " & ")
    if "mac sonucu" in pz and ("alti" in pz or "ustu" in pz):
        cz = _cizgi(pazar)
        return f"MS+{str(cz or 2.5).replace('.', ',')} " + sc.replace(" ve ", " & ")
    if "cifte sans" in pz:
        return "ÇŞ " + sc
    if "ilk yari" in pz and "mac sonucu" in pz:
        return "İY/MS " + sc
    if "mac sonucu" in pz:
        return "MS " + sc
    if "karsilikli" in pz:
        return "KG " + sc
    if ("alti" in pz or "ustu" in pz) and "takim" not in pz:
        cz = _cizgi(pazar) or 2.5
        return f"{str(cz).replace('.', ',')} {sc}"
    return f"{pazar}: {sc}" if pazar else sc


def deger_etiketi(deger):
    """Kısa etiket: '+%12 değerli' / '±%3 başa baş' / '−%27 düşük'."""
    if deger is None:
        return "-", "bos"
    y = abs(deger) * 100
    if deger >= 0.05:
        return f"+%{y:.0f} değerli", "iyi"
    if deger > -0.05:
        return f"±%{y:.0f} başa baş", "orta"
    return f"−%{y:.0f} düşük", "kotu"


# --------------------------------------------------------------------------- sonuç
def tuttu_mu(pazar, secim, hg, ag):
    """Biten maçta seçim tuttu mu? Dönüş True/False; hesaplamadığımız pazarda None
    (İY/MS, oyuncu vb. için ilk yarı skoru / oyuncu verisi yok)."""
    if hg is None or ag is None:
        return None
    pz, sc = _sade(pazar), _sade(secim)
    if "ilk yari" in pz or "devre" in pz or "oyuncu" in pz or "korner" in pz or "kart" in pz \
            or "handikap" in pz or "skor" in pz or "tek/cift" in pz or "tek-cift" in pz:
        return None
    kg = hg > 0 and ag > 0
    if "mac sonucu" in pz and "karsilikli" in pz:
        m = re.match(r"^(1|x|0|2)\s+ve\s+(var|yok)$", sc)
        return (_ms_kosul(m.group(1))(hg, ag) and kg == (m.group(2) == "var")) if m else None
    if "mac sonucu" in pz and ("alti" in pz or "ustu" in pz):
        m = re.match(r"^(1|x|0|2)\s+ve\s+(ust|alt)", sc)
        cz = _cizgi(pazar) or 2.5
        return (_ms_kosul(m.group(1))(hg, ag) and (hg + ag > cz) == (m.group(2) == "ust")) if m else None
    if "cifte sans" in pz:
        sc2 = sc.replace("-", "").replace("/", "").replace(" ", "")
        harita = {"1x": "1x", "x1": "1x", "10": "1x", "12": "12", "21": "12", "x2": "x2", "2x": "x2", "02": "x2"}
        if sc2 not in harita:
            return None
        return any(_ms_kosul(c)(hg, ag) for c in harita[sc2])
    if "mac sonucu" in pz:
        kos = _ms_kosul(sc)
        return kos(hg, ag) if kos else None
    if "karsilikli" in pz or pz.strip() in ("kg", "kg var/yok"):
        if sc in ("var", "evet"):
            return kg
        if sc in ("yok", "hayir"):
            return not kg
        return None
    if "alti" in pz or "ustu" in pz or "alt/ust" in pz:
        if "takim" in pz or "ev sahibi" in pz or "deplasman" in pz:
            return None
        cz = _cizgi(pazar) or _cizgi(secim) or 2.5
        if sc.startswith("ust"):
            return hg + ag > cz
        if sc.startswith("alt"):
            return hg + ag < cz
    return None


# --------------------------------------------------------------------------- kayıt (Karne)
# Kontrol edilen kuponlar veri.db'ye yazılır; maçlar bitince seçimler gerçek sonuçla
# işaretlenir ve Karne'de "iddaa'nın oranı mı, bizim model mi daha isabetli" ölçülür.
KAYIT_DDL = """
CREATE TABLE IF NOT EXISTS kupon_kayit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, imza TEXT UNIQUE, kayit TEXT, baslik TEXT, aciklama TEXT,
  toplam_oran REAL, ima_toplam REAL, bizim_toplam REAL, durum TEXT DEFAULT 'bekliyor', sonuc_zamani TEXT);
CREATE TABLE IF NOT EXISTS kupon_secim (
  kupon_id INTEGER, sira INTEGER, ev TEXT, dep TEXT, lig TEXT, mac_tarihi TEXT, kickoff TEXT,
  ev_db TEXT, dep_db TEXT, pazar TEXT, secim TEXT, oran REAL, ima REAL, bizim REAL,
  sonuc_ev INTEGER, sonuc_dep INTEGER, tuttu INTEGER, PRIMARY KEY (kupon_id, sira));
"""
_kayit_hazir = set()


def _kayit_kur():
    import akis
    akis.kur()
    if str(veri.DB_PATH) in _kayit_hazir:
        return
    conn = veri.db_ac()
    try:
        conn.executescript(KAYIT_DDL)
        kolonlar = {r[1] for r in conn.execute("PRAGMA table_info(kupon_secim)")}
        if "tahmin" not in kolonlar:      # maçın tahmin özeti (JSON), ekran özeti için
            conn.execute("ALTER TABLE kupon_secim ADD COLUMN tahmin TEXT")
        conn.commit()
        _kayit_hazir.add(str(veri.DB_PATH))
    finally:
        conn.close()


_FINAL_ALAN = ("home", "draw", "away", "over_2.5", "btts_yes", "expected_home_goals", "expected_away_goals", "rho")


def _tahmin_json(tahmin):
    import json
    f = (tahmin or {}).get("final") or {}
    return json.dumps({k: f.get(k) for k in _FINAL_ALAN}) if f else None


def mac_ozeti(final):
    """Tek maç için en olası tahminler. final: birleşik tahmin sözlüğü (ya da JSON metni).
    Dönüş: {"sonuc": (kod, p), "skor": ((ev, dep), p), "kg": (Var/Yok, p), "ust": (Üst/Alt, p),
            "cs": (kod, p)} ya da None."""
    import json
    if isinstance(final, str):
        try:
            final = json.loads(final)
        except ValueError:
            return None
    if not final or final.get("home") is None:
        return None
    ms = {"1": final["home"], "X": final["draw"], "2": final["away"]}
    sonuc = max(ms.items(), key=lambda kv: kv[1])
    cs = max((("1X", ms["1"] + ms["X"]), ("X2", ms["X"] + ms["2"]), ("12", ms["1"] + ms["2"])),
             key=lambda kv: kv[1])
    p, i, j = max(_matris(final), key=lambda t: t[0])
    kg = final.get("btts_yes")
    ust = final.get("over_2.5")
    return {"sonuc": sonuc, "skor": ((i, j), p), "cs": cs,
            "kg": (("Var", kg) if kg >= 0.5 else ("Yok", 1 - kg)) if kg is not None else None,
            "ust": (("Üst", ust) if ust >= 0.5 else ("Alt", 1 - ust)) if ust is not None else None}


def tahmin_doldur(tahmin_fn, fiksturler, simdi=None):
    """Tahmin özeti olmayan, maçı başlamamış kayıtlı seçimleri doldurur (eski kayıtlar için)."""
    import akis
    _kayit_kur()
    simdi = simdi or akis._simdi()
    conn = veri.db_ac()
    try:
        eksik = conn.execute(
            "SELECT DISTINCT lig, ev_db, dep_db, mac_tarihi FROM kupon_secim"
            " WHERE tahmin IS NULL AND sonuc_ev IS NULL AND kickoff > ?", (akis._iso(simdi),)).fetchall()
    finally:
        conn.close()
    if not eksik:
        return 0
    dizin = {}
    for m in fiksturler:
        lig = m.get("league", "")
        dizin[(lig, veri.kanonik_ad(lig, m.get("home_team", "")), veri.kanonik_ad(lig, m.get("away_team", "")),
               str(m.get("match_date", ""))[:10])] = m
    n = 0
    conn = veri.db_ac()
    try:
        for r in eksik:
            m = dizin.get(tuple(r))
            if not m:
                continue
            try:
                js = _tahmin_json(tahmin_fn(m))
            except Exception as exc:
                veri.log.warning("kupon tahmin doldurma %s: %s", r[1], exc)
                continue
            n += conn.execute("UPDATE kupon_secim SET tahmin=? WHERE lig=? AND ev_db=? AND dep_db=? AND mac_tarihi=?"
                              " AND tahmin IS NULL", (js, *r)).rowcount
        conn.commit()
    finally:
        conn.close()
    return n


def kaydet(kuponlar, simdi=None):
    """Değerlendirilmiş kuponları kaydeder. Maçı başlamış seçimi olan kupon kaydedilmez
    (tahmin sonradan hesaplanmış olur, karneyi bozar). Aynı kupon ikinci kez yazılmaz.
    Dönüş: {"yeni": n, "zaten": n, "baslamis": n, "eslesmeyen": n}"""
    import akis
    _kayit_kur()
    simdi = simdi or akis._simdi()
    say = {"yeni": 0, "zaten": 0, "baslamis": 0, "eslesmeyen": 0}
    conn = veri.db_ac()
    try:
        for kp in kuponlar:
            satirlar = kp.get("satirlar") or []
            if not satirlar or not all(s.get("mac") for s in satirlar):
                say["eslesmeyen"] += 1
                continue
            kos = [akis._kickoff(s["mac"]) for s in satirlar]
            if any(k is None or k <= simdi for k in kos) or any(
                    akis.oynanmis_mi(conn, s["mac"].get("league", ""),
                                     veri.kanonik_ad(s["mac"].get("league", ""), s["mac"].get("home_team", "")),
                                     veri.kanonik_ad(s["mac"].get("league", ""), s["mac"].get("away_team", "")),
                                     str(s["mac"].get("match_date", ""))[:10]) for s in satirlar):
                say["baslamis"] += 1
                continue
            imza = "|".join([kp.get("baslik", "")] + [
                f"{akis.mac_anahtari(s['mac'])}#{s.get('pazar')}#{s.get('secim')}#{s.get('kullanilan_oran')}"
                for s in satirlar])
            cur = conn.execute(
                "INSERT OR IGNORE INTO kupon_kayit (imza, kayit, baslik, aciklama, toplam_oran, ima_toplam,"
                " bizim_toplam) VALUES (?,?,?,?,?,?,?)",
                (imza, akis._iso(simdi), kp.get("baslik", ""), kp.get("aciklama", ""),
                 kp.get("kullanilan_toplam"), kp.get("ima_toplam"), kp.get("bizim_toplam")))
            if not cur.rowcount:
                say["zaten"] += 1
                continue
            kid = cur.lastrowid
            for i, (s, ko) in enumerate(zip(satirlar, kos)):
                m = s["mac"]
                lig = m.get("league", "")
                conn.execute(
                    "INSERT INTO kupon_secim (kupon_id, sira, ev, dep, lig, mac_tarihi, kickoff, ev_db, dep_db,"
                    " pazar, secim, oran, ima, bizim, tahmin) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (kid, i, m.get("home_team", ""), m.get("away_team", ""), lig, str(m.get("match_date", ""))[:10],
                     akis._iso(ko), veri.kanonik_ad(lig, m.get("home_team", "")),
                     veri.kanonik_ad(lig, m.get("away_team", "")), s.get("pazar"), s.get("secim"),
                     s.get("kullanilan_oran"), s.get("ima"), s.get("bizim"), _tahmin_json(s.get("tahmin"))))
            say["yeni"] += 1
        conn.commit()
    finally:
        conn.close()
    if say["yeni"]:
        veri.log.info("kupon: %d kupon karneye kaydedildi", say["yeni"])
    return say


def kayitlari_degerlendir(simdi=None):
    """Maçı bitmiş seçimleri gerçek skorla işaretler, kupon durumunu günceller.
    Kupon: bir seçim yattıysa 'yatti'; hepsi tuttuysa 'tuttu'; hepsi bitti ama bazıları
    hesaplanamıyorsa (İY/MS, oyuncu) 'belirsiz'."""
    import akis
    _kayit_kur()
    simdi = simdi or akis._simdi()
    sinir = akis._iso(simdi - timedelta(hours=2))
    n = 0
    conn = veri.db_ac()
    try:
        for kid, sira, lig, ev_db, dep_db, tarih, pazar, secim in conn.execute(
                "SELECT kupon_id, sira, lig, ev_db, dep_db, mac_tarihi, pazar, secim FROM kupon_secim"
                " WHERE sonuc_ev IS NULL AND kickoff < ?", (sinir,)).fetchall():
            s = akis._sonuc_bul(conn, lig, ev_db, dep_db, tarih)
            if not s:
                continue
            t = tuttu_mu(pazar, secim, s[0], s[1])
            conn.execute("UPDATE kupon_secim SET sonuc_ev=?, sonuc_dep=?, tuttu=? WHERE kupon_id=? AND sira=?",
                         (s[0], s[1], None if t is None else int(t), kid, sira))
            n += 1
        for (kid,) in conn.execute("SELECT id FROM kupon_kayit WHERE durum='bekliyor'").fetchall():
            sec = conn.execute("SELECT sonuc_ev, tuttu FROM kupon_secim WHERE kupon_id=?", (kid,)).fetchall()
            if any(r[1] == 0 for r in sec):
                durum = "yatti"
            elif sec and all(r[0] is not None for r in sec):
                durum = "tuttu" if all(r[1] == 1 for r in sec) else "belirsiz"
            else:
                continue
            conn.execute("UPDATE kupon_kayit SET durum=?, sonuc_zamani=? WHERE id=?",
                         (durum, datetime.now().isoformat(timespec="seconds"), kid))
        conn.commit()
    finally:
        conn.close()
    if n:
        veri.log.info("kupon: %d seçimin sonucu işlendi", n)
    return n


def karne(son_gun=None):
    """iddaa (1/oran) ile bizim olasılığın sonuçlanan seçimlerdeki isabeti.
    Dönüş: {"secim": {...}, "kupon": {...}, "son": [kupon satırları], "bekleyen": n}"""
    import math
    _kayit_kur()
    conn = veri.db_ac()
    try:
        kosul, par = "", ()
        if son_gun:
            kosul, par = " AND s.mac_tarihi >= ?", ((date.today() - timedelta(days=son_gun)).isoformat(),)
        sec = [dict(r) for r in conn.execute(
            "SELECT s.* FROM kupon_secim s WHERE s.tuttu IS NOT NULL" + kosul, par)]
        kos2 = " AND kayit >= ?" if son_gun else ""
        kup = [dict(r) for r in conn.execute(
            "SELECT * FROM kupon_kayit WHERE 1=1" + kos2 + " ORDER BY kayit DESC", par)]
        for k in kup[:40]:
            k["secimler"] = [dict(r) for r in conn.execute(
                "SELECT * FROM kupon_secim WHERE kupon_id=? ORDER BY sira", (k["id"],))]
        bekleyen = conn.execute("SELECT COUNT(*) FROM kupon_secim WHERE sonuc_ev IS NULL").fetchone()[0]
    finally:
        conn.close()

    # İki tarafı adil karşılaştırmak için yalnız ikisinin de olasılık verdiği seçimler
    ortak = [r for r in sec if r.get("ima") is not None and r.get("bizim") is not None]

    def olc(anahtar):
        if not ortak:
            return {"n": 0}
        ll = br = top = 0.0
        for r in ortak:
            p = min(max(r[anahtar], 1e-6), 1 - 1e-6)
            y = r["tuttu"]
            ll += -math.log(p if y else 1 - p)
            br += (p - y) ** 2
            top += p
        n = len(ortak)
        return {"n": n, "ort": top / n, "logloss": ll / n, "brier": br / n}

    iddaa, bizim = olc("ima"), olc("bizim")
    tutan = sum(r["tuttu"] for r in ortak)
    degerli = [r for r in ortak if r.get("oran") and r["bizim"] * r["oran"] - 1 >= 0.05]
    net = sum((r["oran"] - 1) if r["tuttu"] else -1 for r in degerli)
    biten = [k for k in kup if k["durum"] in ("tuttu", "yatti")]
    kupon_ozet = {
        "toplam": len(kup), "bekliyor": sum(1 for k in kup if k["durum"] == "bekliyor"),
        "tuttu": sum(1 for k in biten if k["durum"] == "tuttu"), "yatti": sum(1 for k in biten if k["durum"] == "yatti"),
        "belirsiz": sum(1 for k in kup if k["durum"] == "belirsiz"),
        "iddaa_bekl": sum(k["ima_toplam"] or 0 for k in biten),
        "bizim_bekl": sum(k["bizim_toplam"] or 0 for k in biten if k["bizim_toplam"] is not None),
        "bizim_n": sum(1 for k in biten if k["bizim_toplam"] is not None),
    }
    return {
        "secim": {"n": len(ortak), "tutan": tutan, "iddaa": iddaa, "bizim": bizim,
                  "degerli_n": len(degerli), "degerli_tutan": sum(r["tuttu"] for r in degerli), "degerli_net": net},
        "kupon": kupon_ozet, "son": kup[:40], "bekleyen": bekleyen,
    }
