"""Okuma alanları için kart görünümü.

Hesaplama thread'leri metin yerine "blok" listesi üretir; Kart.ciz() bunları ana
thread'de biçimli olarak çizer: başlık bantları, anahtar-değer satırları, renkli
olasılık çubukları, hizalı tablolar, form kutucukları, tıklanır bağlantılar.

Blok biçimleri (hepsi düz veri, thread'ler arası güvenle taşınır):
  ("baslik", metin, [alt_metin])          büyük başlık (maç / takım adı)
  ("bolum", metin)                        koyu bant: bölüm başlığı
  ("kv", [(etiket, deger), ...])          hizalı anahtar-değer satırları
  ("olasilik", ev_ad, dep_ad, p_ev, p_ber, p_dep)   üçlü renkli çubuk
  ("oran_cubuk", [(etiket, p), ...])      tek yüzdeli yatay çubuklar
  ("tablo", basliklar, satirlar, [vurgu_indeksleri], [hizalar])
  ("form", etiket, "GBMGG")               son maç kutucukları
  ("uyari", metin) / ("bilgi", metin) / ("not", metin)
  ("liste", [metin, ...])                 madde işaretli
  ("baglanti", [(ad, url), ...])
  ("bosluk",)
"""
import tkinter as tk
import webbrowser

ZEMIN = "#f8fafc"
KART = "#ffffff"
YAZI = "#0f172a"
SOLUK = "#64748b"
CIZGI = "#e2e8f0"
EV = "#2563eb"
BER = "#94a3b8"
DEP = "#ea580c"
YESIL = "#16a34a"
KIRMIZI = "#dc2626"

FORM_RENK = {"G": YESIL, "B": "#a3a3a3", "M": KIRMIZI}
FORM_CEVIR = {"W": "G", "D": "B", "L": "M"}


def yuzde0(v):
    try:
        return f"%{float(v) * 100:.0f}"
    except Exception:
        return "-"


def form_turkce(s):
    """'WDLWW' / 'W-D-L' / 'GBM' -> 'GBMGG'."""
    out = []
    for ch in str(s or "").upper():
        ch = FORM_CEVIR.get(ch, ch)
        if ch in FORM_RENK:
            out.append(ch)
    return "".join(out)


def amerikan_ondalik(o):
    """ESPN Amerikan oranı (-150 / +300) -> ondalık oran (1,67 / 4,00)."""
    try:
        v = float(str(o).replace("+", ""))
    except Exception:
        return "-"
    if v == 0:
        return "-"
    d = 1 + (v / 100 if v > 0 else 100 / abs(v))
    return f"{d:.2f}".replace(".", ",")


