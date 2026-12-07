import math
from datetime import date, datetime


def _tarih(deger):
    try:
        return datetime.strptime(str(deger)[:10], "%Y-%m-%d").date()
    except Exception:
        return date.min


def _poisson(k, lam):
    if lam <= 0:
        return 1.0 if k == 0 else 0.0
    return math.exp(-lam + k * math.log(lam) - math.lgamma(k + 1))


def _tau(x, y, lam, mu, rho):
    if x == 0 and y == 0:
        return max(1e-9, 1 - lam * mu * rho)
    if x == 0 and y == 1:
        return max(1e-9, 1 + lam * rho)
    if x == 1 and y == 0:
        return max(1e-9, 1 + mu * rho)
    if x == 1 and y == 1:
        return max(1e-9, 1 - rho)
    return 1.0


def _normalize(d):
    h = max(0.0, float(d.get("home", 0) or 0))
    x = max(0.0, float(d.get("draw", 0) or 0))
    a = max(0.0, float(d.get("away", 0) or 0))
    s = h + x + a
    if s <= 0:
        return {"home": 1 / 3, "draw": 1 / 3, "away": 1 / 3}
    return {"home": h / s, "draw": x / s, "away": a / s}


def skor_matrisi(lam, mu, rho=0.0, max_gol=10):
    lam = max(0.05, min(8.0, float(lam or 1.3)))
    mu = max(0.05, min(8.0, float(mu or 1.3)))
    ham = []
    toplam = 0.0
    for i in range(max_gol):
        satir = []
        for j in range(max_gol):
            p = _poisson(i, lam) * _poisson(j, mu) * _tau(i, j, lam, mu, rho)
            satir.append(p)
            toplam += p
        ham.append(satir)
    skorlar = []
    for i in range(max_gol):
        for j in range(max_gol):
            skorlar.append((ham[i][j] / toplam, i, j))
    skorlar.sort(reverse=True)
    return skorlar


def skor_olasiliklari(lam, mu, rho=0.0, max_gol=10, adet=8):
    return [{"score": f"{i}-{j}", "p": p} for p, i, j in skor_matrisi(lam, mu, rho, max_gol)[:adet]]


def _amerikan_olasilik(deger):
    try:
        v = float(str(deger).replace("+", "").strip())
    except Exception:
        return None
    if v > 0:
        return 100.0 / (v + 100.0)
    if v < 0:
        return -v / (-v + 100.0)
    return None


def _ml(taraf):
    """Kapanış oranı yoksa açılış oranı."""
    taraf = taraf or {}
    return _amerikan_olasilik(((taraf.get("close") or {}).get("odds")) or ((taraf.get("open") or {}).get("odds")))


def _cizgi(v, varsayilan=2.5):
    """'o2.5' / 'u3.5' / 2.5 -> float"""
    import re
    m = re.search(r"\d+(?:\.\d+)?", str(v or ""))
    return float(m.group()) if m else varsayilan


def _izgara_ozet(lam, mu, line=2.5, max_gol=9):
    """Bağımsız Poisson skor ızgarasından (ρ=0) P(ev), P(dep), P(toplam > line)."""
    ph = [_poisson(i, lam) for i in range(max_gol)]
    pa = [_poisson(j, mu) for j in range(max_gol)]
    esik = int(math.floor(line))
    ev = dep = ust = toplam = 0.0
    for i in range(max_gol):
        for j in range(max_gol):
            p = ph[i] * pa[j]
            toplam += p
            if i > j:
                ev += p
            elif i < j:
                dep += p
            if i + j > esik:
                ust += p
    return ev / toplam, dep / toplam, ust / toplam


_piyasa_onbellek = {}


def piyasa_gol_beklentisi(p_ev, p_dep, line=2.5, p_ust=None):
    """Piyasa olasılıklarına uyan (λ ev, μ dep) gol beklentileri.

    Keyfi katsayı yerine iki koşul sayısal olarak çözülür (dönüşümlü ikiye bölme):
      1) Poisson ızgarasında P(ev) − P(dep) = piyasadaki fark
      2) P(toplam gol > çizgi) = piyasanın alt/üst olasılığı (yoksa toplam ≈ çizgi)
    Beraberlik serbest kalır (Poisson beraberliği çoğu ligde hafif eksik tahmin eder;
    1X2'nin kendisi doğrudan piyasadan alındığı için bu yalnız gol dağılımını etkiler)."""
    anahtar = (round(p_ev, 4), round(p_dep, 4), line, None if p_ust is None else round(p_ust, 4))
    if anahtar in _piyasa_onbellek:
        return _piyasa_onbellek[anahtar]
    hedef_fark = p_ev - p_dep
    T, d = max(1.0, line), 0.0

    def lm(t, f):
        return max(0.05, (t + f) / 2), max(0.05, (t - f) / 2)

    for _ in range(5):
        alt, ust = -4.0, 4.0
        for _ in range(22):
            orta = (alt + ust) / 2
            ev, dep, _u = _izgara_ozet(*lm(T, orta), line)
            if ev - dep < hedef_fark:
                alt = orta
            else:
                ust = orta
        d = (alt + ust) / 2
        if p_ust is None:
            break
        alt, ust = 0.4, 7.0
        for _ in range(22):
            orta = (alt + ust) / 2
            _e, _d, u = _izgara_ozet(*lm(orta, d), line)
            if u < p_ust:
                alt = orta
            else:
                ust = orta
        T = (alt + ust) / 2
    sonuc = lm(T, d)
    if len(_piyasa_onbellek) > 5000:
        _piyasa_onbellek.clear()
    _piyasa_onbellek[anahtar] = sonuc
    return sonuc


def _izgaradan(lam, mu, rho=0.0, max_gol=10):
    """Aynı skor matrisinden 2.5 üst, KG var ve en olası skorlar (tek kaynak, tutarlı)."""
    skorlar = skor_matrisi(lam, mu, rho, max_gol)
    ust = sum(p for p, i, j in skorlar if i + j >= 3)
    btts = sum(p for p, i, j in skorlar if i > 0 and j > 0)
    return ust, btts, [{"score": f"{i}-{j}", "p": p} for p, i, j in skorlar[:8]]


def piyasa_olasilik(mac):
    odds = mac.get("odds") or {}
    ml = odds.get("moneyline") or {}
    h = _ml(ml.get("home"))
    b = _ml(ml.get("draw"))
    a = _ml(ml.get("away"))
    if h is None or b is None or a is None:
        return None
    p = _normalize({"home": h, "draw": b, "away": a})
    total = odds.get("total") or {}
    ust = total.get("over") or {}
    alt = total.get("under") or {}
    line = _cizgi(
        (ust.get("close") or {}).get("line") or (ust.get("open") or {}).get("line") or odds.get("overUnder"),
    )
    ou = _amerikan_olasilik(((ust.get("close") or {}).get("odds") or (ust.get("open") or {}).get("odds")))
    ud = _amerikan_olasilik(((alt.get("close") or {}).get("odds") or (alt.get("open") or {}).get("odds")))
    if ou is not None and ud is not None and ou + ud > 0:
        ust_olasilik = ou / (ou + ud)
    else:
        ust_olasilik = None
    lam, mu = piyasa_gol_beklentisi(p["home"], p["away"], line, ust_olasilik)
    ust25, btts, en_skorlar = _izgaradan(lam, mu)
    return {
        "home": p["home"], "draw": p["draw"], "away": p["away"],
        "over_2.5": ust25, "btts_yes": btts, "market_line": line,
        "market_over_line": ust_olasilik,
        "expected_home_goals": lam, "expected_away_goals": mu,
        "top_scores": en_skorlar,
        "model": "ESPN oranları", "data_through": mac.get("_fetched", ""),
    }


DEGER_ESIK = 0.05  # kupon.deger_etiketi ile aynı: +%5 üstü "değerli"


def amerikan_ondalik_sayi(deger):
    """ESPN Amerikan oranı (-150 / +300) -> ondalık oran (1.67 / 4.0); geçersizse None."""
    try:
        v = float(str(deger).replace("+", "").strip())
    except Exception:
        return None
    if v == 0:
        return None
    return 1 + (v / 100 if v > 0 else 100 / abs(v))


def deger_analizi(mac, final):
    """Bizim olasılık × piyasa oranı − 1 (1/X/2 için). Oran yoksa None.

    Dönüş: {"secenekler": [{"taraf","etiket","oran","piyasa","bizim","deger"}, ...],
            "en_iyi": en yüksek değerli seçenek, "marj": piyasa kâr payı}.
    piyasa = 1/oran (kâr payı dahil, marjsız değil) — kupon kontrolüyle aynı tanım."""
    ml = ((mac or {}).get("odds") or {}).get("moneyline") or {}
    secenekler = []
    for taraf, etiket in (("home", "1"), ("draw", "X"), ("away", "2")):
        t = ml.get(taraf) or {}
        oran = amerikan_ondalik_sayi((t.get("close") or {}).get("odds") or (t.get("open") or {}).get("odds"))
        p = (final or {}).get(taraf)
        if not oran or oran <= 1 or p is None:
            return None
        secenekler.append({"taraf": taraf, "etiket": etiket, "oran": oran,
                           "piyasa": 1 / oran, "bizim": p, "deger": p * oran - 1})
    en_iyi = max(secenekler, key=lambda s: s["deger"])
    return {"secenekler": secenekler, "en_iyi": en_iyi,
            "marj": sum(s["piyasa"] for s in secenekler) - 1}