class Kart:
    """tk.Text üzerine kurulu, salt okunur kart görünümü."""

    def __init__(self, ust, **kw):
        cerceve = tk.Frame(ust, bg=ZEMIN)
        self.cerceve = cerceve
        self.metin = tk.Text(cerceve, wrap="word", bg=KART, fg=YAZI, relief="flat", padx=14, pady=10,
                             font=("Segoe UI", 10), cursor="arrow", highlightthickness=0, **kw)
        kay = tk.Scrollbar(cerceve, orient="vertical", command=self.metin.yview)
        self.metin.configure(yscrollcommand=kay.set)
        kay.pack(side="right", fill="y")
        self.metin.pack(side="left", fill="both", expand=True)
        self._pencereler = []
        self._link_say = 0
        t = self.metin
        t.tag_configure("baslik", font=("Segoe UI Semibold", 15), spacing1=4, spacing3=2)
        t.tag_configure("altbaslik", font=("Segoe UI", 10), foreground=SOLUK, spacing3=6)
        t.tag_configure("bolum", font=("Segoe UI Semibold", 10), foreground="#ffffff", background="#334155",
                        spacing1=12, spacing3=6, lmargin1=0, lmargin2=0)
        t.tag_configure("etiket", foreground=SOLUK, font=("Segoe UI", 10))
        t.tag_configure("deger", font=("Segoe UI Semibold", 10))
        t.tag_configure("kv", tabs=("150",), spacing1=2, spacing3=2, lmargin1=4, lmargin2=154)
        t.tag_configure("not", foreground=SOLUK, font=("Segoe UI", 9, "italic"), spacing1=4, spacing3=4)
        t.tag_configure("bilgi", foreground="#1e40af", background="#eff6ff", spacing1=4, spacing3=4,
                        lmargin1=6, lmargin2=6)
        t.tag_configure("uyari", foreground="#9a3412", background="#fff7ed", spacing1=4, spacing3=4,
                        lmargin1=6, lmargin2=6)
        t.tag_configure("madde", lmargin1=10, lmargin2=24, spacing1=1, spacing3=1)
        t.tag_configure("tbaslik", font=("Segoe UI Semibold", 9), foreground="#334155", background="#e2e8f0",
                        spacing1=3, spacing3=3)
        t.tag_configure("tsatir", font=("Segoe UI", 9), spacing1=2, spacing3=2)
        t.tag_configure("tzebra", background="#f1f5f9")
        t.tag_configure("tvurgu", background="#dbeafe", font=("Segoe UI Semibold", 9))
        t.tag_configure("link", foreground=EV, underline=True)
        t.tag_bind("link", "<Enter>", lambda e: t.configure(cursor="hand2"))
        t.tag_bind("link", "<Leave>", lambda e: t.configure(cursor="arrow"))
        t.configure(state="disabled")

    def pack(self, **kw):
        self.cerceve.pack(**kw)

    # --- çizim --------------------------------------------------------------
    def temizle(self):
        t = self.metin
        t.configure(state="normal")
        t.delete("1.0", "end")
        for w in self._pencereler:
            try:
                w.destroy()
            except Exception:
                pass
        self._pencereler = []
        t.configure(state="disabled")

    def yazi(self, metin, stil="not"):
        self.ciz([("baslik", metin)] if stil == "baslik" else [(stil, metin)])

    def ciz(self, bloklar):
        self.temizle()
        t = self.metin
        t.configure(state="normal")
        for b in bloklar:
            try:
                getattr(self, "_" + b[0])(*b[1:])
            except Exception as exc:  # bir blok bozuksa ekranın kalanı yine çizilsin
                t.insert("end", f"[{b[0]} çizilemedi: {exc}]\n", "not")
        t.configure(state="disabled")
        t.yview_moveto(0)

    def _genislik(self, varsayilan=440):
        w = self.metin.winfo_width()
        return max(280, (w if w > 50 else varsayilan + 40) - 50)

    def _gom(self, widget):
        self._pencereler.append(widget)
        self.metin.window_create("end", window=widget)

    def _baslik(self, metin, alt=None):
        self.metin.insert("end", metin + "\n", "baslik")
        if alt:
            self.metin.insert("end", alt + "\n", "altbaslik")

    def _bolum(self, metin):
        self.metin.insert("end", "  " + metin.upper() + "\n", "bolum")

    def _kv(self, ciftler):
        for etiket, deger in ciftler:
            self.metin.insert("end", f"{etiket}\t", ("kv", "etiket"))
            self.metin.insert("end", f"{deger}\n", ("kv", "deger"))

    def _not(self, metin):
        self.metin.insert("end", metin + "\n", "not")

    def _bilgi(self, metin):
        self.metin.insert("end", "ⓘ " + metin + "\n", "bilgi")

    def _uyari(self, metin):
        self.metin.insert("end", "⚠ " + metin + "\n", "uyari")

    def _bosluk(self):
        self.metin.insert("end", "\n")

    def _liste(self, maddeler):
        for m in maddeler:
            self.metin.insert("end", "•  " + str(m) + "\n", "madde")

    def _baglanti(self, ciftler):
        for ad, url in ciftler:
            if not url:
                continue
            self._link_say += 1
            etiket = f"link{self._link_say}"
            self.metin.insert("end", "•  ", "madde")
            self.metin.insert("end", ad, ("madde", "link", etiket))
            self.metin.insert("end", "\n", "madde")
            self.metin.tag_bind(etiket, "<Button-1>", lambda e, u=url: webbrowser.open(u))

    def _olasilik(self, ev_ad, dep_ad, p_ev, p_ber, p_dep):
        gen = self._genislik()
        c = tk.Canvas(self.metin, width=gen, height=48, bg=KART, highlightthickness=0)
        x = 0
        for p, renk in ((p_ev, EV), (p_ber, BER), (p_dep, DEP)):
            w = max(0, round(gen * (p or 0)))
            c.create_rectangle(x, 22, x + w, 44, fill=renk, outline=KART, width=1)
            if w >= 30:
                c.create_text(x + w / 2, 33, text=yuzde0(p), fill="#ffffff", font=("Segoe UI Semibold", 10))
            else:  # dilim yazıya dar: yüzdeyi çubuğun altına yaz
                c.create_text(x + w / 2, 47, text=yuzde0(p), fill=renk, font=("Segoe UI", 8), anchor="s")
            x += w
        c.create_text(0, 10, text=f"{ev_ad} kazanır", anchor="w", fill=EV, font=("Segoe UI Semibold", 9))
        c.create_text(gen / 2, 10, text="Beraberlik", anchor="center", fill="#475569", font=("Segoe UI Semibold", 9))
        c.create_text(gen, 10, text=f"{dep_ad} kazanır", anchor="e", fill=DEP, font=("Segoe UI Semibold", 9))
        self._gom(c)
        self.metin.insert("end", "\n")

    def _oran_cubuk(self, satirlar):
        gen = min(self._genislik(), 460)
        etiket_g = 170
        c = tk.Canvas(self.metin, width=gen, height=24 * len(satirlar), bg=KART, highlightthickness=0)
        cubuk = gen - etiket_g - 48
        for i, (etiket, p) in enumerate(satirlar):
            y = 12 + 24 * i
            p = max(0.0, min(1.0, p or 0))
            c.create_text(0, y, text=etiket, anchor="w", fill="#334155", font=("Segoe UI", 9))
            c.create_rectangle(etiket_g, y - 7, etiket_g + cubuk, y + 7, fill="#e2e8f0", outline="")
            renk = YESIL if p >= 0.55 else (BER if p >= 0.45 else "#f59e0b")
            c.create_rectangle(etiket_g, y - 7, etiket_g + cubuk * p, y + 7, fill=renk, outline="")
            c.create_text(gen, y, text=yuzde0(p), anchor="e", fill=YAZI, font=("Segoe UI Semibold", 9))
        self._gom(c)
        self.metin.insert("end", "\n")

    ROZET = {"iyi": ("#dcfce7", "#166534", YESIL), "orta": ("#fef3c7", "#92400e", "#f59e0b"),
             "kotu": ("#fee2e2", "#991b1b", KIRMIZI), "bos": ("#f1f5f9", "#475569", BER)}

    def _durum_kart(self, ad, durum, sinif, aciklama, olcumler, dipnot=""):
        """Kaynak kartı: solda renkli şerit, başlık + durum rozeti, ölçüm ızgarası."""
        zemin, yazi, serit = self.ROZET.get(sinif, self.ROZET["bos"])
        gen = self._genislik()
        kart = tk.Frame(self.metin, bg=KART, highlightbackground=CIZGI, highlightthickness=1, width=gen)
        tk.Frame(kart, bg=serit, width=6).pack(side="left", fill="y")
        ic = tk.Frame(kart, bg=KART, padx=10, pady=6)
        ic.pack(side="left", fill="both", expand=True)
        ust = tk.Frame(ic, bg=KART)
        ust.pack(fill="x")
        tk.Label(ust, text=ad, bg=KART, fg=YAZI, font=("Segoe UI Semibold", 11)).pack(side="left")
        tk.Label(ust, text=f" {durum} ", bg=zemin, fg=yazi, font=("Segoe UI Semibold", 9)).pack(side="left", padx=8)
        tk.Label(ic, text=aciklama, bg=KART, fg=SOLUK, font=("Segoe UI", 9), anchor="w").pack(fill="x")
        # Kartı metin alanının genişliğine yay (yoksa içerik kadar dar kalıyor)
        tk.Frame(ic, bg=KART, width=gen - 30, height=1).pack(anchor="w")
        izgara = tk.Frame(ic, bg=KART)
        izgara.pack(fill="x", pady=(4, 0))
        for i, (etiket, deger) in enumerate(olcumler):
            r, c = divmod(i, 6)
            izgara.columnconfigure(c, weight=1)
            hucre = tk.Frame(izgara, bg=KART)
            hucre.grid(row=r, column=c, sticky="w", padx=(0, 14), pady=1)
            tk.Label(hucre, text=etiket, bg=KART, fg=SOLUK, font=("Segoe UI", 8)).pack(anchor="w")
            tk.Label(hucre, text=deger, bg=KART, fg=YAZI, font=("Segoe UI Semibold", 10)).pack(anchor="w")
        if dipnot:
            tk.Label(ic, text=dipnot, bg=KART, fg="#9a3412", font=("Segoe UI", 8), anchor="w", justify="left",
                     wraplength=max(200, gen - 40)).pack(fill="x", pady=(4, 0))
        self._gom(kart)
        self.metin.insert("end", "\n")
        self.metin.insert("end", " \n", "kartarasi")
        self.metin.tag_configure("kartarasi", font=("Segoe UI", 3))

    def _form(self, etiket, harfler):
        harfler = form_turkce(harfler)
        if not harfler:
            return
        self.metin.insert("end", f"{etiket}\t", ("kv", "etiket"))
        if not harfler:
            self.metin.insert("end", "-\n", ("kv", "deger"))
            return
        c = tk.Canvas(self.metin, width=22 * len(harfler), height=20, bg=KART, highlightthickness=0)
        for i, h in enumerate(harfler):
            c.create_rectangle(i * 22, 1, i * 22 + 19, 19, fill=FORM_RENK[h], outline="")
            c.create_text(i * 22 + 10, 10, text=h, fill="#ffffff", font=("Segoe UI Semibold", 9))
        self._gom(c)
        self.metin.insert("end", "\n", "kv")

    def _tablo(self, basliklar, satirlar, vurgu=(), hizalar=None):
        """Sekme durakları sütun genişliğinden hesaplanır; ilk sütun sola, diğerleri ortaya."""
        import tkinter.font as tkfont
        f = tkfont.Font(family="Segoe UI", size=9)
        fb = tkfont.Font(family="Segoe UI Semibold", size=9)
        n = len(basliklar)
        genis = [fb.measure(str(b)) for b in basliklar]
        for s in satirlar:
            for i in range(min(n, len(s))):
                genis[i] = max(genis[i], f.measure(str(s[i])))
        hizalar = hizalar or (["left"] + ["center"] * (n - 1))
        duraklar, x = [], 6
        for i in range(n):
            w = genis[i] + 18
            if i > 0:
                if hizalar[i] == "center":
                    duraklar += [x + w // 2, "center"]
                elif hizalar[i] == "right":
                    duraklar += [x + w - 6, "right"]
                else:
                    duraklar += [x, "left"]
            x += w
        etiket = f"tab{len(self._pencereler)}_{id(satirlar)}"
        # wrap=none: dar panelde tablo satırı alt satıra kırılıp sütunları kaydırmasın
        self.metin.tag_configure(etiket, tabs=tuple(duraklar), lmargin1=6, lmargin2=6, wrap="none")

        def satir(degerler, stiller):
            hucre = [str(v) for v in degerler] + [""] * (n - len(degerler))
            self.metin.insert("end", "\t".join(hucre[:n]) + "\n", (etiket, *stiller))

        satir(basliklar, ("tbaslik",))
        for i, s in enumerate(satirlar):
            st = ["tsatir"]
            if i in vurgu:
                st.append("tvurgu")
            elif i % 2:
                st.append("tzebra")
            satir(s, st)