def birlesik_tahmin(yerel, kaynak=None, piyasa=None, agirliklar=None):
    w = {"yerel": 0.45, "kaynak": 0.20, "piyasa": 0.35}
    if agirliklar:
        w.update({k: float(v) for k, v in agirliklar.items() if k in w})
    parcalar = [(w["yerel"], yerel or {}), (w["kaynak"], kaynak), (w["piyasa"], piyasa)]
    parcalar = [(agirlik, d) for agirlik, d in parcalar if d]
    if not parcalar:
        return dict(yerel or {})
    toplam_agirlik = sum(x[0] for x in parcalar) or 1.0
    sonuc = {}
    for key in ("home", "draw", "away"):
        sonuc[key] = sum(agirlik * d.get(key, 0) for agirlik, d in parcalar) / toplam_agirlik
    sonuc = _normalize(sonuc)
    for key in ("over_2.5", "btts_yes"):
        sonuc[key] = max(0.02, min(0.98, sum(agirlik * d.get(key, 0.5) for agirlik, d in parcalar) / toplam_agirlik))
    for key, varsayilan in (("expected_home_goals", 1.4), ("expected_away_goals", 1.2)):
        sonuc[key] = max(0.1, min(6.0, sum(agirlik * d.get(key, varsayilan) for agirlik, d in parcalar) / toplam_agirlik))
    sonuc["top_scores"] = skor_olasiliklari(
        sonuc["expected_home_goals"], sonuc["expected_away_goals"], (yerel or {}).get("rho", 0.0)
    )
    sonuc["rho"] = (yerel or {}).get("rho", 0.0)
    sonuc["matches"] = (yerel or {}).get("matches", 0)
    return sonuc


class DixonColes:
    def __init__(self, xi=0.0016, iterations=60, prior=4.0, lr=0.3):
        self.xi = xi
        self.iterations = iterations
        self.prior = prior
        self.lr = lr
        self.base = 0.0
        self.home = 0.0
        self.rho = 0.0
        self.att = {}
        self.defn = {}
        self.teams = []
        self.mac_sayisi = 0

    def fit(self, matches, ref=None):
        rows = []
        for m in matches:
            try:
                hg = int(float(m.get("home_goals", "")))
                ag = int(float(m.get("away_goals", "")))
            except Exception:
                continue
            h = m.get("home_team", "")
            a = m.get("away_team", "")
            if not h or not a:
                continue
            rows.append((_tarih(m.get("match_date", "")), h, a, hg, ag))
        if not rows:
            return self
        valid = [r for r in rows if r[0] != date.min]
        ref = ref or (max(r[0] for r in valid) if valid else date.today())
        weights = [math.exp(-self.xi * max(0, (ref - r[0]).days)) for r in rows]
        teams = sorted({r[1] for r in rows} | {r[2] for r in rows})
        idx = {t: i for i, t in enumerate(teams)}
        n = len(teams)
        att = [0.0] * n
        defn = [0.0] * n
        toplam_gol = sum(r[3] + r[4] for r in rows)
        toplam_agirlik = sum(weights) or 1.0
        self.base = math.log(max(0.2, toplam_gol / (2 * toplam_agirlik)))
        self.home = 0.0
        for _ in range(self.iterations):
            gs = [0.0] * n
            gc = [0.0] * n
            egs = [0.0] * n
            egc = [0.0] * n
            ev_gol = 0.0
            ev_bek = 0.0
            for (_, h, a, hg, ag), w in zip(rows, weights):
                ih = idx[h]
                ia = idx[a]
                lam = math.exp(self.base + att[ih] + defn[ia] + self.home)
                mu = math.exp(self.base + att[ia] + defn[ih])
                gs[ih] += w * hg
                gc[ia] += w * hg
                gs[ia] += w * ag
                gc[ih] += w * ag
                egs[ih] += w * lam
                egc[ia] += w * lam
                egs[ia] += w * mu
                egc[ih] += w * mu
                ev_gol += w * hg
                ev_bek += w * lam
            for i in range(n):
                yeni_att = math.log((gs[i] + self.prior) / (egs[i] + self.prior))
                yeni_defn = math.log((gc[i] + self.prior) / (egc[i] + self.prior))
                att[i] += self.lr * (yeni_att - att[i])
                defn[i] += self.lr * (yeni_defn - defn[i])
            yeni_home = math.log((ev_gol + 2 * self.prior) / (ev_bek + 2 * self.prior))
            self.home += self.lr * (yeni_home - self.home)
            ma = sum(att) / n
            md = sum(defn) / n
            att = [v - ma for v in att]
            defn = [v - md for v in defn]
            self.base += ma + md
        self.teams = teams
        self.att = dict(zip(teams, att))
        self.defn = dict(zip(teams, defn))
        self.rho = self._rho(rows, weights, idx, att, defn)
        self.mac_sayisi = len(rows)
        return self

    def _rho(self, rows, weights, idx, att, defn):
        en_iyi = 0.0
        en_yuksek = float("-inf")
        for adim in range(-15, 11):
            rho = adim / 100.0
            toplam = 0.0
            for (_, h, a, hg, ag), w in zip(rows, weights):
                ih = idx[h]
                ia = idx[a]
                lam = math.exp(self.base + att[ih] + defn[ia] + self.home)
                mu = math.exp(self.base + att[ia] + defn[ih])
                p = _poisson(hg, lam) * _poisson(ag, mu) * _tau(hg, ag, lam, mu, rho)
                if p > 0:
                    toplam += w * math.log(p)
            if toplam > en_yuksek:
                en_yuksek = toplam
                en_iyi = rho
        return en_iyi

    def _rates(self, home, away):
        ah = self.att.get(home, 0.0)
        dh = self.defn.get(home, 0.0)
        aa = self.att.get(away, 0.0)
        da = self.defn.get(away, 0.0)
        lam = math.exp(self.base + ah + da + self.home)
        mu = math.exp(self.base + aa + dh)
        return max(0.05, min(8.0, lam)), max(0.05, min(8.0, mu))

    def predict(self, home, away):
        lam, mu = self._rates(home, away)
        tum_skorlar = skor_matrisi(lam, mu, self.rho)
        ev = ber = dep = ust = btts = 0.0
        for p, i, j in tum_skorlar:
            if i > j:
                ev += p
            elif i == j:
                ber += p
            else:
                dep += p
            if i + j >= 3:
                ust += p
            if i > 0 and j > 0:
                btts += p
        return {
            "home": ev,
            "draw": ber,
            "away": dep,
            "over_2.5": ust,
            "btts_yes": btts,
            "expected_home_goals": lam,
            "expected_away_goals": mu,
            "top_scores": [{"score": f"{i}-{j}", "p": p} for p, i, j in tum_skorlar[:8]],
            "rho": self.rho,
            "matches": self.mac_sayisi,
        }


def kaynak_olasilik(mac):
    tahminler = mac.get("model_predictions") or {}
    for key in ("dc_v2", "dc_base"):
        blok = tahminler.get(key) or {}
        kal = blok.get("calibrated") or {}
        ham = blok.get("raw") or {}
        birlesik = {**ham, **kal}
        if all(k in birlesik for k in ("home", "draw", "away")):
            return {
                "home": birlesik.get("home", 0),
                "draw": birlesik.get("draw", 0),
                "away": birlesik.get("away", 0),
                "over_2.5": birlesik.get("over_2.5", 0.5),
                "btts_yes": birlesik.get("btts_yes", 0.5),
                "expected_home_goals": birlesik.get("expected_home_goals", 1.4),
                "expected_away_goals": birlesik.get("expected_away_goals", 1.2),
                "model": blok.get("model", key),
                "data_through": blok.get("data_through", ""),
            }
    return None


def karistir(yerel, kaynak, yerel_agirlik=0.4):
    w = max(0.0, min(1.0, yerel_agirlik))
    return birlesik_tahmin(yerel, kaynak, None, {"yerel": w, "kaynak": 1 - w, "piyasa": 0})


def guven(olasilik, gecikme_gun=0, backtest=None):
    p = _normalize(olasilik)
    degerler = [p["home"], p["draw"], p["away"]]
    en_yuksek = max(degerler)
    entropi = -sum(v * math.log(v) for v in degerler if v > 0) / math.log(3)
    skor = 0.62 * en_yuksek + 0.38 * (1 - entropi)
    if gecikme_gun > 2:
        skor *= max(0.55, 1 - 0.03 * (gecikme_gun - 2))
    if backtest and backtest.get("accuracy"):
        skor *= 0.85 + 0.15 * min(1.0, backtest["accuracy"] / 0.55)
    return int(round(max(0, min(100, skor * 100))))


def geriye_donuk_test(matches, blok=4):
    rows = []
    for m in matches:
        try:
            hg = int(float(m.get("home_goals", "")))
            ag = int(float(m.get("away_goals", "")))
        except Exception:
            continue
        rows.append(m)
    if len(rows) < 120:
        return None
    boyut = max(40, len(rows) // (blok + 2))
    dogru = 0
    toplam = 0
    logloss = 0.0
    rps = 0.0
    for i in range(blok):
        bas = len(rows) - boyut * (i + 1)
        if bas < 60:
            break
        egitim = rows[:bas]
        test = rows[bas:bas + boyut]
        ref = _tarih(test[0].get("match_date", "")) if test else date.today()
        model = DixonColes().fit(egitim, ref=ref)
        for m in test:
            try:
                hg = int(float(m.get("home_goals", "")))
                ag = int(float(m.get("away_goals", "")))
            except Exception:
                continue
            p = model.predict(m.get("home_team", ""), m.get("away_team", ""))
            probs = [p["home"], p["draw"], p["away"]]
            gercek = 0 if hg > ag else (1 if hg == ag else 2)
            dogru += int(max(range(3), key=lambda k: probs[k]) == gercek)
            toplam += 1
            logloss += -math.log(max(1e-9, probs[gercek]))
            kum = 0.0
            hata = 0.0
            for k in range(2):
                kum += probs[k]
                hedef = 1.0 if gercek <= k else 0.0
                hata += (kum - hedef) ** 2
            rps += hata / 2
    if not toplam:
        return None
    return {
        "accuracy": dogru / toplam,
        "logloss": logloss / toplam,
        "rps": rps / toplam,
        "n": toplam,
    }


def durum_duzeltme(final, ev_durum=None, dep_durum=None):
    ev_risk = min(4.0, float((ev_durum or {}).get("risk", 0) or 0))
    dep_risk = min(4.0, float((dep_durum or {}).get("risk", 0) or 0))
    sonuc = dict(final)
    if ev_risk <= 0 and dep_risk <= 0:
        return sonuc, 0.0
    ev_carpan = max(0.55, 1 - 0.035 * ev_risk + 0.035 * dep_risk)
    dep_carpan = max(0.55, 1 - 0.035 * dep_risk + 0.035 * ev_risk)
    ber_carpan = max(0.7, 1 - 0.012 * (ev_risk + dep_risk))
    h = max(0.01, final.get("home", 1 / 3) * ev_carpan)
    b = max(0.01, final.get("draw", 1 / 3) * ber_carpan)
    a = max(0.01, final.get("away", 1 / 3) * dep_carpan)
    toplam = h + b + a
    sonuc["home"] = h / toplam
    sonuc["draw"] = b / toplam
    sonuc["away"] = a / toplam
    # Eskiden 2.5 üst / KG var'a sakat sayısıyla doğru orantılı sabit ekleme yapılıyordu
    # (test edilmemiş varsayım). Artık yön yalnız gol beklentisinden gelir: düzeltilmiş
    # λ/μ ile eski λ/μ'nün skor matrisi oranı birleşik değere uygulanır. Kendi
    # eksiği olan takımın golü düşer, rakibinkine bağlı olarak artar; net etki tutarlı.
    lam0 = max(0.1, final.get("expected_home_goals", 1.4))
    mu0 = max(0.1, final.get("expected_away_goals", 1.2))
    lam1, mu1 = max(0.1, lam0 * ev_carpan), max(0.1, mu0 * dep_carpan)
    rho = final.get("rho", 0.0)
    ust0, kg0, _ = _izgaradan(lam0, mu0, rho)
    ust1, kg1, skorlar = _izgaradan(lam1, mu1, rho)
    sonuc["over_2.5"] = max(0.02, min(0.98, final.get("over_2.5", 0.5) * (ust1 / max(1e-6, ust0))))
    sonuc["btts_yes"] = max(0.02, min(0.98, final.get("btts_yes", 0.5) * (kg1 / max(1e-6, kg0))))
    sonuc["expected_home_goals"] = lam1
    sonuc["expected_away_goals"] = mu1
    sonuc["top_scores"] = skorlar
    return sonuc, round(ev_risk + dep_risk, 2)
