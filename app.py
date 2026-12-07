import pickle
import queue
import re
import threading
import time
import traceback
from datetime import date, datetime, timedelta

import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk

import webbrowser

import akis
import gorunum
import kupon
import model
import saglik
import veri
from gorunum import yuzde0


def yuzde(v):
    return f"%{v * 100:.1f}"


def guven_etiketi(v):
    if v >= 70:
        return "Yüksek"
    if v >= 50:
        return "Orta"
    return "Düşük"


def risk_etiketi(v):
    if v >= 2.5:
        return "Yüksek risk"
    if v >= 1.0:
        return "Orta risk"
    if v > 0:
        return "Düşük risk"
    return "Normal"


IDDAA_URL = "https://www.iddaa.com/"
IDDAA_PROGRAM = "https://www.iddaa.com/program/futbol"
# iddaa araması alt dize arıyor: "FC Barcelona" bulunmaz, "Barcelona" bulunur; aksan sorun değil
_IDDAA_GENEL = {"fc", "cf", "afc", "sc", "sk", "ac", "as", "cd", "ud", "sd", "sv", "fk", "jk", "bk", "if",
                "ss", "us", "rc", "rcd", "ca", "cp", "sl", "kv", "ksv", "vfb", "vfl", "tsg", "fsv", "bv", "fsk",
                "club", "de", "da", "do", "la", "el", "the", "city", "united", "town", "sporting"}


def iddaa_arama_kelimesi(ad):
    """Takım adından iddaa aramasına uygun tek kelime: genel ekler ve sayılar atılır, en uzunu alınır."""
    kelimeler = [k for k in re.split(r"[\s\-./]+", str(ad or "")) if k]
    secilen = [k for k in kelimeler if k.lower() not in _IDDAA_GENEL and not k.isdigit() and len(k) > 1]
    if not secilen:
        secilen = [k for k in kelimeler if not k.isdigit()] or kelimeler
    # "PSV Eindhoven" iddaa'da "PSV": 3+ harfli büyük harf kısaltma varsa o daha güvenilir
    kisaltma = [k for k in secilen if len(k) >= 3 and k.isupper() and k.isalpha()]
    if kisaltma:
        return kisaltma[0]
    return max(secilen, key=len) if secilen else ""


def iddaa_arama_url(ad):
    from urllib.parse import quote
    kelime = iddaa_arama_kelimesi(ad)
    return f"{IDDAA_PROGRAM}?searchTerm={quote(kelime)}" if kelime else IDDAA_PROGRAM


def deger_kisa(dg):
    """Liste hücresi: en değerli seçim, örn. '+%8 · 1' / '−%3 · X'; oran yoksa '-'."""
    if not dg:
        return "-"
    e = dg["en_iyi"]
    isaret = "+" if e["deger"] >= 0 else "−"
    return f"{isaret}%{abs(e['deger']) * 100:.0f} · {e['etiket']}"


def p_deger(s):
    try:
        return float(str(s).replace("%", "").strip())
    except Exception:
        return 0.0


def tarih_kisa(md, saat=""):
    """Liste için: 'Cmt 06.12 21:00'"""
    try:
        d = date.fromisoformat(str(md)[:10])
        return f"{GUNLER[d.weekday()]} {d:%d.%m} {saat or ''}".strip()
    except Exception:
        return str(md)[:10]


GUNLER = ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"]


def tarih_tr(md, saat=""):
    """'2026-12-06', '21:00' -> 'Paz 06.12.2026 · 21:00'"""
    try:
        d = date.fromisoformat(str(md)[:10])
        metin = f"{GUNLER[d.weekday()]} {d:%d.%m.%Y}"
    except Exception:
        metin = str(md)[:10]
    return f"{metin} · {saat}" if saat else metin


def slug_yap(ad):
    return re.sub(r"[^a-z0-9]+", "-", str(ad).lower()).strip("-")


class Uygulama:
    def __init__(self, kok):
        self.kok = kok
        self.kuyruk = queue.Queue()
        self.tahminler = []
        self.modeller = {}
        self._model_kilit = threading.Lock()      # kilitler sözlüğünü korur
        self._lig_kilitleri = {}                   # lig -> Lock: aynı lig iki kez eğitilmesin
        self._yenile_job = None                    # bekleyen (debounce) yenileme
        self._yenile_nesil = 0                     # eski hesap sonuçlarını atmak için sayaç
        self.backtestler = {}
        # Otomatik takip (aşama 3): iş adı -> son çalışma (time.monotonic)
        self._veri_kilit = threading.Lock()        # ilk yükleme / güncelleme / takip çakışmasın
        self._takip_son = {}
        self._takip_calisiyor = False
        self._ilk_bitti = False
        self._olay_satirlari = {}
        self.durum_cache = {}
        self.puan_cache = {}
        self._puan_lig = ""
        self._puan_satirlar = []
        veri.db_say()
        self.db_sayisi = veri.veri_imzasi()
        self.lig_harita = {"Tümü": ""}
        self.lig_sayilari = {}
        self.secili = None
        self.siralama = ("Tarih", False)
        self.kolonlar = []
        self.kok.title("Futbol Tahmin Merkezi - Avrupa ve Türkiye Ligleri")
        self.kok.geometry("1480x900")
        self._stil()
        self._arayuz()
        self.kok.after(30, self._kuyruk_isle)
        threading.Thread(target=self._ilk_yukleme, daemon=True).start()

    def _stil(self):
        stil = ttk.Style(self.kok)
        try:
            stil.theme_use("clam")
        except Exception:
            pass
        stil.configure(".", font=("Segoe UI", 9))
        stil.configure("Treeview", rowheight=27, font=("Segoe UI", 9), background="#ffffff", fieldbackground="#ffffff")
        stil.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"), background="#e2e8f0")
        stil.map("Treeview", background=[("selected", "#2563eb")], foreground=[("selected", "#ffffff")])
        stil.configure("TButton", padding=(9, 4))
        stil.configure("TLabelframe.Label", font=("Segoe UI", 9, "bold"))

    def _arayuz(self):
        baslik = tk.Frame(self.kok, bg="#0f172a")
        baslik.pack(fill="x")
        tk.Label(
            baslik, text="FUTBOL TAHMİN MERKEZİ", bg="#0f172a", fg="#ffffff",
            font=("Segoe UI", 15, "bold"), padx=14, pady=9,
        ).pack(side="left")
        tk.Label(
            baslik, text="ESPN · OpenLigaDB · Wikipedia · TheSportsDB · football-charts · sakat/ceza riski",
            bg="#0f172a", fg="#94a3b8", font=("Segoe UI", 9), padx=10, pady=9,
        ).pack(side="left", anchor="s")

        ust = ttk.Frame(self.kok, padding=(10, 8))
        ust.pack(fill="x")
        ttk.Button(ust, text="Filtreler", command=self._filtre_ac_kapat).grid(row=0, column=0, padx=(0, 6))
        ttk.Button(ust, text="Tahminleri Yenile", command=self._yenile).grid(row=0, column=1, padx=(0, 6))
        ttk.Button(ust, text="Verileri Güncelle", command=self._veri_guncelle).grid(row=0, column=2, padx=(0, 6))
        ttk.Button(ust, text="Backtest", command=self._backtest).grid(row=0, column=3, padx=(0, 6))
        self.esleme_btn_var = tk.StringVar(value="Takım Eşleme")
        ttk.Button(ust, textvariable=self.esleme_btn_var, command=self._esleme_penceresi).grid(row=0, column=4)
        self.saglik_btn_var = tk.StringVar(value="Kaynak Sağlığı")
        ttk.Button(ust, textvariable=self.saglik_btn_var, command=self._saglik_penceresi).grid(row=0, column=7, padx=(18, 0))
        self.takip_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(ust, text="Otomatik takip", variable=self.takip_var,
                        command=self._takip_degisti).grid(row=0, column=5, padx=(18, 6))
        self.takip_bilgi_var = tk.StringVar(value="ilk yükleme bekleniyor")
        ttk.Label(ust, textvariable=self.takip_bilgi_var, foreground="#475569").grid(row=0, column=6)

        self.filtre_frame = ttk.LabelFrame(self.kok, text="Filtreler", padding=(10, 8))
        self.filtre_frame.pack(fill="x", padx=10, pady=(0, 6))

        ttk.Label(self.filtre_frame, text="Lig ara:").grid(row=0, column=0, padx=(0, 4))
        self.lig_arama_var = tk.StringVar()
        self.lig_arama = ttk.Entry(self.filtre_frame, textvariable=self.lig_arama_var, width=18)
        self.lig_arama.grid(row=0, column=1, padx=(0, 10))
        self.lig_arama.bind("<KeyRelease>", lambda e: self._lig_arama())

        ttk.Label(self.filtre_frame, text="Lig:").grid(row=0, column=2, padx=(0, 4))
        self.lig_var = tk.StringVar(value="Tümü")
        self.lig_combo = ttk.Combobox(self.filtre_frame, textvariable=self.lig_var, width=34, state="readonly")
        self.lig_combo["values"] = ["Tümü"]
        self.lig_combo.grid(row=0, column=3, padx=(0, 10))
        self.lig_combo.bind("<<ComboboxSelected>>", lambda e: self._secim_degisti())

        ttk.Label(self.filtre_frame, text="Takım:").grid(row=0, column=4, padx=(0, 4))
        self.takim_var = tk.StringVar(value="")
        self.takim_combo = ttk.Combobox(self.filtre_frame, textvariable=self.takim_var, width=22)
        self.takim_combo.grid(row=0, column=5, padx=(0, 10))
        self.takim_combo.bind("<<ComboboxSelected>>", lambda e: self._yenile())

        ttk.Label(self.filtre_frame, text="Ara:").grid(row=0, column=6, padx=(0, 4))
        self.arama_var = tk.StringVar()
        ttk.Entry(self.filtre_frame, textvariable=self.arama_var, width=18).grid(row=0, column=7, padx=(0, 10))
        self.arama_var.trace_add("write", lambda *a: self._yenile_planla(300))

        self.aktif_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(self.filtre_frame, text="Aktif ligler", variable=self.aktif_var, command=self._aktif_degisti).grid(row=0, column=8, padx=(0, 10))
        ttk.Button(self.filtre_frame, text="Uygula", command=self._yenile).grid(row=0, column=9, padx=(0, 6))
        ttk.Button(self.filtre_frame, text="Temizle", command=self._filtre_temizle).grid(row=0, column=10)

        ttk.Label(self.filtre_frame, text="Tarih:").grid(row=1, column=0, padx=(0, 4), pady=(8, 0))
        self.tarih_var = tk.StringVar(value="Bu hafta")
        self.tarih_combo = ttk.Combobox(
            self.filtre_frame, textvariable=self.tarih_var, width=14, state="readonly",
            values=["Tümü", "Bugün", "Yarın", "Bu hafta", "Özel"],
        )
        self.tarih_combo.grid(row=1, column=1, padx=(0, 10), pady=(8, 0))
        self.tarih_combo.bind("<<ComboboxSelected>>", lambda e: self._tarih_alanlari())

        ttk.Label(self.filtre_frame, text="Başlangıç:").grid(row=1, column=2, padx=(0, 4), pady=(8, 0))
        self.bas_var = tk.StringVar()
        self.bas_entry = ttk.Entry(self.filtre_frame, textvariable=self.bas_var, width=12, state="disabled")
        self.bas_entry.grid(row=1, column=3, padx=(0, 10), pady=(8, 0))

        ttk.Label(self.filtre_frame, text="Bitiş:").grid(row=1, column=4, padx=(0, 4), pady=(8, 0))
        self.bit_var = tk.StringVar()
        self.bit_entry = ttk.Entry(self.filtre_frame, textvariable=self.bit_var, width=12, state="disabled")
        self.bit_entry.grid(row=1, column=5, padx=(0, 10), pady=(8, 0))

        ttk.Label(self.filtre_frame, text="Min güven:").grid(row=1, column=6, padx=(0, 4), pady=(8, 0))
        self.min_guven_var = tk.IntVar(value=0)
        ttk.Scale(self.filtre_frame, from_=0, to=100, variable=self.min_guven_var, length=130).grid(row=1, column=7, padx=(0, 10), pady=(8, 0))

        ttk.Label(self.filtre_frame, text="Sonuç:").grid(row=1, column=8, padx=(0, 4), pady=(8, 0))
        self.sonuc_var = tk.StringVar(value="Tümü")
        ttk.Combobox(
            self.filtre_frame, textvariable=self.sonuc_var, width=16, state="readonly",
            values=["Tümü", "Ev favorisi", "X favorisi", "Dep favorisi", "2,5 üst", "KG var"],
        ).grid(row=1, column=9, padx=(0, 10), pady=(8, 0))

        ttk.Label(self.filtre_frame, text="Kaynak:").grid(row=1, column=10, padx=(0, 4), pady=(8, 0))
        self.kaynak_var = tk.StringVar(value="Tümü")
        ttk.Combobox(
            self.filtre_frame, textvariable=self.kaynak_var, width=16, state="readonly",
            values=["Tümü", "football-charts", "OpenFootball", "OpenLigaDB", "TheSportsDB", "ESPN"],
        ).grid(row=1, column=11, pady=(8, 0))

        self.degerli_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(self.filtre_frame, text="Yalnız değerli (+%5)", variable=self.degerli_var,
                        command=self._yenile_planla).grid(row=1, column=12, padx=(10, 0), pady=(8, 0))

        self._kart_seridi()

        ana = ttk.PanedWindow(self.kok, orient="horizontal")
        self.ana = ana
        ana.pack(fill="both", expand=True, padx=10, pady=8)
        sol = ttk.Frame(ana)
        sag = ttk.Frame(ana)
        ana.add(sol, weight=3)
        ana.add(sag, weight=2)

        self.kolonlar = [
            ("Tarih", 118), ("Lig", 160), ("Ev Sahibi", 145), ("Deplasman", 145),
            ("1", 58), ("X", 58), ("2", 58), ("Skor", 92), ("O2.5", 62),
            ("Değer", 90), ("Güven", 92), ("Durum", 96), ("Kaynak", 95),
        ]
        # Sütun kimlikleri sıralama kodunda kullanılıyor; ekranda Türkçe, açıklayıcı başlık görünür
        self.kolon_basliklari = {"1": "1 (Ev)", "X": "X (Ber.)", "2": "2 (Dep)", "Skor": "Olası skor",
                                 "O2.5": "2,5 Üst", "Durum": "Eksik riski"}
        self.tree = ttk.Treeview(sol, columns=[c[0] for c in self.kolonlar], show="headings", height=22)
        for baslik, genislik in self.kolonlar:
            self.tree.heading(baslik, text=self.kolon_basliklari.get(baslik, baslik),
                              command=lambda c=baslik: self._siralama_yap(c))
            self.tree.column(baslik, width=genislik, anchor="center")
        self.tree.column("Ev Sahibi", anchor="w")
        self.tree.column("Deplasman", anchor="w")
        self.tree.pack(fill="both", expand=True, side="left")
        kaydirma = ttk.Scrollbar(sol, orient="vertical", command=self.tree.yview)
        kaydirma.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=kaydirma.set)
        self.tree.bind("<<TreeviewSelect>>", self._secim)
        self.tree.bind("<Double-1>", lambda e: self._detay_goster())
        self.tree.tag_configure("yuksek", background="#edf7ed")
        self.tree.tag_configure("riskli", background="#fff4e5")
        self.tree.tag_configure("dusuk", foreground="#475569")   # düşük güven: soluk yazı, renk yok
        self.tree.tag_configure("tanimsiz", foreground="#94a3b8")
        self.tree.tag_configure("degerli", background="#e0f2fe")   # model piyasadan +%5 fazla görüyor

        defter = ttk.Notebook(sag)
        defter.pack(fill="both", expand=True)
        detay_sekme = ttk.Frame(defter, padding=4)
        puan_sekme = ttk.Frame(defter, padding=4)
        kaynak_sekme = ttk.Frame(defter, padding=4)
        takim_sekme = ttk.Frame(defter, padding=4)
        defter.add(detay_sekme, text="Maç")
        defter.add(puan_sekme, text="Puan Durumu")
        defter.add(kaynak_sekme, text="Kaynaklar")
        defter.add(takim_sekme, text="Takım")
        self.olay_sekme = ttk.Frame(defter, padding=4)
        self.karne_sekme = ttk.Frame(defter, padding=4)
        defter.add(self.olay_sekme, text="Gelişmeler")
        defter.add(self.karne_sekme, text="Karne")
        self.kupon_sekme = ttk.Frame(defter, padding=4)
        defter.add(self.kupon_sekme, text="Kupon Kontrol")
        self.defter = defter
        self._olay_arayuz(self.olay_sekme)
        self._karne_arayuz(self.karne_sekme)
        self._kupon_arayuz(self.kupon_sekme)

        self.detay = gorunum.Kart(detay_sekme)
        self.detay.pack(fill="both", expand=True)
        self.detay.yazi("Ayrıntı için soldaki listeden bir maç seçin; çift tıklayınca kadro ve istatistikler de gelir.", "bilgi")

        self.takim_bilgi = tk.StringVar(value="Puan durumundan bir takıma tıklayın.")
        ttk.Label(takim_sekme, textvariable=self.takim_bilgi).pack(anchor="w", pady=(0, 4))
        self.takim_metin = gorunum.Kart(takim_sekme)
        self.takim_metin.pack(fill="both", expand=True)
        self.takim_metin.yazi("Takım detayı için Puan Durumu sekmesinden bir takım seçin.", "bilgi")

        self.puan_bilgi = tk.StringVar(value="Lig seçildiğinde puan durumu yüklenir.")
        ttk.Label(puan_sekme, textvariable=self.puan_bilgi).pack(anchor="w", pady=(0, 4))
        puan_kolonlari = [("Sıra", 40), ("Takım", 160), ("O", 34), ("G", 34), ("B", 34), ("M", 34), ("AG", 38), ("YG", 38), ("AV", 40), ("Puan", 46), ("Son 5", 96)]
        self.puan_tree = ttk.Treeview(puan_sekme, columns=[c[0] for c in puan_kolonlari], show="headings", height=18)
        for ad, genislik in puan_kolonlari:
            self.puan_tree.heading(ad, text=ad)
            self.puan_tree.column(ad, width=genislik, anchor="center")
        self.puan_tree.column("Takım", anchor="w")
        self.puan_tree.pack(fill="both", expand=True)
        self.puan_tree.tag_configure("avrupa", background="#e8f5e9")
        self.puan_tree.tag_configure("dusme", background="#ffebee")
        self.puan_tree.bind("<<TreeviewSelect>>", self._puan_secim)
        self.puan_tree.bind("<Double-1>", self._puan_detay_ac)
        ttk.Label(
            puan_sekme,
            text="O: oynanan · G: galibiyet · B: beraberlik · M: mağlubiyet · AG: atılan gol · YG: yenilen gol · AV: averaj\n"
                 "Takıma tıklayınca Takım Detayı sekmesi açılır; çift tıklayınca ayrı pencere açılır.",
            foreground="#64748b",
        ).pack(anchor="w", pady=(4, 0))

        kaynak_kolonlari = [("Kaynak", 128), ("Ev", 42), ("Ber.", 42), ("Dep.", 42), ("Olası skor", 70), ("2,5 Üst", 54), ("KG Var", 52), ("Ağırlık", 54)]
        self.kaynak_tree = ttk.Treeview(kaynak_sekme, columns=[c[0] for c in kaynak_kolonlari], show="headings", height=18)
        for ad, genislik in kaynak_kolonlari:
            self.kaynak_tree.heading(ad, text=ad)
            self.kaynak_tree.column(ad, width=genislik, anchor="center")
        self.kaynak_tree.column("Kaynak", anchor="w")
        self.kaynak_tree.pack(fill="both", expand=True)
        self.kaynak_tree.tag_configure("birlesik", background="#e0f2fe")
        ttk.Label(
            kaynak_sekme,
            text="Her kaynak ayrı hesaplanır; son satırdaki birleşik tahmin ağırlıklı ortalamadır.\n"
                 "Ev / Ber. / Dep.: ev sahibi kazanır / beraberlik / deplasman kazanır.\n"
                 "KG Var: iki takımın da gol atması · 2,5 Üst: maçta 3 ve daha fazla gol.",
            foreground="#64748b",
        ).pack(anchor="w", pady=(6, 0))

        alt = ttk.Frame(self.kok, padding=(10, 6))
        alt.pack(fill="x")
        self.durum_var = tk.StringVar(value="Başlatılıyor...")
        self.kota_var = tk.StringVar(value="API kotası: -")
        ttk.Label(alt, textvariable=self.durum_var).pack(side="left")
        ttk.Label(alt, textvariable=self.kota_var).pack(side="left", padx=(20, 0))
        self.veri_var = tk.StringVar(value="")
        ttk.Label(alt, textvariable=self.veri_var, foreground="#475569").pack(side="left", padx=(20, 0))
        self.progress = ttk.Progressbar(alt, mode="determinate", length=240)
        self.progress.pack(side="right")

    def _kuyruk_isle(self):
        while True:
            try:
                tur, parca = self.kuyruk.get_nowait()
            except queue.Empty:
                break
            if tur == "progress":
                self.progress["value"] = parca[0]
                self.durum_var.set(parca[1])
            elif tur == "durum":
                self.durum_var.set(parca)
            elif tur == "yenile":
                self._yenile()
            elif tur == "uyari":
                veri.log.warning("arayüz uyarısı: %s", parca)
                self.durum_var.set(str(parca).splitlines()[0] if parca else "")
            elif tur == "hata":
                veri.log.error("arayüz hatası: %s", parca)
                messagebox.showerror("Hata", parca)
                self.durum_var.set("Hata oluştu")
            elif tur == "takip_baslat":
                self._takip_baslat()
                threading.Thread(target=lambda: self.kuyruk.put(("saglik_ozet", saglik.ozet(24))),
                                 daemon=True).start()
                self._olaylari_yukle()
                self._karne_yukle()
            elif tur == "takip_bitti":
                yeni_olay, tahmin_yenile = parca
                self._olaylari_yukle()
                self._karne_yukle()
                self._takip_bilgi_guncelle()
                if yeni_olay:
                    self.durum_var.set(f"Otomatik takip: {yeni_olay} yeni gelişme")
                self._kartlari_guncelle()
                if tahmin_yenile:
                    self._yenile_planla(500)
            elif tur == "ligler":
                self.lig_sayilari = veri.lig_fikstur_sayilari()
                self._ligleri_doldur(parca)
            elif tur == "tahminler":
                nesil, liste = parca
                # Daha yeni bir yenileme başladıysa eski hesabın sonucu ekrana yazılmaz
                if nesil is None or nesil == self._yenile_nesil:
                    self.tahminler = liste
                    self.secili = None
                    self._tahminleri_goster()
                    self._kartlari_guncelle()
            elif tur == "kupon_karne":
                self._karne_yukle()
            elif tur == "kupon":
                self.kupon_kart.ciz(parca)
                self.kupon_dugme.state(["!disabled"])
            elif tur == "detay":
                if isinstance(parca, list):
                    self.detay.ciz(parca)
                else:
                    self.detay.yazi(str(parca), "bilgi")
            elif tur == "puan":
                lig, satirlar = parca
                self._puanlari_goster(lig, satirlar)
            elif tur == "takim_tab":
                lig, takim, bilgi = parca
                self._takim_tab_goster(lig, takim, bilgi)
            elif tur == "takim_detay":
                lig, takim, bilgi = parca
                self._takim_detay_pencere(lig, takim, bilgi)
            elif tur == "backtest":
                lig, sonuc = parca
                self.backtestler[lig] = sonuc
                if sonuc:
                    self.durum_var.set(f"{lig} backtest: doğruluk %{sonuc['accuracy'] * 100:.1f}, RPS {sonuc['rps']:.3f}")
                else:
                    self.durum_var.set("Backtest için yeterli maç yok")
                self._detay_goster()
            elif tur == "saglik_ozet":
                self._saglik_dugme(parca)
                self._kartlari_guncelle()
            elif tur == "kartlar":
                self._kartlari_guncelle(parca)
            elif tur == "veri_ozet":
                self.veri_var.set(parca)
            elif tur == "esleme_ozet":
                n = parca
                self.esleme_btn_var.set(f"Takım Eşleme ({n} eşleşmeyen)" if n else "Takım Eşleme")
            elif tur == "kota":
                k = parca
                ek = " · yedek kaynaklar aktif" if k["remaining"] == 0 else ""
                self.kota_var.set(f"football-charts: {k['remaining']}/{k['limit']} kaldı{ek}")
        self.kok.after(30, self._kuyruk_isle)

    def _ilerleme(self, yuzde_deger, metin):
        self.kuyruk.put(("progress", (yuzde_deger, metin)))

    # --- Aşama 3: otomatik takip -------------------------------------------------
    TAKIP_ARALIK = {          # saniye
        "oran": 15 * 60,      # ESPN oranları + fikstür değişimleri
        "canli": 90,          # yalnız oynanan/başlamak üzere maç varken
        "durum": 60 * 60,     # sakat / ceza / haber
        "karne": 30 * 60,     # maç öncesi tahmin kaydı + biten maçların değerlendirmesi
        "sonuc": 3 * 60 * 60, # sezon sonuçları + günlük fikstür kontrolü
    }
    TAKIP_TIK_MS = 30_000

    def _takip_degisti(self):
        if self.takip_var.get():
            self.takip_bilgi_var.set("açık — ilk kontrol birazdan")
            self.kok.after(500, self._takip_kontrol)
        else:
            self.takip_bilgi_var.set("kapalı")

    def _takip_baslat(self):
        """İlk yükleme bittiğinde çağrılır. Oran/sonuç/durum az önce çekildi; karne ve
        fikstür taban kaydı hemen alınır."""
        simdi = time.monotonic()
        self._ilk_bitti = True
        self._takip_son = {"oran": simdi, "sonuc": simdi, "durum": simdi - 3300}
        self._takip_son["ilk"] = 0
        self.kok.after(1000, self._takip_tik)

    def _takip_tik(self):
        """Tek periyodik zincir (yalnız _takip_baslat başlatır)."""
        try:
            self._takip_kontrol()
        except Exception:
            veri.log.exception("takip tiki")
        self.kok.after(self.TAKIP_TIK_MS, self._takip_tik)

    def _takip_kontrol(self):
        if self._ilk_bitti and self.takip_var.get() and not self._takip_calisiyor:
            simdi = time.monotonic()
            isler = []
            if self._takip_son.get("ilk") == 0:
                isler.append("taban")          # ilk tur: oran/saat taban kaydı
            for ad, aralik in self.TAKIP_ARALIK.items():
                if simdi - self._takip_son.get(ad, 0) >= aralik:
                    isler.append(ad)
            if isler and self._veri_kilit.acquire(blocking=False):
                self._takip_son["ilk"] = 1
                self._takip_calisiyor = True
                threading.Thread(target=self._takip_isci, args=(isler,), daemon=True,
                                 name="takip").start()
        self._takip_bilgi_guncelle()

    def _takip_bilgi_guncelle(self):
        if not self.takip_var.get():
            self.takip_bilgi_var.set("kapalı")
            return
        if not self._ilk_bitti:
            return
        if self._takip_calisiyor:
            self.takip_bilgi_var.set("kontrol ediliyor…")
            return
        simdi = time.monotonic()
        kalan = {ad: aralik - (simdi - self._takip_son.get(ad, 0)) for ad, aralik in self.TAKIP_ARALIK.items()
                 if ad != "canli"}
        oran_dk = max(0, int(kalan["oran"] // 60))
        canli = " · canlı skor açık" if self._canli_var_mi else ""
        self.takip_bilgi_var.set(f"son kontrol {self._takip_saat or '-'} · oranlar {oran_dk} dk sonra{canli}")

    _canli_var_mi = False
    _takip_saat = ""

    def _takip_isci(self, isler):
        yeni_olay, tahmin_yenile = 0, False
        try:
            for is_ in isler:
                try:
                    if is_ == "taban":
                        akis.fikstur_degisimleri()
                    elif is_ == "oran":
                        veri.fikstur_zenginlestir(force=True)
                        yeni_olay += akis.fikstur_degisimleri()
                        tahmin_yenile = True
                    elif is_ == "canli":
                        ligler = akis.canli_ligler()
                        self._canli_var_mi = bool(ligler)
                        if ligler:
                            olay, sonuc = akis.canli_tara(ligler)
                            yeni_olay += olay
                            if sonuc:
                                tahmin_yenile |= self._imza_kontrol()
                                akis.karne_degerlendir()
                                kupon.kayitlari_degerlendir()
                    elif is_ == "durum":
                        ligler = self._yakin_ligler(gun=4)
                        yeni_olay += akis.durum_tara(ligler)
                        self.durum_cache.clear()
                        tahmin_yenile = True
                    elif is_ == "sonuc":
                        veri.fikstur_sagla(max_fc=0)       # gün döndüyse fikstürü tazele (kota harcamaz)
                        self._sonuclari_esitle()
                        tahmin_yenile |= self._imza_kontrol()
                        tahmin_yenile = True
                    elif is_ == "karne":
                        self._tahminleri_kaydet()
                        akis.karne_degerlendir()
                        kupon.kayitlari_degerlendir()
                        kupon.tahmin_doldur(self._mac_tahmini, veri.tum_fiksturler())
                except Exception as exc:
                    veri.log.exception("otomatik takip işi '%s' hata verdi", is_)
                    self.kuyruk.put(("uyari", f"Otomatik takip ({is_}): {exc}"))
                if is_ in self.TAKIP_ARALIK:
                    self._takip_son[is_] = time.monotonic()
        finally:
            self._takip_saat = datetime.now().strftime("%H:%M")
            try:
                saglik.bosalt()
                self.kuyruk.put(("saglik_ozet", saglik.ozet(24)))
            except Exception:
                veri.log.exception("sağlık özeti")
            self._takip_calisiyor = False
            self._veri_kilit.release()
            self.kuyruk.put(("takip_bitti", (yeni_olay, tahmin_yenile)))

    def _imza_kontrol(self):
        imza = veri.veri_imzasi()
        if imza != self.db_sayisi:
            self.db_sayisi = imza
            self.modeller.clear()
            return True
        return False

    def _yakin_ligler(self, gun=4):
        sinir = (date.today() + timedelta(days=gun)).isoformat()
        bugun = date.today().isoformat()
        return sorted({m.get("league") for m in veri.tum_fiksturler()
                       if m.get("league") and bugun <= str(m.get("match_date", ""))[:10] <= sinir})

    def _tahminleri_kaydet(self, gun=3):
        """Önümüzdeki günlerin maçları için tahmin paketini karneye yazar."""
        sinir = (date.today() + timedelta(days=gun)).isoformat()
        bugun = date.today().isoformat()
        itemler = []
        for m in veri.tum_fiksturler():
            if not (bugun <= str(m.get("match_date", ""))[:10] <= sinir):
                continue
            try:
                itemler.append(self._mac_tahmini(m))
            except Exception as exc:
                veri.log.warning("karne için tahmin hesaplanamadı %s: %s", akis.etiket(m), exc)
        n = akis.tahmin_kaydet(itemler)
        veri.log.info("karne: %d maçın tahmini kaydedildi", n)
        return n

    # --- Son Gelişmeler sekmesi -----------------------------------------------------
    OLAY_TURLERI = {
        "oran": "Oran", "saat": "Saat", "erteleme": "Erteleme", "basladi": "Başladı", "gol": "Gol",
        "bitti": "Bitti", "karne": "Karne", "sakat": "Sakat/Ceza", "dondu": "Döndü", "haber": "Haber",
    }

    def _olay_arayuz(self, ust):
        cubuk = ttk.Frame(ust)
        cubuk.pack(fill="x", pady=(0, 4))
        ttk.Label(cubuk, text="Tür:").pack(side="left")
        self.olay_tur_var = tk.StringVar(value="Tümü")
        tur_combo = ttk.Combobox(cubuk, textvariable=self.olay_tur_var, width=12, state="readonly",
                                 values=["Tümü", *self.OLAY_TURLERI.values()])
        tur_combo.pack(side="left", padx=(4, 8))
        tur_combo.bind("<<ComboboxSelected>>", lambda e: self._olaylari_yukle())
        self.olay_okunmamis_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(cubuk, text="Yalnız okunmamış", variable=self.olay_okunmamis_var,
                        command=self._olaylari_yukle).pack(side="left", padx=(0, 8))
        ttk.Button(cubuk, text="Tümünü okundu say", command=self._olaylari_okundu).pack(side="left", padx=(0, 6))
        ttk.Button(cubuk, text="Şimdi kontrol et", command=self._simdi_kontrol).pack(side="left")
        kolonlar = [("Zaman", 82), ("Tür", 74), ("Lig", 60), ("Gelişme", 330)]
        self.olay_tree = ttk.Treeview(ust, columns=[c[0] for c in kolonlar], show="headings", height=16)
        for ad, genislik in kolonlar:
            self.olay_tree.heading(ad, text=ad)
            self.olay_tree.column(ad, width=genislik, anchor="w" if ad == "Gelişme" else "center")
        self.olay_tree.pack(fill="both", expand=True)
        self.olay_tree.tag_configure("yeni", font=("Segoe UI", 9, "bold"))
        self.olay_tree.tag_configure("onemli", background="#fff4e5")
        self.olay_tree.tag_configure("gol", background="#edf7ed")
        self.olay_tree.bind("<<TreeviewSelect>>", self._olay_secim)
        self.olay_detay_var = tk.StringVar(value="Gelişmeler otomatik takiple dolar. Bir satır seçince ayrıntısı burada görünür.")
        ttk.Label(ust, textvariable=self.olay_detay_var, foreground="#334155", wraplength=560,
                  justify="left").pack(anchor="w", pady=(6, 0))

    def _olaylari_yukle(self):
        ters = {v: k for k, v in self.OLAY_TURLERI.items()}
        tur = ters.get(self.olay_tur_var.get())
        try:
            liste = akis.olaylar(limit=400, tur=tur, yalniz_okunmamis=self.olay_okunmamis_var.get())
            okunmamis = akis.okunmamis_sayisi()
        except Exception as exc:
            veri.log.warning("olaylar okunamadı: %s", exc)
            return
        secili = self.olay_tree.selection()
        self.olay_tree.delete(*self.olay_tree.get_children())
        self._olay_satirlari = {}
        for o in liste:
            etiketler = []
            if not o["okundu"]:
                etiketler.append("yeni")
            if o["tur"] in ("gol", "bitti", "basladi"):
                etiketler.append("gol")
            elif o["onem"] >= 3:
                etiketler.append("onemli")
            iid = str(o["id"])
            self.olay_tree.insert("", "end", iid=iid, tags=etiketler, values=(
                str(o["zaman"])[5:16].replace("T", " ").replace("-", "."),
                self.OLAY_TURLERI.get(o["tur"], o["tur"]), o["lig"], o["baslik"]))
            self._olay_satirlari[iid] = o
        for iid in secili:
            if self.olay_tree.exists(iid):
                self.olay_tree.selection_set(iid)
        self.defter.tab(self.olay_sekme, text=f"Gelişmeler ({okunmamis})" if okunmamis else "Gelişmeler")

    def _olay_secim(self, event=None):
        sec = self.olay_tree.selection()
        if not sec:
            return
        o = self._olay_satirlari.get(sec[0])
        if not o:
            return
        self.olay_detay_var.set(f"{o['baslik']}\n{o['detay'] or ''}".strip())
        if not o["okundu"]:
            o["okundu"] = 1
            akis.okundu_isaretle([o["id"]])
            self.olay_tree.item(sec[0], tags=[t for t in self.olay_tree.item(sec[0], "tags") if t != "yeni"])
            n = akis.okunmamis_sayisi()
            self.defter.tab(self.olay_sekme, text=f"Gelişmeler ({n})" if n else "Gelişmeler")

    def _olaylari_okundu(self):
        akis.okundu_isaretle()
        self._olaylari_yukle()
        self._kartlari_guncelle()

    def _simdi_kontrol(self):
        """Tüm takip işlerini sırayı beklemeden çalıştırır."""
        if not self._ilk_bitti:
            self.durum_var.set("İlk yükleme bitmeden kontrol yapılamaz")
            return
        if self._takip_calisiyor:
            self.durum_var.set("Kontrol zaten sürüyor")
            return
        for ad in ("oran", "canli", "durum", "karne"):
            self._takip_son[ad] = 0
        onceki = self.takip_var.get()
        self.takip_var.set(True)
        self._takip_kontrol()
        self.takip_var.set(onceki)

    # --- Tahmin Karnesi sekmesi ---------------------------------------------------
    # ------------------------------------------------------------ Kupon Kontrol
    IDDAA_HAZIR = "https://www.iddaa.com/hazir-kuponlar"

    def _kupon_arayuz(self, ust):
        ttk.Label(ust, foreground="#475569", justify="left", wraplength=560, text=(
            "iddaa'daki Hazır Kuponlar sayfasını kendi tarayıcınızda açın, Ctrl+A ve Ctrl+C ile kopyalayıp "
            "aşağıya yapıştırın (tek kupon ya da elle yazılmış maçlar da olur). Program iddaa'ya bağlanmaz: "
            "sitenin üyelik sözleşmesi otomatik okumayı yasaklıyor.")).pack(anchor="w", pady=(0, 4))
        cubuk = ttk.Frame(ust)
        cubuk.pack(fill="x", pady=(0, 4))
        ttk.Button(cubuk, text="Hazır Kuponlar'ı aç",
                   command=lambda: webbrowser.open(self.IDDAA_HAZIR)).pack(side="left")
        ttk.Button(cubuk, text="Panodan yapıştır", command=self._kupon_panodan).pack(side="left", padx=4)
        self.kupon_dugme = ttk.Button(cubuk, text="Kontrol Et", command=self._kupon_kontrol)
        self.kupon_dugme.pack(side="left")
        ttk.Button(cubuk, text="Temizle", command=lambda: self.kupon_giris.delete("1.0", "end")).pack(side="left", padx=4)
        self.kupon_giris = tk.Text(ust, height=5, wrap="word", font=("Segoe UI", 9), relief="solid", borderwidth=1)
        self.kupon_giris.pack(fill="x")
        self.kupon_kart = gorunum.Kart(ust)
        self.kupon_kart.pack(fill="both", expand=True, pady=(6, 0))
        self.kupon_kart.ciz([
            ("bilgi", "Kuponu yapıştırıp Kontrol Et'e basın. Her seçim için oranın ima ettiği olasılık ile "
                      "bizim tahminimiz yan yana gösterilir."),
            ("not", "Değer = bizim olasılık × oran − 1. Artıysa model bu seçimi oranına göre değerli buluyor. "
                    "Bu bir yatırım tavsiyesi değildir; model de yanılır."),
            ("not", "Kontrol edilen kuponlar (maçları başlamamışsa) kendiliğinden kaydedilir; maçlar bitince "
                    "Karne > iddaa Kuponları'nda iddaa'nın oranı ile bizim tahminin isabeti karşılaştırılır."),
        ])

    def _kupon_panodan(self):
        try:
            metin = self.kok.clipboard_get()
        except tk.TclError:
            messagebox.showinfo("Kupon", "Panoda metin yok.")
            return
        self.kupon_giris.delete("1.0", "end")
        self.kupon_giris.insert("1.0", metin)
        self._kupon_kontrol()

    def _kupon_kontrol(self):
        metin = self.kupon_giris.get("1.0", "end")
        if not metin.strip():
            self.kupon_kart.yazi("Önce kupon metnini yapıştırın.", "uyari")
            return
        self.kupon_dugme.state(["disabled"])
        self.kupon_kart.yazi("Maçlar eşleştiriliyor, tahminler hesaplanıyor…", "bilgi")

        def is_():
            try:
                kuponlar = kupon.coz(metin)
                if not kuponlar:
                    self.kuyruk.put(("kupon", [("uyari", "Metinde maç bulunamadı. Her maç 'Ev Sahibi - Deplasman' "
                                                          "satırı, altında 'Bahis türü: seçim' ve oran olmalı.")]))
                    return
                kupon.degerlendir(kuponlar, self._mac_tahmini, veri.tum_fiksturler())
                try:
                    kayit = kupon.kaydet(kuponlar)
                except Exception as exc:
                    veri.log.exception("kupon kaydı")
                    kayit = {"hata": str(exc)}
                self.kuyruk.put(("kupon", self._kupon_bloklari(kuponlar, kayit)))
            except Exception as exc:
                veri.log.exception("kupon kontrol")
                self.kuyruk.put(("kupon", [("uyari", f"Kupon çözülemedi: {exc}")]))

        threading.Thread(target=is_, daemon=True).start()

    @staticmethod
    def _kisa(metin, n=24):
        metin = str(metin or "")
        return metin if len(metin) <= n else metin[: n - 1] + "…"

    def _kupon_bloklari(self, kuponlar, kayit=None):
        b = []
        satir_say = sum(len(k["satirlar"]) for k in kuponlar)
        eslesen = sum(1 for k in kuponlar for s in k["satirlar"] if s.get("mac"))
        hesap = sum(1 for k in kuponlar for s in k["satirlar"] if s.get("bizim") is not None)
        b.append(("baslik", "Kupon Kontrol",
                  f"{len(kuponlar)} kupon · {satir_say} seçim · {eslesen} maç eşleşti · {hesap} seçim hesaplandı"))
        if kayit:
            if kayit.get("hata"):
                b.append(("uyari", f"Karneye kaydedilemedi: {kayit['hata']}"))
            else:
                parca = [f"{kayit['yeni']} kupon Karne'ye kaydedildi"]
                if kayit["zaten"]:
                    parca.append(f"{kayit['zaten']} zaten kayıtlı")
                if kayit["baslamis"]:
                    parca.append(f"{kayit['baslamis']} kuponda başlamış maç var, kaydedilmedi")
                if kayit["eslesmeyen"]:
                    parca.append(f"{kayit['eslesmeyen']} kuponda eşleşmeyen maç var, kaydedilmedi")
                b.append(("bilgi", " · ".join(parca) + ". Maçlar bitince Karne > iddaa Kuponları'nda sonuçlanır."))
        for kp in kuponlar:
            b.append(("bolum", kp["baslik"]))
            if kp.get("aciklama"):
                b.append(("not", kp["aciklama"]))
            satirlar, vurgu = [], []
            for i, s in enumerate(kp["satirlar"]):
                secim = kupon.kisa_secim(s.get("pazar"), s.get("secim"))
                oran = s.get("kullanilan_oran")
                etiket, sinif = kupon.deger_etiketi(s.get("deger"))
                satirlar.append([
                    self._kisa(f"{s['ev']} - {s['dep']}", 48),
                    self._kisa(secim, 34),
                    f"{oran:.2f}".replace(".", ",") if oran else "-",
                    yuzde0(s["ima"]) if s.get("ima") else "-",
                    yuzde0(s["bizim"]) if s.get("bizim") is not None else "-",
                    etiket,
                ])
                if sinif == "iyi":
                    vurgu.append(i)
            b.append(("tablo", ["Maç", "Seçim", "Oran", "iddaa", "Bizim", "Değer"], satirlar, vurgu))
            # Satır açıklamaları: eşleşmeyen / hesaplanamayan
            notlar = []
            for s in kp["satirlar"]:
                ad = f"{s['ev']} - {s['dep']}"
                if not s.get("mac"):
                    notlar.append(f"{ad}: {s.get('esleme')}")
                elif s.get("bizim") is None:
                    notlar.append(f"{ad}: {s.get('aciklama')}")
                elif s.get("esleme") != "iki takım eşleşti":
                    m = s["mac"]
                    notlar.append(f"{ad}: {s['esleme']} → {m.get('home_team')} - {m.get('away_team')}")
            if notlar:
                b.append(("liste", notlar))
            ciftler = []
            if kp.get("kullanilan_toplam"):
                ciftler.append(("Toplam oran", f"{kp['kullanilan_toplam']:.2f}".replace(".", ",")
                                + (" (Kral Oran)" if kp.get("toplam_kral") else "")))
                ciftler.append(("iddaa tutma", yuzde(kp["ima_toplam"])))
            if kp.get("bizim_toplam") is not None:
                ciftler.append(("Bizim tutma", yuzde(kp["bizim_toplam"])))
                ciftler.append(("Kupon değeri", kupon.deger_etiketi(kp.get("deger"))[0]))
            else:
                ciftler.append(("Bizim tutma", "hesaplanamadı (bazı seçimler modelde yok)"))
            b.append(("kv", ciftler))
        b.append(("not", "MS: maç sonucu · KG: karşılıklı gol · ÇŞ: çifte şans · İY/MS: ilk yarı/maç sonucu."))
        b.append(("not", "iddaa sütunu 1/oran'dır; iddaa'nın kâr payını da içerdiği için gerçek olasılıktan biraz "
                         "yüksektir. Kral Oran varsa o kullanılır. Seçimler birbirinden bağımsız varsayılır."))
        b.append(("not", "Değer: bizim olasılık × oran − 1 · +%5 üstü değerli, ±%5 başa baş, altı düşük. "
                         "Yatırım tavsiyesi değildir."))
        return b

    def _karne_arayuz(self, dis):
        cubuk = ttk.Frame(dis)
        cubuk.pack(fill="x", pady=(0, 4))
        ic = ttk.Notebook(dis)
        ic.pack(fill="both", expand=True)
        ust = ttk.Frame(ic, padding=4)
        ic.add(ust, text="Maç tahminleri")
        kupon_cerceve = ttk.Frame(ic, padding=4)
        ic.add(kupon_cerceve, text="iddaa Kuponları")
        self.karne_kupon_kart = gorunum.Kart(kupon_cerceve)
        self.karne_kupon_kart.pack(fill="both", expand=True)
        ttk.Label(cubuk, text="Dönem:").pack(side="left")
        self.karne_donem_var = tk.StringVar(value="Tümü")
        donem = ttk.Combobox(cubuk, textvariable=self.karne_donem_var, width=12, state="readonly",
                             values=["Tümü", "Son 7 gün", "Son 30 gün"])
        donem.pack(side="left", padx=(4, 8))
        donem.bind("<<ComboboxSelected>>", lambda e: self._karne_yukle())
        self.karne_bilgi_var = tk.StringVar(value="")
        ttk.Label(cubuk, textvariable=self.karne_bilgi_var, foreground="#475569").pack(side="left")
        ozet_kol = [("Kaynak", 190), ("Maç", 50), ("Doğruluk", 70), ("Log-kayıp", 72), ("Brier", 62)]
        self.karne_ozet_tree = ttk.Treeview(ust, columns=[c[0] for c in ozet_kol], show="headings", height=4)
        for ad, g in ozet_kol:
            self.karne_ozet_tree.heading(ad, text=ad)
            self.karne_ozet_tree.column(ad, width=g, anchor="w" if ad == "Kaynak" else "center")
        self.karne_ozet_tree.pack(fill="x")
        ttk.Label(ust, text="Düşük log-kayıp / Brier daha iyidir. Tahmin, maç başlamadan önceki son hesaptır.",
                  foreground="#64748b").pack(anchor="w", pady=(2, 6))
        liste_cubuk = ttk.Frame(ust)
        liste_cubuk.pack(fill="x", pady=(0, 2))
        ttk.Label(liste_cubuk, text="Liste:").pack(side="left")
        self.karne_liste_var = tk.StringVar(value="")
        liste = ttk.Combobox(liste_cubuk, textvariable=self.karne_liste_var, width=26, state="readonly",
                             values=["Sonuçlanan maçlar", "Sonucu beklenen maçlar"])
        liste.pack(side="left", padx=4)
        liste.bind("<<ComboboxSelected>>", lambda e: self._karne_yukle())
        son_kol = [("Tarih", 90), ("Maç", 250), ("1 / X / 2", 110), ("Skor", 50), ("Sonuç", 70)]
        self.karne_tree = ttk.Treeview(ust, columns=[c[0] for c in son_kol], show="headings", height=12)
        for ad, g in son_kol:
            self.karne_tree.heading(ad, text=ad)
            self.karne_tree.column(ad, width=g, anchor="w" if ad == "Maç" else "center")
        self.karne_tree.pack(fill="both", expand=True)
        self.karne_tree.tag_configure("isabet", background="#edf7ed")
        self.karne_tree.tag_configure("iska", background="#fdecec")
        self.karne_tree.tag_configure("bekliyor", foreground="#475569")

    def _karne_yukle(self):
        gun = {"Son 7 gün": 7, "Son 30 gün": 30}.get(self.karne_donem_var.get())
        try:
            k = akis.karne_ozet(son_gun=gun)
            bekleyen = akis.bekleyen_tahmin_sayisi()
        except Exception as exc:
            veri.log.warning("karne okunamadı: %s", exc)
            return
        self.karne_ozet_tree.delete(*self.karne_ozet_tree.get_children())
        for s in k["ozet"]:
            self.karne_ozet_tree.insert("", "end", values=(
                s["kaynak"], s["n"],
                yuzde(s["dogruluk"]) if s["dogruluk"] is not None else "-",
                f"{s['logloss']:.3f}" if s["logloss"] is not None else "-",
                f"{s['brier']:.3f}" if s["brier"] is not None else "-"))
        self.karne_tree.delete(*self.karne_tree.get_children())
        # Henüz sonuçlanan maç yoksa liste boş kalmasın: bekleyenler gösterilir
        if not self.karne_liste_var.get():
            self.karne_liste_var.set("Sonuçlanan maçlar" if k["son"] else "Sonucu beklenen maçlar")
        if self.karne_liste_var.get() == "Sonucu beklenen maçlar":
            try:
                bekleyenler = akis.bekleyen_tahminler()
            except Exception as exc:
                veri.log.warning("bekleyen tahminler okunamadı: %s", exc)
                bekleyenler = []
            for r in bekleyenler:
                olas = [r["b_ev"] or 0, r["b_ber"] or 0, r["b_dep"] or 0]
                self.karne_tree.insert("", "end", tags=["bekliyor"], values=(
                    self._yerel_baslama(r.get("kickoff")), f"{r['ev']} - {r['dep']}",
                    " / ".join(f"{v * 100:.0f}" for v in olas), "-", "bekliyor"))
        for r in (k["son"] if self.karne_liste_var.get() == "Sonuçlanan maçlar" else []):
            olas = [r["b_ev"] or 0, r["b_ber"] or 0, r["b_dep"] or 0]
            g = 0 if r["sonuc_ev"] > r["sonuc_dep"] else (1 if r["sonuc_ev"] == r["sonuc_dep"] else 2)
            isabet = max(range(3), key=lambda i: olas[i]) == g
            self.karne_tree.insert("", "end", tags=["isabet" if isabet else "iska"], values=(
                str(r["mac_tarihi"])[5:].replace("-", "."), f"{r['ev']} - {r['dep']}",
                " / ".join(f"{v * 100:.0f}" for v in olas), f"{r['sonuc_ev']}-{r['sonuc_dep']}",
                "✓" if isabet else "✗"))
        self.karne_bilgi_var.set(f"Değerlendirilen: {k['toplam']} · sonucu beklenen: {bekleyen}")
        try:
            self.karne_kupon_kart.ciz(self._kupon_karne_bloklari(kupon.karne(son_gun=gun)))
        except Exception as exc:
            veri.log.warning("kupon karnesi okunamadı: %s", exc)
        if not getattr(self, "_kupon_tahmin_dolduruldu", False):
            # Tahmin özeti olmadan kaydedilmiş eski kupon seçimleri bir kez arka planda doldurulur
            self._kupon_tahmin_dolduruldu = True

            def doldur():
                try:
                    if kupon.tahmin_doldur(self._mac_tahmini, veri.tum_fiksturler()):
                        self.kuyruk.put(("kupon_karne", None))
                except Exception:
                    veri.log.exception("kupon tahmin doldurma")

            threading.Thread(target=doldur, daemon=True).start()

    def _kupon_karne_bloklari(self, k):
        s, kp = k["secim"], k["kupon"]
        b = [("baslik", "iddaa kuponları: oran mı, model mi?",
              f"{kp['toplam']} kupon kayıtlı · {s['n']} seçim sonuçlandı · {k['bekleyen']} seçim sonucu bekliyor")]
        if not kp["toplam"]:
            b.append(("bilgi", "Henüz kayıtlı kupon yok. Kupon Kontrol sekmesinde kontrol ettiğiniz kuponlar "
                               "(maçları başlamamışsa) buraya kaydedilir."))
            return b
        b.extend(self._kupon_mac_ozeti_bloklari(k["son"]))
        if s["n"]:
            i, z = s["iddaa"], s["bizim"]
            iyi_ll = "Bizim model" if z["logloss"] < i["logloss"] else "iddaa"
            b.append(("bolum", "Seçim bazında isabet"))
            b.append(("tablo", ["", "iddaa (1/oran)", "Bizim model"], [
                ["Ortalama verilen olasılık", yuzde(i["ort"]), yuzde(z["ort"])],
                ["Gerçekleşen oran", yuzde(s["tutan"] / s["n"]), yuzde(s["tutan"] / s["n"])],
                ["Log-kayıp (düşük iyi)", f"{i['logloss']:.3f}", f"{z['logloss']:.3f}"],
                ["Brier (düşük iyi)", f"{i['brier']:.3f}", f"{z['brier']:.3f}"],
            ], []))
            b.append(("not", f"{s['n']} seçimde {s['tutan']} tuttu. Log-kayba göre daha isabetli: {iyi_ll}. "
                             "iddaa olasılığı kâr payını içerdiği için biraz şişkindir; az örnekle sonuç yanıltıcı olabilir."))
            if s["degerli_n"]:
                b.append(("kv", [("Modelin 'değerli' dediği seçimler", f"{s['degerli_n']}"),
                                 ("Tutan", f"{s['degerli_tutan']}"),
                                 ("Her birine 1 birim varsayımsal net", f"{s['degerli_net']:+.2f} birim".replace(".", ","))]))
        else:
            b.append(("bilgi", "Henüz sonuçlanan seçim yok; maçlar bittikten sonra otomatik takip işaretler."))
        b.append(("bolum", "Kupon bazında"))
        ciftler = [("Bekleyen", str(kp["bekliyor"])), ("Tutan", str(kp["tuttu"])), ("Yatan", str(kp["yatti"]))]
        if kp["belirsiz"]:
            ciftler.append(("Belirsiz (İY/MS, oyuncu)", str(kp["belirsiz"])))
        if kp["tuttu"] + kp["yatti"]:
            ciftler.append(("iddaa'ya göre beklenen tutan", f"{kp['iddaa_bekl']:.2f}".replace(".", ",")))
            if kp["bizim_n"]:
                ciftler.append(("Bize göre beklenen tutan", f"{kp['bizim_bekl']:.2f}".replace(".", ",")
                                + (f" ({kp['bizim_n']} kuponda)" if kp["bizim_n"] < kp["tuttu"] + kp["yatti"] else "")))
        b.append(("kv", ciftler))
        durum_ad = {"bekliyor": "bekliyor", "tuttu": "✓ tuttu", "yatti": "✗ yattı", "belirsiz": "? belirsiz"}
        b.append(("bolum", "Kaydedilen kuponlar (son 40)"))
        for kayit in k["son"]:
            ozet = [f"kayıt {str(kayit['kayit'])[8:10]}.{str(kayit['kayit'])[5:7]}"]
            if kayit.get("toplam_oran"):
                ozet.append("oran " + f"{kayit['toplam_oran']:.2f}".replace(".", ","))
            if kayit.get("ima_toplam"):
                ozet.append(f"iddaa {yuzde0(kayit['ima_toplam'])}")
            if kayit.get("bizim_toplam") is not None:
                ozet.append(f"bizim {yuzde0(kayit['bizim_toplam'])}")
            ozet.append(durum_ad.get(kayit["durum"], kayit["durum"]))
            b.append(("kv", [(self._kisa(kayit["baslik"], 22), " · ".join(ozet))]))
            satirlar, vurgu = [], []
            for r in kayit.get("secimler") or []:
                if r["sonuc_ev"] is not None:
                    skor = f"{r['sonuc_ev']}-{r['sonuc_dep']}"
                    sonuc = "✓" if r["tuttu"] == 1 else "✗" if r["tuttu"] == 0 else "?"
                else:
                    skor = self._yerel_baslama(r.get("kickoff"))
                    sonuc = "…"
                if r["tuttu"] == 1:
                    vurgu.append(len(satirlar))
                satirlar.append([
                    self._kisa(f"{r['ev']} - {r['dep']}", 48),
                    self._kisa(kupon.kisa_secim(r.get("pazar"), r.get("secim")), 34),
                    f"{r['oran']:.2f}".replace(".", ",") if r.get("oran") else "-",
                    yuzde0(r["bizim"]) if r.get("bizim") is not None else "-",
                    skor, sonuc])
            b.append(("tablo", ["Maç", "Bahis", "Oran", "Bizim", "Skor/saat", "Sonuç"], satirlar, vurgu))
        b.append(("not", "Sonuç: ✓ tuttu · ✗ yattı · … bekliyor. Bekleyen seçimde Skor/saat başlama saatini gösterir. "
                         "? : maç bitti ama modelimiz "
                         "bu bahsi (İY/MS, oyuncu) değerlendiremiyor. Varsayımsal net yalnız ölçüm içindir, "
                         "yatırım tavsiyesi değildir."))
        return b

    def _kupon_mac_ozeti_bloklari(self, kayitlar):
        """Kayıtlı kuponlardaki her maç için bizim en olası tahminlerimiz (maç başına tek satır)."""
        maclar = {}
        for kayit in kayitlar:
            for r in kayit.get("secimler") or []:
                a = (r["lig"], r["ev_db"], r["dep_db"], r["mac_tarihi"])
                m = maclar.setdefault(a, {"r": r, "secimler": []})
                if r.get("tahmin") and not m["r"].get("tahmin"):
                    m["r"] = r
                im = (r.get("pazar"), r.get("secim"))
                if im not in [(s.get("pazar"), s.get("secim")) for s in m["secimler"]]:
                    m["secimler"].append(r)
        if not maclar:
            return []
        b = [("bolum", "Bizim tahminimiz — maç maç")]
        satirlar, vurgu, yorumlar, gol = [], [], [], []
        for m in sorted(maclar.values(), key=lambda x: str(x["r"].get("kickoff"))):
            r = m["r"]
            oz = kupon.mac_ozeti(r.get("tahmin"))
            bitti = r.get("sonuc_ev") is not None
            saat = f"{r['sonuc_ev']}-{r['sonuc_dep']}" if bitti else self._yerel_baslama(r.get("kickoff"))
            mac_ad = self._kisa(f"{r['ev']} - {r['dep']}", 46)
            if not oz:
                satirlar.append([mac_ad, saat, "hesaplanıyor…", "-"])
                gol.append([mac_ad, "-", "-", "-"])
            else:
                kod, p = oz["sonuc"]
                kazanan = {"1": r["ev"], "2": r["dep"]}.get(kod)
                sonuc = f"{self._kisa(kazanan or 'Beraberlik', 26)} %{p * 100:.0f}"
                (i, j), ps = oz["skor"]
                skor = f"{i}-{j} %{ps * 100:.0f}"
                if bitti:
                    hg, ag = r["sonuc_ev"], r["sonuc_dep"]
                    gercek = "1" if hg > ag else ("X" if hg == ag else "2")
                    sonuc += " ✓" if gercek == kod else " ✗"
                    skor += " ✓" if (i, j) == (hg, ag) else ""
                    if gercek == kod:
                        vurgu.append(len(satirlar))
                cs_kod, cs_p = oz["cs"]
                satirlar.append([mac_ad, saat, sonuc, skor])
                gol.append([mac_ad, f"{cs_kod} %{cs_p * 100:.0f}",
                            f"{oz['kg'][0]} %{oz['kg'][1] * 100:.0f}" if oz.get("kg") else "-",
                            f"{oz['ust'][0]} %{oz['ust'][1] * 100:.0f}" if oz.get("ust") else "-"])
            for s in m["secimler"]:
                ima, biz = s.get("ima"), s.get("bizim")
                parca = (f"{r['ev']} - {r['dep']} · kupondaki seçim {kupon.kisa_secim(s.get('pazar'), s.get('secim'))}"
                         f" · oran " + (f"{s['oran']:.2f}".replace(".", ",") if s.get("oran") else "-"))
                if ima and biz is not None:
                    yorum = ("bizce iddaa'dan daha olası" if biz > ima * 1.05
                             else "bizce iddaa'dan daha az olası" if biz < ima * 0.95 else "iddaa ile aynı görüşteyiz")
                    parca += f" · iddaa %{ima * 100:.0f}, biz %{biz * 100:.0f} → {yorum}"
                else:
                    parca += " · modelimiz bu bahsi hesaplamıyor"
                yorumlar.append(parca)
        b.append(("tablo", ["Maç", "Saat/Skor", "Kazanan (en olası)", "En olası skor"], satirlar, vurgu))
        b.append(("not", "Kazanan: en olası maç sonucu. En olası skorun olasılığı bile genelde %10-15'tir; "
                         "skor en zor tahmindir. Maç bitince doğru tahmin ✓ ile işaretlenir."))
        b.append(("tablo", ["Maç", "Çifte şans", "Karşılıklı gol", "2,5 gol"], gol, []))
        b.append(("not", "Çifte şans en güvenli seçenektir (1X: ev kaybetmez, X2: deplasman kaybetmez, "
                         "12: beraberlik olmaz). Her hücre bizim modelin en yüksek olasılık verdiği seçenektir."))
        b.append(("bolum", "Kupondaki seçimler — iddaa'ya göre mi, bize göre mi?"))
        b.append(("liste", yorumlar))
        return b

    @staticmethod
    def _yerel_baslama(kickoff):
        """'2026-12-05T16:00Z' -> yerel '05.12 19:00'."""
        try:
            dt = datetime.fromisoformat(str(kickoff).replace("Z", "+00:00"))
            return dt.astimezone().strftime("%d.%m %H:%M")
        except (TypeError, ValueError):
            return "-"

    def _ilk_yukleme(self):
        with self._veri_kilit:
            self._ilk_yukleme_ic()
        self.kuyruk.put(("takip_baslat", None))

    def _ilk_yukleme_ic(self):
        try:
            self.kuyruk.put(("durum", "Yerel veriler kontrol ediliyor"))
            veri.gecmis_sagla(self._ilerleme)
            ligler = veri.avrupa_ligleri()
            self.kuyruk.put(("ligler", ligler))
            self.kuyruk.put(("kota", veri.kota_durumu()))
            self.kuyruk.put(("durum", "Önbellekten tahminler hazırlanıyor"))
            self.kuyruk.put(("yenile", None))
            self.kuyruk.put(("durum", "Alternatif kaynaklar kontrol ediliyor"))
            veri.ligler_sagla()
            once = len(veri.tum_fiksturler())
            veri.fikstur_sagla(self._ilerleme, max_fc=veri.FC_MAX_ACILIS)
            ozet = self._sonuclari_esitle()
            self.kuyruk.put(("durum", "Takım durumları paralel hazırlanıyor"))
            veri.durumlari_sagla()
            self.kuyruk.put(("ligler", veri.avrupa_ligleri()))
            self.kuyruk.put(("kota", veri.kota_durumu()))
            self.kuyruk.put(("yenile", None))
            self._esleme_ozeti_gonder()
            self.kuyruk.put(("durum", self._hazir_metni(ozet)))
        except veri.LimitError as exc:
            self.kuyruk.put(("uyari", str(exc)))
            self.kuyruk.put(("yenile", None))
        except Exception as exc:
            self.kuyruk.put(("uyari", f"Açılışta veri alınamadı, önbellek kullanılıyor: {exc}"))
            self.kuyruk.put(("yenile", None))

    def _sonuclari_esitle(self, zorla=False):
        """Bu sezonun bitmiş maçlarını veritabanına yazar; veri değiştiyse modeller yeniden eğitilir."""
        self.kuyruk.put(("durum", "Sezon sonuçları eşitleniyor (ESPN / OpenLigaDB)"))
        try:
            ozet = veri.sonuclari_esitle(force=zorla, ilerleme=self._ilerleme)
        except Exception as exc:
            self.kuyruk.put(("uyari", f"Sonuç eşitleme başarısız, eski veriyle devam: {exc}"))
            return None
        imza = veri.veri_imzasi()
        if imza != self.db_sayisi:
            self.db_sayisi = imza
            self.modeller.clear()
        return ozet

    def _hazir_metni(self, ozet):
        """Alt çubuktaki kalıcı veri özetini günceller; durum satırına 'Hazır' döner."""
        oranli = sum(1 for m in veri.tum_fiksturler() if (m.get("odds") or {}).get("moneyline"))
        parca = []
        if ozet:
            parca.append(f"Sezon sonuçları: {ozet['toplam']} maç" + (f" (+{ozet['yeni']} yeni)" if ozet["yeni"] else ""))
        parca.append(f"Piyasa oranlı maç: {oranli}")
        parca.append(f"Son eşitleme: {datetime.now():%H:%M}")
        self.kuyruk.put(("veri_ozet", " · ".join(parca)))
        return "Hazır"

    def _filtre_ac_kapat(self):
        if self.filtre_frame.winfo_ismapped():
            self.filtre_frame.pack_forget()
        else:
            self.filtre_frame.pack(fill="x", padx=10, pady=(0, 6), before=self.serit)

    def _aktif_degisti(self):
        self._ligleri_goster()
        self._yenile()

    def _ligleri_goster(self):
        arama = self.lig_arama_var.get().strip().lower()
        secim = self.lig_var.get()
        adlar = []
        for ad, kod in self.lig_harita.items():
            if kod and self.aktif_var.get() and self.lig_sayilari.get(kod, 0) == 0:
                continue
            if arama and arama not in ad.lower():
                continue
            adlar.append(ad)
        if "Tümü" not in adlar and not arama:
            adlar.insert(0, "Tümü")
        self.lig_combo["values"] = adlar
        if secim not in adlar:
            self.lig_var.set(adlar[0] if adlar else "Tümü")
        self._takimlari_doldur()

    def _lig_arama(self):
        self._ligleri_goster()

    def _ligleri_doldur(self, ligler):
        self.lig_harita = {"Tümü": ""}
        for lig in ligler:
            kod = lig.get("league")
            if not kod:
                continue
            ad = f"{lig.get('name', lig.get('league', kod))} ({lig.get('country', '')})"
            n = self.lig_sayilari.get(kod, 0)
            if n:
                ad += f" · {n} maç"
            self.lig_harita[ad] = kod
        self._ligleri_goster()

    def _secim_degisti(self):
        self._takimlari_doldur()
        self._puan_durumu_iste()
        self._yenile()

    def _puan_durumu_iste(self, lig=None):
        if lig is None:
            lig = self.lig_harita.get(self.lig_var.get(), "")
        if not lig:
            self._puanlari_goster("", [])
            return
        if lig in self.puan_cache:
            self._puanlari_goster(lig, self.puan_cache[lig])
            return
        self.puan_bilgi.set("Puan durumu yükleniyor...")
        threading.Thread(target=self._puan_hesapla, args=(lig,), daemon=True).start()

    def _puan_hesapla(self, lig):
        try:
            satirlar = veri.puan_durumu(lig)
        except Exception:
            satirlar = []
        self.puan_cache[lig] = satirlar
        self.kuyruk.put(("puan", (lig, satirlar)))

    def _puanlari_goster(self, lig, satirlar):
        for row in self.puan_tree.get_children():
            self.puan_tree.delete(row)
        self._puan_lig = lig
        self._puan_satirlar = satirlar or []
        self.takim_bilgi.set("Puan durumundan bir takıma tıklayın.")
        self.takim_metin.yazi("Takım detayı için Puan Durumu sekmesinden bir takım seçin.", "bilgi")
        if not lig:
            self.puan_bilgi.set("Puan durumu için soldan bir lig seçin.")
            return
        if not satirlar:
            self.puan_bilgi.set("Bu lig için puan durumu bulunamadı.")
            return
        ad = next((a for a, k in self.lig_harita.items() if k == lig), lig)
        kaynak = satirlar[0].get("_source", "-") if satirlar else "-"
        self.puan_bilgi.set(f"{ad} · {len(satirlar)} takım · kaynak: {kaynak}")
        for s in satirlar:
            notu = str(s.get("note", "")).lower()
            etiket = "avrupa" if ("champions" in notu or "europa" in notu) else ("dusme" if "releg" in notu or "düş" in notu else "")
            self.puan_tree.insert(
                "", "end",
                values=(
                    s.get("rank", ""), s.get("team", ""), s.get("played", ""),
                    s.get("won", ""), s.get("drawn", ""), s.get("lost", ""),
                    s.get("goals_for", ""), s.get("goals_against", ""),
                    s.get("goal_diff", ""), s.get("points", ""),
                    " ".join(gorunum.form_turkce(s.get("form", ""))) or "-",
                ),
                tags=(etiket,) if etiket else (),
            )

    def _puan_secim(self, event=None):
        sec = self.puan_tree.selection()
        if not sec:
            return
        idx = self.puan_tree.index(sec[0])
        if idx < 0 or idx >= len(getattr(self, "_puan_satirlar", [])):
            return
        lig = getattr(self, "_puan_lig", "")
        if not lig:
            return
        takim = self._puan_satirlar[idx].get("team", "")
        self.takim_bilgi.set(f"{takim} yükleniyor...")
        self.takim_metin.ciz([("baslik", takim), ("bilgi", "Detaylar getiriliyor…")])
        self.defter.select(3)
        self.durum_var.set(f"{takim} detayları yükleniyor...")
        threading.Thread(
            target=self._takim_detay_hesapla, args=(lig, takim, "tab"), daemon=True
        ).start()

    def _puan_detay_ac(self, event=None):
        sec = self.puan_tree.selection()
        if not sec:
            return
        idx = self.puan_tree.index(sec[0])
        if idx < 0 or idx >= len(getattr(self, "_puan_satirlar", [])):
            return
        s = self._puan_satirlar[idx]
        lig = getattr(self, "_puan_lig", "")
        if not lig:
            return
        self.durum_var.set(f"{s.get('team','')} detay penceresi hazırlanıyor...")
        threading.Thread(
            target=self._takim_detay_hesapla, args=(lig, s.get("team", ""), "pencere"), daemon=True
        ).start()

    def _takim_detay_hesapla(self, lig, takim, hedef="pencere"):
        try:
            bilgi = veri.takim_bilgi(lig, takim)
            tur = "takim_tab" if hedef == "tab" else "takim_detay"
            self.kuyruk.put((tur, (lig, takim, bilgi)))
        except Exception as exc:
            self.kuyruk.put(("uyari", f"Takım detayı alınamadı: {exc}"))

    MEVKI = {"goalkeeper": "Kaleci", "defender": "Defans", "midfielder": "Orta saha", "forward": "Forvet",
             "g": "Kaleci", "d": "Defans", "m": "Orta saha", "f": "Forvet", "attacker": "Forvet"}

    def _mevki(self, v):
        return self.MEVKI.get(str(v or "").strip().lower(), v or "-")

    def _takim_bloklari(self, lig, takim, bilgi):
        lig_adi = next((a for a, k in self.lig_harita.items() if k == lig), lig)
        b = [("baslik", takim, lig_adi)]
        puan = bilgi.get("standings") or {}
        if puan:
            b.append(("bolum", "Puan durumu"))
            b.append(("tablo", ["Sıra", "O", "G", "B", "M", "AG", "YG", "AV", "Puan"],
                      [[puan.get(k, "-") for k in ("rank", "played", "won", "drawn", "lost", "goals_for",
                                                    "goals_against", "goal_diff", "points")]]))
            b.append(("not", "O: oynanan · G/B/M: galibiyet/beraberlik/mağlubiyet · AG/YG: atılan/yenilen gol · AV: averaj"))
            b.append(("form", "Son maçlar", puan.get("form", "")))
            if puan.get("note"):
                b.append(("kv", [("Durum", puan["note"])]))
            b.append(("not", f"Kaynak: {puan.get('_source', '-')}"))
        yerel = bilgi.get("local") or {}
        if yerel and yerel.get("oynanan"):
            b.append(("bolum", f"Son {min(12, yerel.get('oynanan', 0))} maç (yerel veri)"))
            b.append(("kv", [
                ("Galibiyet / Beraberlik / Mağlubiyet",
                 f"{yerel.get('galibiyet', 0)} / {yerel.get('beraberlik', 0)} / {yerel.get('maglubiyet', 0)}"),
                ("Atılan – yenilen gol", f"{yerel.get('gol', 0)} – {yerel.get('yenilen', 0)}"),
            ]))
            b.append(("form", "Form", yerel.get("form", "")))
            maclar = (yerel.get("son_maclar") or [])[:10]
            if maclar:
                b.append(("tablo", ["Tarih", "Rakip", "Skor", "Sonuç"],
                          [[tarih_tr(m.get("tarih", "")), m.get("rakip", ""), m.get("skor", ""),
                            {"W": "Galibiyet", "D": "Beraberlik", "L": "Mağlubiyet", "G": "Galibiyet",
                             "B": "Beraberlik", "M": "Mağlubiyet"}.get(str(m.get("sonuc", "")), m.get("sonuc", ""))]
                           for m in maclar]))
        espn = bilgi.get("espn") or {}
        if espn:
            b.append(("bolum", "Sakat / cezalı ve haberler"))
            risk = espn.get("risk", 0) or 0
            b.append(("kv", [("Eksik riski", f"{risk:.1f} · {risk_etiketi(risk)}")]))
            sakatlar = espn.get("players") or []
            if sakatlar:
                b.append(("tablo", ["Oyuncu", "Durum"], [[o.get("name", "?"), o.get("status", "-")] for o in sakatlar[:12]]))
            else:
                b.append(("not", "Kayıtlı sakat/cezalı oyuncu yok (ESPN futbolda bu listeyi çoğu zaman boş veriyor)."))
            haber = (espn.get("news") or [])[:5]
            if haber:
                b.append(("liste", haber))
            if espn.get("note"):
                b.append(("not", espn["note"]))
            kadro = espn.get("squad") or []
            if kadro:
                b.append(("bolum", f"Kadro ({len(kadro)} oyuncu)"))
                b.append(("tablo", ["Oyuncu", "Mevki", "Yaş", "Durum"],
                          [[o.get("name", "?"), self._mevki(o.get("position")), o.get("age", "-"),
                            "Hazır" if str(o.get("status", "")).lower() == "active" else o.get("status", "-")]
                           for o in kadro[:30]]))
        tsd = bilgi.get("tsd") or {}
        if tsd and tsd.get("name"):
            b.append(("bolum", "Kulüp bilgisi"))
            kv = [("Kulüp", tsd.get("name", "-")), ("Kuruluş", tsd.get("formed", "-")),
                  ("Stadyum", tsd.get("stadium", "-")), ("Ülke", tsd.get("country", "-"))]
            b.append(("kv", [(k, v) for k, v in kv if v not in (None, "")]))
            if tsd.get("description"):
                b.append(("not", str(tsd["description"])[:700]))
            if tsd.get("players") and not (espn.get("squad") if espn else None):
                b.append(("tablo", ["Oyuncu", "Mevki"], [[o.get("name", "?"), self._mevki(o.get("position"))] for o in tsd["players"]]))
        wiki = bilgi.get("wiki") or {}
        if wiki.get("summary"):
            b.append(("bolum", "Wikipedia"))
            b.append(("not", wiki.get("summary", "")))
        linkler = list((bilgi.get("links") or {}).items())
        if wiki.get("url"):
            linkler.insert(0, (f"Wikipedia: {wiki.get('title', '')}", wiki["url"]))
        if tsd.get("website"):
            w = tsd["website"]
            linkler.append(("Kulübün sitesi", w if w.startswith("http") else "https://" + w))
        if linkler:
            b.append(("bolum", "Bağlantılar"))
            b.append(("baglanti", linkler))
        return b

    def _takim_tab_goster(self, lig, takim, bilgi):
        lig_adi = next((a for a, k in self.lig_harita.items() if k == lig), lig)
        self.takim_bilgi.set(f"{takim} · {lig_adi} · çift tıklayınca ayrı pencerede açılır")
        self.takim_metin.ciz(self._takim_bloklari(lig, takim, bilgi))
        self.durum_var.set("Hazır")

    def _takim_detay_pencere(self, lig, takim, bilgi):
        win = tk.Toplevel(self.kok)
        win.title(f"Takım Detayı - {takim}")
        win.geometry("900x760")
        kart = gorunum.Kart(win)
        kart.pack(fill="both", expand=True)
        win.update_idletasks()
        kart.ciz(self._takim_bloklari(lig, takim, bilgi))
        self.durum_var.set("Hazır")

    def _takimlari_doldur(self):
        lig = self.lig_harita.get(self.lig_var.get(), "")
        try:
            adlar = veri.takim_adlari(lig or None)
        except Exception:
            adlar = []
        for mac in veri.tum_fiksturler():
            if not lig or mac.get("league") == lig:
                adlar.append(mac.get("home_team", ""))
                adlar.append(mac.get("away_team", ""))
        adlar = sorted(set(x for x in adlar if x))
        mevcut = self.takim_var.get()
        self.takim_combo["values"] = [""] + adlar
        if mevcut not in adlar:
            self.takim_var.set("")

    def _tarih_alanlari(self):
        ozel = self.tarih_var.get() == "Özel"
        self.bas_entry.configure(state="normal" if ozel else "disabled")
        self.bit_entry.configure(state="normal" if ozel else "disabled")

    def _filtre_temizle(self):
        self.lig_arama_var.set("")
        self.lig_var.set("Tümü")
        self.takim_var.set("")
        self.arama_var.set("")
        self.aktif_var.set(False)
        self.tarih_var.set("Tümü")
        self.bas_var.set("")
        self.bit_var.set("")
        self.min_guven_var.set(0)
        self.degerli_var.set(False)
        self.sonuc_var.set("Tümü")
        self.kaynak_var.set("Tümü")
        self._tarih_alanlari()
        self._ligleri_goster()
        self._puan_durumu_iste()
        self._yenile()

    def _yenile_planla(self, ms=300):
        """Debounce: art arda gelen istekler tek yenilemeye iner."""
        if self._yenile_job is not None:
            try:
                self.kok.after_cancel(self._yenile_job)
            except Exception:
                pass
        self._yenile_job = self.kok.after(ms, self._yenile)

    def _yenile(self):
        self._yenile_job = None
        self._yenile_nesil += 1
        nesil = self._yenile_nesil
        filtre = {
            "lig": self.lig_harita.get(self.lig_var.get(), ""),
            "takim": self.takim_var.get().strip(),
            "arama": self.arama_var.get().strip().lower(),
            "tarih": self.tarih_var.get(),
            "bas": self.bas_var.get().strip(),
            "bit": self.bit_var.get().strip(),
            "min_guven": int(self.min_guven_var.get()),
            "sonuc": self.sonuc_var.get(),
            "kaynak": self.kaynak_var.get(),
            "degerli": bool(self.degerli_var.get()),
        }
        threading.Thread(target=self._tahmin_hesapla, args=(filtre, nesil), daemon=True).start()

    def _tarih_gecer(self, md, filtre):
        if filtre["tarih"] == "Tümü":
            return True
        try:
            d = date.fromisoformat(str(md)[:10])
        except Exception:
            return False
        bugun = date.today()
        if filtre["tarih"] == "Bugün":
            return d == bugun
        if filtre["tarih"] == "Yarın":
            return d == bugun + timedelta(days=1)
        if filtre["tarih"] == "Bu hafta":
            return bugun <= d <= bugun + timedelta(days=7)
        if filtre["tarih"] == "Özel":
            bas = filtre["bas"] or "0000-00-00"
            bit = filtre["bit"] or "9999-99-99"
            return bas <= str(md)[:10] <= bit
        return True

    def _model(self, kod):
        """Lig modeli. Bellek önbelleği (lig, imza) ile anahtarlı: veri değişirken
        eğitimi süren eski bir model yeni imzanın yerine yazılamaz. Lig başına kilit:
        tahmin ve backtest thread'leri aynı ligi iki kez eğitmez, .pkl üst üste yazılmaz."""
        imza = f"{self.db_sayisi}:60:0.0016:4.0:0.3"
        anahtar = (kod, imza)
        m = self.modeller.get(anahtar)
        if m is not None:
            return m
        with self._model_kilit:
            kilit = self._lig_kilitleri.setdefault(kod, threading.Lock())
        with kilit:
            m = self.modeller.get(anahtar)
            if m is not None:
                return m
            yol = veri.MODEL_DIR / f"{re.sub(r'[^A-Za-z0-9_-]', '_', kod)}.pkl"
            if yol.exists():
                try:
                    paket = pickle.loads(yol.read_bytes())
                    if paket.get("imza") == imza:
                        self.modeller[anahtar] = paket["model"]
                        return paket["model"]
                except Exception as exc:
                    veri.log.warning("model dosyası okunamadı %s: %s", yol.name, exc)
            m = model.DixonColes().fit(veri.maclar(kod))
            try:
                gecici = yol.with_suffix(".pkl.tmp")
                gecici.write_bytes(pickle.dumps({"imza": imza, "model": m}, protocol=5))
                gecici.replace(yol)
            except Exception as exc:
                veri.log.warning("model dosyası yazılamadı %s: %s", yol.name, exc)
            self.modeller[anahtar] = m
            return m

    def _durum(self, lig, takim):
        anahtar = (lig, takim)
        if anahtar not in self.durum_cache:
            try:
                self.durum_cache[anahtar] = veri.takim_durumu(lig, takim)
            except Exception:
                self.durum_cache[anahtar] = {"risk": 0.0, "players": [], "news": [], "note": "Durum verisi alınamadı"}
        return self.durum_cache[anahtar]

    def _mac_tahmini(self, mac):
        """Tek maçın tüm tahmin paketi (filtreden bağımsız). Ekran ve tahmin karnesi
        aynı hesabı kullanır."""
        kod = mac.get("league", "")
        dc = self._model(kod)
        ev_ad, dep_ad = mac.get("home_team", ""), mac.get("away_team", "")
        ev_db = veri.kanonik_ad(kod, ev_ad)
        dep_db = veri.kanonik_ad(kod, dep_ad)
        yerel = dc.predict(ev_db, dep_db)
        # Model bu ligde hiç görmediği takıma lig ortalaması verir: işaretle
        tanimayan = [ad for ad, db in ((ev_ad, ev_db), (dep_ad, dep_db)) if db not in dc.att]
        kaynak = model.kaynak_olasilik(mac)
        piyasa = model.piyasa_olasilik(mac)
        ham_agirlik = {
            "yerel": 0.45,
            "kaynak": 0.20 if kaynak else 0.0,
            "piyasa": 0.35 if piyasa else 0.0,
        }
        toplam_agirlik = sum(ham_agirlik.values()) or 1.0
        agirliklar = {k: v / toplam_agirlik for k, v in ham_agirlik.items()}
        final = model.birlesik_tahmin(yerel, kaynak, piyasa, agirliklar)
        ev_durum = self._durum(kod, ev_ad)
        dep_durum = self._durum(kod, dep_ad)
        final_ham = final  # sakat/ceza düzeltmesi öncesi: karnede ayrı ölçülür
        final, risk = model.durum_duzeltme(final, ev_durum, dep_durum)
        gecikme = 0
        if mac.get("_fetched"):
            try:
                gecikme = (date.today() - date.fromisoformat(mac["_fetched"])).days
            except Exception:
                gecikme = 0
        guven = model.guven(final, gecikme, self.backtestler.get(kod))
        if risk > 0:
            guven = max(0, guven - min(6, int(risk)))
        if tanimayan:
            guven = max(0, guven - 15 * len(tanimayan))
        return {
            "mac": mac, "yerel": yerel, "kaynak": kaynak, "piyasa": piyasa,
            "final": final, "guven": guven, "agirliklar": agirliklar, "risk": risk,
            "ev_durum": ev_durum, "dep_durum": dep_durum,
            "ev_db": ev_db, "dep_db": dep_db, "tanimayan": tanimayan,
            "final_ham": final_ham,
            "deger": model.deger_analizi(mac, final),
        }

    def _tahmin_hesapla(self, filtre, nesil=None):
        try:
            self.kuyruk.put(("durum", "Tahminler hesaplanıyor"))
            fiksturler = veri.tum_fiksturler()
            adaylar = []
            for mac in fiksturler:
                if filtre["lig"] and mac.get("league") != filtre["lig"]:
                    continue
                if filtre["takim"] and filtre["takim"] not in (mac.get("home_team"), mac.get("away_team")):
                    continue
                if filtre["arama"] and filtre["arama"] not in f"{mac.get('home_team')} {mac.get('away_team')} {mac.get('league_name')}".lower():
                    continue
                if not self._tarih_gecer(mac.get("match_date", ""), filtre):
                    continue
                if filtre["kaynak"] != "Tümü" and filtre["kaynak"].lower() not in str(mac.get("_source", "")).lower():
                    continue
                adaylar.append(mac)
            sonuc = []
            toplam = max(1, len(adaylar))
            for i, mac in enumerate(adaylar, 1):
                if nesil is not None and nesil != self._yenile_nesil:
                    return  # kullanıcı filtreyi değiştirdi: boşuna hesaplama
                item = self._mac_tahmini(mac)
                final, guven = item["final"], item["guven"]
                if guven < filtre["min_guven"]:
                    continue
                secim = filtre["sonuc"]
                if secim == "Ev favorisi" and not (final["home"] >= final["draw"] and final["home"] >= final["away"]):
                    continue
                if secim == "X favorisi" and not (final["draw"] > final["home"] and final["draw"] > final["away"]):
                    continue
                if secim == "Dep favorisi" and not (final["away"] >= final["home"] and final["away"] >= final["draw"]):
                    continue
                if secim == "2,5 üst" and final["over_2.5"] < 0.5:
                    continue
                if secim == "KG var" and final["btts_yes"] < 0.5:
                    continue
                if filtre.get("degerli"):
                    dg = item.get("deger")
                    if not dg or dg["en_iyi"]["deger"] < model.DEGER_ESIK:
                        continue
                sonuc.append(item)
                if i % 10 == 0:
                    self._ilerleme(min(99, i * 100 // toplam), f"{i}/{toplam} maç işlendi")
            if nesil is not None and nesil != self._yenile_nesil:
                return  # bu arada yeni bir yenileme başladı: sonucu at
            self.kuyruk.put(("tahminler", (nesil, sonuc)))
            self.kuyruk.put(("kota", veri.kota_durumu()))
            self.kuyruk.put(("durum", f"{len(sonuc)} maç için tahmin hazır"))
        except Exception as exc:
            self.kuyruk.put(("uyari", f"Tahmin hatası: {exc}\n{traceback.format_exc(limit=2)}"))

    def _anahtar(self, kolon, item):
        mac = item["mac"]
        p = item["final"]
        if kolon == "Tarih":
            return f"{mac.get('match_date', '')} {mac.get('time', '')}"
        if kolon == "Lig":
            return mac.get("league_name", "")
        if kolon == "Ev Sahibi":
            return mac.get("home_team", "")
        if kolon == "Deplasman":
            return mac.get("away_team", "")
        if kolon == "1":
            return p["home"]
        if kolon == "X":
            return p["draw"]
        if kolon == "2":
            return p["away"]
        if kolon == "O2.5":
            return p["over_2.5"]
        if kolon == "Skor":
            return (p.get("top_scores") or [{"score": ""}])[0]["score"]
        if kolon == "Güven":
            return item["guven"]
        if kolon == "Değer":
            dg = item.get("deger")
            return dg["en_iyi"]["deger"] if dg else -9.0   # oransız maçlar en sona
        if kolon == "Durum":
            return item["risk"]
        if kolon == "Kaynak":
            return mac.get("_source", "")
        return ""

    def _siralama_uygula(self):
        kolon, desc = self.siralama
        return sorted(
            enumerate(self.tahminler),
            key=lambda pair: self._anahtar(kolon, pair[1]),
            reverse=desc,
        )

    def _siralama_yap(self, kolon):
        if self.siralama[0] == kolon:
            desc = not self.siralama[1]
        else:
            desc = kolon in ("1", "X", "2", "O2.5", "Değer", "Güven", "Durum")
        self.siralama = (kolon, desc)
        for ad, _ in self.kolonlar:
            if ad == kolon:
                self.tree.heading(ad, text=f"{self.kolon_basliklari.get(ad, ad)} {'▼' if desc else '▲'}")
            else:
                self.tree.heading(ad, text=self.kolon_basliklari.get(ad, ad))
        self._tahminleri_goster()

    def _tahminleri_goster(self):
        for row in self.tree.get_children():
            self.tree.delete(row)
        for idx, item in self._siralama_uygula():
            mac = item["mac"]
            p = item["final"]
            skor = (p.get("top_scores") or [{"score": "-", "p": 0}])[0]
            if item.get("tanimayan"):
                etiket = "tanimsiz"
            else:
                etiket = "yuksek" if item["guven"] >= 65 else ("riskli" if item["risk"] >= 1 else ("dusuk" if item["guven"] < 40 else ""))
            dg = item.get("deger")
            if dg and dg["en_iyi"]["deger"] >= model.DEGER_ESIK and etiket in ("", "dusuk", "yuksek"):
                etiket = "degerli"
            self.tree.insert(
                "", "end", iid=str(idx),
                values=(
                    tarih_kisa(mac.get("match_date", ""), mac.get("time", "")),
                    mac.get("league_name", mac.get("league", "")),
                    mac.get("home_team", ""),
                    mac.get("away_team", ""),
                    yuzde0(p["home"]), yuzde0(p["draw"]), yuzde0(p["away"]),
                    f"{skor['score']} ({yuzde0(skor.get('p', 0))})",
                    yuzde0(p["over_2.5"]),
                    deger_kisa(dg),
                    f"{item['guven']} · {guven_etiketi(item['guven'])}" + (" ⚠" if item.get("tanimayan") else ""),
                    risk_etiketi(item["risk"]) if item["risk"] > 0 else "-",
                    mac.get("_source", "-"),
                ),
                tags=(etiket,) if etiket else (),
            )

    def _kaynaklari_goster(self, item):
        for row in self.kaynak_tree.get_children():
            self.kaynak_tree.delete(row)
        agirliklar = item.get("agirliklar") or {}
        for ad, anahtar, tv in (
            ("Model (Dixon-Coles)", "yerel", item.get("yerel")),
            ("football-charts", "kaynak", item.get("kaynak")),
            ("Piyasa (ESPN)", "piyasa", item.get("piyasa")),
        ):
            if not tv:
                continue
            skor = (tv.get("top_scores") or [{"score": "-", "p": 0}])[0]
            self.kaynak_tree.insert(
                "", "end",
                values=(
                    ad, yuzde0(tv.get("home", 0)), yuzde0(tv.get("draw", 0)), yuzde0(tv.get("away", 0)),
                    f"{skor['score']} ({yuzde0(skor.get('p', 0))})",
                    yuzde0(tv.get("over_2.5", 0)), yuzde0(tv.get("btts_yes", 0)),
                    f"%{agirliklar.get(anahtar, 0) * 100:.0f}",
                ),
            )
        p = item["final"]
        skor = (p.get("top_scores") or [{"score": "-", "p": 0}])[0]
        self.kaynak_tree.insert(
            "", "end",
            values=(
                "Birleşik tahmin", yuzde0(p["home"]), yuzde0(p["draw"]), yuzde0(p["away"]),
                f"{skor['score']} ({yuzde0(skor.get('p', 0))})",
                yuzde0(p["over_2.5"]), yuzde0(p["btts_yes"]), "%100",
            ),
            tags=("birlesik",),
        )

    def _model_tanima_bloklari(self, item):
        mac = item["mac"]
        satir = []
        for etiket, ad, db in (("Ev sahibi", mac.get("home_team", ""), item.get("ev_db", "")),
                               ("Deplasman", mac.get("away_team", ""), item.get("dep_db", ""))):
            tanindi = ad not in (item.get("tanimayan") or [])
            satir.append([etiket, ad, db if db and db != ad else "aynı ad", "Tanındı" if tanindi else "TANINMADI"])
        b = [("tablo", ["Taraf", "Fikstürdeki ad", "Modeldeki ad", "Durum"], satir)]
        if item.get("tanimayan"):
            b.append(("uyari", "Model bu takımı tanımadı, lig ortalaması kullanıldı; güven "
                               f"{15 * len(item['tanimayan'])} puan düşürüldü. Takım Eşleme'den bağlayabilirsiniz."))
        return b

    def _mac_bloklari(self, item, tam=False):
        """Maç kartı. tam=False: seçimde anında çizilen özet; tam=True: ağdan kadro,
        takım istatistiği ve oran seyri de eklenir (thread'de çağrılır)."""
        mac = item["mac"]
        lig = mac.get("league", "")
        p = item["final"]
        ev, dep = mac.get("home_team", ""), mac.get("away_team", "")
        b = [("baslik", f"{ev}  –  {dep}",
              f"{tarih_tr(mac.get('match_date', ''), mac.get('time', ''))} · {mac.get('league_name', lig)}")]
        b.append(("bolum", "Maç sonucu tahmini"))
        b.append(("olasilik", ev, dep, p["home"], p["draw"], p["away"]))
        skorlar = (p.get("top_scores") or [])[:5]
        b.append(("oran_cubuk", [("2,5 gol üstü", p.get("over_2.5", 0)),
                                 ("Karşılıklı gol (KG var)", p.get("btts_yes", 0))]))
        g = item["guven"]
        r = item["risk"]
        b.append(("kv", [
            ("Beklenen gol", f"{ev} {p['expected_home_goals']:.1f}  –  {p['expected_away_goals']:.1f} {dep}"),
            ("En olası skorlar", "   ".join(f"{x['score']} ({yuzde0(x['p'])})" for x in skorlar) or "-"),
            ("Güven", f"{g}/100 · {guven_etiketi(g)}"),
            ("Eksik oyuncu riski", f"{r:.1f} · {risk_etiketi(r)}"),
        ]))
        if r > 0:
            b.append(("bilgi", "Eksik oyuncu riski nedeniyle olasılıklar düzeltildi ve güven "
                               f"{min(6, int(r))} puan düşürüldü."))

        b.append(("bolum", "Kaynaklar ne diyor?"))
        agirlik = item.get("agirliklar") or {}
        satir, vurgu = [], []
        for ad, anahtar, tv in (("Model (Dixon-Coles)", "yerel", item.get("yerel")),
                                ("football-charts", "kaynak", item.get("kaynak")),
                                ("Piyasa (ESPN)", "piyasa", item.get("piyasa"))):
            if not tv:
                satir.append([ad, "–", "–", "–", "–", "yok"])
                continue
            sk = (tv.get("top_scores") or [{"score": "-"}])[0]
            satir.append([ad, yuzde0(tv.get("home")), yuzde0(tv.get("draw")), yuzde0(tv.get("away")),
                          sk.get("score", "-"), f"%{agirlik.get(anahtar, 0) * 100:.0f}"])
        vurgu.append(len(satir))
        satir.append(["Birleşik tahmin", yuzde0(p["home"]), yuzde0(p["draw"]), yuzde0(p["away"]),
                      (skorlar[0]["score"] if skorlar else "-"), "%100"])
        b.append(("tablo", ["Kaynak", "Ev", "Ber.", "Dep.", "Skor", "Ağırlık"], satir, vurgu))

        oran = mac.get("odds") or {}
        ml = oran.get("moneyline") or {}
        if ml:
            def _o(t):
                t = ml.get(t) or {}
                return (t.get("close") or {}).get("odds") or (t.get("open") or {}).get("odds")
            b.append(("bolum", "Bahis oranları"))
            b.append(("tablo", ["", "1 (Ev)", "X (Ber.)", "2 (Dep.)", "Alt/Üst"],
                      [["Oran", gorunum.amerikan_ondalik(_o("home")), gorunum.amerikan_ondalik(_o("draw")),
                        gorunum.amerikan_ondalik(_o("away")), str(oran.get("overUnder", "-")).replace(".", ",")]]))
            b.append(("not", f"Ondalık oran (iddaa biçimi) · sağlayıcı: {oran.get('provider', '') or 'ESPN'}"))
            dg = item.get("deger")
            if dg:
                b.append(("bolum", "Değer: model piyasadan ne kadar farklı?"))
                satir, vurgu = [], []
                for i, s in enumerate(dg["secenekler"]):
                    etiket, _ = kupon.deger_etiketi(s["deger"])
                    satir.append([s["etiket"], f"{s['oran']:.2f}".replace(".", ","),
                                  yuzde0(s["piyasa"]), yuzde0(s["bizim"]), etiket])
                    if s is dg["en_iyi"] and s["deger"] >= model.DEGER_ESIK:
                        vurgu.append(i)
                b.append(("tablo", ["Seçim", "Oran", "Piyasa (1/oran)", "Bizim", "Değer"], satir, vurgu))
                b.append(("not", f"Değer = bizim olasılık × oran − 1 · +%5 üstü değerli · piyasa kâr payı "
                                 f"%{dg['marj'] * 100:.1f}. Bizim olasılık piyasayı da %35 ağırlıkla içerdiği için "
                                 "değerler temkinlidir."))
                b.append(("uyari", "Bu oranlar ESPN'in yabancı sağlayıcısına ait. iddaa oranları genelde daha düşüktür; "
                                   "oynamadan önce iddaa oranını Kupon Kontrol sekmesinde yeniden değerlendirin. "
                                   "Model isabeti Karne'de; tahminler bilgi amaçlıdır."))
            if tam:
                try:
                    gecmis = akis.oran_gecmisi(mac)
                except Exception:
                    gecmis = []
                if len(gecmis) > 1:
                    b.append(("kv", [("Oran seyri", "otomatik takibin kaydettiği olasılıklar (marjsız)")]))
                    b.append(("tablo", ["Zaman", "Ev", "Beraberlik", "Deplasman"],
                              [[str(x["zaman"])[5:16].replace("T", " ").replace("-", "."),
                                yuzde0(x["p_ev"]), yuzde0(x["p_ber"]), yuzde0(x["p_dep"])] for x in gecmis[-8:]]))
        b.append(("bolum", "Yasal oyun"))
        b.append(("baglanti", [
            (f"iddaa'da bu maçı aç ({iddaa_arama_kelimesi(ev)} araması)", iddaa_arama_url(ev)),
            (f"Bulunmazsa deplasmanla ara ({iddaa_arama_kelimesi(dep)})", iddaa_arama_url(dep)),
            ("iddaa futbol programının tamamı", IDDAA_PROGRAM),
        ]))
        b.append(("not", "Bağlantı iddaa futbol programını takım adıyla süzülmüş açar; kuponu orada "
                         "oranlara tıklayarak yaparsınız (giriş sizde)."))
        b.append(("not", "Türkiye'de spor bahsi yalnız iddaa ve lisanslı bayileri üzerinden yasaldır; "
                         "lisanslı bayilerde oranlar aynıdır. Yurt dışı bahis siteleri yasa dışıdır."))

        fm = mac.get("form") or {}
        if fm.get("home") or fm.get("away"):
            b.append(("bolum", "Son maçlar (form)"))
            b.append(("form", ev, fm.get("home", "")))
            b.append(("form", dep, fm.get("away", "")))
            b.append(("not", "G: galibiyet · B: beraberlik · M: mağlubiyet (soldan sağa eskiden yeniye)"))

        if tam:
            b.append(("bolum", "Sakat / cezalı ve haberler"))
            for takim, eski in ((ev, item["ev_durum"]), (dep, item["dep_durum"])):
                try:
                    durum = veri.takim_durumu(lig, takim, roster=True)
                except Exception:
                    durum = eski
                rk = durum.get("risk", 0) or 0
                b.append(("kv", [(takim, f"risk {rk:.1f} · {risk_etiketi(rk)}")]))
                oyuncular = durum.get("players") or []
                if oyuncular:
                    b.append(("tablo", ["Oyuncu", "Durum"], [[o.get("name", "?"), o.get("status", "-")] for o in oyuncular[:6]]))
                if durum.get("news"):
                    b.append(("liste", durum["news"][:3]))
                if not oyuncular and not durum.get("news"):
                    b.append(("not", "Kayıtlı sakat/ceza ya da haber yok."))

            b.append(("bolum", "Bu sezon"))
            try:
                liste = veri.takim_sluglari(lig)
            except Exception:
                liste = []
            satir = []
            formlar = []
            for takim in (ev, dep):
                slug = next((x.get("slug") for x in liste if x.get("team") == takim), slug_yap(takim))
                try:
                    rr = (veri.takim_detay(lig, slug, takim) or {}).get("ranking") or {}
                except Exception:
                    rr = {}
                if not rr:
                    satir.append([takim, "-", "-", "-", "-", "-", "-", "-", "-"])
                    continue
                satir.append([takim, rr.get("position", "-"), rr.get("played", "-"), rr.get("won", "-"),
                              rr.get("drawn", "-"), rr.get("lost", "-"),
                              f"{rr.get('goals_for', '-')}:{rr.get('goals_against', '-')}",
                              rr.get("points", "-") if rr.get("points") not in (None, "") else "-",
                              f"%{rr['over_25_percentage']}" if rr.get("over_25_percentage") not in (None, "", "-") else "-"])
                if rr.get("last_5_form"):
                    formlar.append((takim, rr["last_5_form"]))
            b.append(("tablo", ["Takım", "Sıra", "Oyn.", "G", "B", "M", "Gol", "Puan", "2,5 üst"], satir))
            b.append(("not", "Oyn.: oynanan · G/B/M: galibiyet/beraberlik/mağlubiyet · Gol: atılan:yenilen"))
            for takim, f in formlar:
                b.append(("form", f"{takim} son 5", f))

        tm = veri.transfermarkt_linkleri(lig) + [x for t in (ev, dep) for x in veri.transfermarkt_linkleri(None, t)]
        if tm:
            b.append(("bolum", "Eksik oyuncular (Transfermarkt)"))
            b.append(("not", "Güncel sakat ve cezalı listesi için tıklayın; tarayıcınızda açılır. "
                             "Sitenin kurallarına uymak için program Transfermarkt'tan veri çekmez."))
            b.append(("baglanti", tm))

        b.append(("bolum", "Model takım eşleşmesi"))
        b.extend(self._model_tanima_bloklari(item))
        if tam:
            bt = self.backtestler.get(lig)
            b.append(("bolum", "Geriye dönük test"))
            if bt:
                b.append(("kv", [("Doğru tahmin oranı", f"%{bt['accuracy'] * 100:.1f} ({bt['n']} maç)"),
                                 ("Log-kayıp", f"{bt['logloss']:.3f}  (düşük daha iyi)"),
                                 ("RPS", f"{bt['rps']:.3f}  (düşük daha iyi)")]))
            else:
                b.append(("not", "Bu lig için henüz geriye dönük test yapılmadı (üstteki Backtest düğmesi)."))
            b.append(("not", "Güven puanı olasılıksal bir ölçüdür; sakat/ceza verileri eksik olabilir."))
        else:
            b.append(("bilgi", "Kadro, sakatlar, sezon istatistikleri ve oran seyri için satıra çift tıklayın."))
        return b

    def _secim(self, event=None):
        sec = self.tree.selection()
        if not sec:
            return
        self.secili = int(sec[0])
        item = self.tahminler[self.secili]
        self.detay.ciz(self._mac_bloklari(item, tam=False))
        self._kaynaklari_goster(item)
        self._puan_durumu_iste(item["mac"].get("league", ""))

    def _detay_goster(self):
        if self.secili is None:
            return
        self.detay.yazi("Ayrıntılar getiriliyor…", "bilgi")
        threading.Thread(target=self._detay_hesapla, args=(self.secili,), daemon=True).start()

    def _detay_hesapla(self, indeks):
        try:
            self.kuyruk.put(("detay", self._mac_bloklari(self.tahminler[indeks], tam=True)))
        except Exception as exc:
            self.kuyruk.put(("uyari", f"Detay hatası: {exc}\n{traceback.format_exc(limit=2)}"))

    def _backtest(self):
        lig = self.lig_harita.get(self.lig_var.get(), "")
        if not lig:
            messagebox.showinfo("Backtest", "Önce bir lig seç.")
            return
        threading.Thread(target=self._backtest_hesapla, args=(lig,), daemon=True).start()

    def _backtest_hesapla(self, lig):
        try:
            self.kuyruk.put(("durum", f"{lig} için backtest çalışıyor"))
            sonuc = model.geriye_donuk_test(veri.maclar(lig))
            self.kuyruk.put(("backtest", (lig, sonuc)))
        except Exception as exc:
            self.kuyruk.put(("uyari", str(exc)))

    # --- Takım eşleme -------------------------------------------------------
    def _esleme_ozeti_gonder(self):
        try:
            rapor = veri.eslesme_raporu()
            self.kuyruk.put(("esleme_ozet", sum(1 for x in rapor if x["yontem"] == "eslesmedi")))
        except Exception:
            pass

    def _esleme_penceresi(self):
        win = tk.Toplevel(self.kok)
        win.title("Takım Eşleme - fikstür adı ↔ geçmiş veri adı")
        win.geometry("1060x680")

        ust = ttk.Frame(win, padding=(10, 8))
        ust.pack(fill="x")
        ttk.Label(
            ust,
            text="Model yalnız geçmiş verideki (veri.db) adları tanır. Eşleşmeyen ya da yanlış eşleşen adı seçip doğru takımı bağlayın.",
            foreground="#475569",
        ).pack(anchor="w")
        filtre = ttk.Frame(win, padding=(10, 0))
        filtre.pack(fill="x")
        goster_var = tk.StringVar(value="Kontrol gerekenler")
        ttk.Label(filtre, text="Göster:").pack(side="left")
        goster = ttk.Combobox(
            filtre, textvariable=goster_var, width=20, state="readonly",
            values=["Kontrol gerekenler", "Eşleşmeyenler", "Tümü"],
        )
        goster.pack(side="left", padx=(4, 12))
        ara_var = tk.StringVar()
        ttk.Label(filtre, text="Ara:").pack(side="left")
        ttk.Entry(filtre, textvariable=ara_var, width=22).pack(side="left", padx=(4, 12))
        ozet_var = tk.StringVar()
        ttk.Label(filtre, textvariable=ozet_var, foreground="#64748b").pack(side="left")

        kolonlar = [("Lig", 110), ("Fikstür adı", 250), ("Geçmiş veri adı", 210), ("Veri ligi", 100), ("Yöntem", 110), ("Skor", 60), ("Kaynak", 110)]
        tree = ttk.Treeview(win, columns=[k for k, _ in kolonlar], show="headings", height=20)
        for k, g in kolonlar:
            tree.heading(k, text=k)
            tree.column(k, width=g, anchor="w")
        tree.tag_configure("eslesmedi", background="#fdecec")
        tree.tag_configure("kontrol", background="#fff4e5")
        tree.tag_configure("elle", background="#e0f2fe")
        tree.pack(fill="both", expand=True, padx=10, pady=8)

        alt = ttk.Frame(win, padding=(10, 4, 10, 10))
        alt.pack(fill="x")
        secili_var = tk.StringVar(value="Bir satır seçin.")
        ttk.Label(alt, textvariable=secili_var, width=48).grid(row=0, column=0, sticky="w")
        hedef_var = tk.StringVar()
        hedef = ttk.Combobox(alt, textvariable=hedef_var, width=34)
        hedef.grid(row=0, column=1, padx=6)
        ttk.Button(alt, text="Bağla", command=lambda: kaydet(hedef_var.get().split("  [")[0])).grid(row=0, column=2, padx=3)
        ttk.Button(alt, text="Veride yok", command=lambda: kaydet("")).grid(row=0, column=3, padx=3)
        ttk.Button(alt, text="Otomatikleri yeniden hesapla", command=lambda: yeniden()).grid(row=0, column=4, padx=(14, 0))

        durum = {"rapor": [], "satir": None}
        kontrol_yontem = {"eslesmedi", "benzerlik", "ters_kapsama", "diger_lig"}

        def doldur():
            for r in tree.get_children():
                tree.delete(r)
            mod = goster_var.get()
            ara = ara_var.get().strip().lower()
            gorunen = 0
            for i, x in enumerate(durum["rapor"]):
                if mod == "Eşleşmeyenler" and x["yontem"] != "eslesmedi":
                    continue
                if mod == "Kontrol gerekenler" and x["yontem"] not in kontrol_yontem:
                    continue
                if ara and ara not in f"{x['kaynak_ad']} {x['db_ad']} {x['lig']}".lower():
                    continue
                if x["yontem"] == "eslesmedi":
                    tag = "eslesmedi"
                elif x["yontem"] == "elle":
                    tag = "elle"
                elif x["yontem"] in kontrol_yontem:
                    tag = "kontrol"
                else:
                    tag = ""
                tree.insert("", "end", iid=str(i), tags=(tag,) if tag else (), values=(
                    x["lig"], x["kaynak_ad"], x["db_ad"] or "—", x["db_lig"] or "",
                    x["yontem"], f"{x['skor']:.2f}" if x["skor"] else "", x.get("kaynak", ""),
                ))
                gorunen += 1
            tum = durum["rapor"]
            ozet_var.set(
                f"{len(tum)} ad · {sum(1 for x in tum if x['yontem'] == 'eslesmedi')} eşleşmeyen · "
                f"{sum(1 for x in tum if x['yontem'] in kontrol_yontem - {'eslesmedi'})} kontrol önerilen · "
                f"{gorunen} gösteriliyor"
            )

        def yukle():
            ozet_var.set("Hesaplanıyor...")

            def is_():
                try:
                    rapor = veri.eslesme_raporu()
                except Exception as exc:
                    rapor = []
                    self.kuyruk.put(("uyari", f"Eşleme raporu alınamadı: {exc}"))
                win.after(0, lambda: (durum.update(rapor=rapor), doldur()))
            threading.Thread(target=is_, daemon=True).start()

        def sec(event=None):
            s = tree.selection()
            if not s:
                return
            x = durum["rapor"][int(s[0])]
            durum["satir"] = x
            secili_var.set(f"{x['lig']} · {x['kaynak_ad']}")
            try:
                kendi, diger = veri.lig_db_adlari(x["lig"])
            except Exception:
                kendi, diger = [], []
            lig_kodlari = {}
            try:
                lig_kodlari = veri._genel_dizin_al()["lig"]
            except Exception:
                pass
            hedef["values"] = kendi + [f"{a}  [{lig_kodlari.get(a, '')}]" for a in diger]
            hedef_var.set(x["db_ad"] if x["db_ad"] in kendi else (f"{x['db_ad']}  [{x['db_lig']}]" if x["db_ad"] else ""))

        def kaydet(db_ad):
            x = durum["satir"]
            if not x:
                messagebox.showinfo("Takım Eşleme", "Önce bir satır seçin.", parent=win)
                return
            veri.elle_esle(x["lig"], x["kaynak_ad"], db_ad.strip())
            self.db_sayisi = veri.veri_imzasi()
            self.modeller.clear()
            yeni = veri.kanonik_bilgi(x["lig"], x["kaynak_ad"])
            x.update(yeni)
            doldur()
            self.durum_var.set(f"Eşleme kaydedildi: {x['kaynak_ad']} → {db_ad or 'veride yok'}")
            self._esleme_ozeti_gonder()
            self._yenile()

        def yeniden():
            if not messagebox.askyesno(
                "Takım Eşleme",
                "Otomatik eşlemeler silinip yeniden hesaplanacak. Elle yaptığınız eşlemeler korunur. Devam edilsin mi?",
                parent=win,
            ):
                return
            veri.eslemeleri_sifirla()
            self.db_sayisi = veri.veri_imzasi()
            self.modeller.clear()
            yukle()
            self._esleme_ozeti_gonder()
            self._yenile()

        tree.bind("<<TreeviewSelect>>", sec)
        goster.bind("<<ComboboxSelected>>", lambda e: doldur())
        ara_var.trace_add("write", lambda *a: doldur())
        yukle()

    # --- Aşama 4: özet kartları ---------------------------------------------------
    KART_TANIM = [  # (anahtar, başlık, tıklanınca)
        ("bugun", "Bugün", None),
        ("ekran", "Listedeki maç", None),
        ("oran", "Piyasa oranı olan", None),
        ("olay", "Yeni gelişme", "olay"),
        ("karne", "Tahmin karnesi", "karne"),
        ("kaynak", "Kaynaklar", "saglik"),
    ]

    def _kart_seridi(self):
        self.serit = tk.Frame(self.kok, bg="#f1f5f9")
        self.serit.pack(fill="x", padx=10, pady=(0, 2))
        self._kartlar = {}
        for i, (anahtar, baslik, hedef) in enumerate(self.KART_TANIM):
            kutu = tk.Frame(self.serit, bg="#ffffff", highlightbackground="#e2e8f0", highlightthickness=1,
                            padx=12, pady=6, cursor="hand2" if hedef else "arrow")
            kutu.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 8, 0), pady=4)
            self.serit.columnconfigure(i, weight=1, uniform="kart")
            serit_renk = tk.Frame(kutu, bg="#cbd5e1", height=3)
            serit_renk.pack(fill="x", pady=(0, 4))
            l1 = tk.Label(kutu, text=baslik, bg="#ffffff", fg="#64748b", font=("Segoe UI", 9), anchor="w")
            l1.pack(fill="x")
            l2 = tk.Label(kutu, text="…", bg="#ffffff", fg="#0f172a", font=("Segoe UI Semibold", 16), anchor="w")
            l2.pack(fill="x")
            l3 = tk.Label(kutu, text="", bg="#ffffff", fg="#64748b", font=("Segoe UI", 8), anchor="w")
            l3.pack(fill="x")
            self._kartlar[anahtar] = (serit_renk, l2, l3)
            if hedef:
                for w in (kutu, l1, l2, l3, serit_renk):
                    w.bind("<Button-1>", lambda e, h=hedef: self._kart_tikla(h))

    def _kart_tikla(self, hedef):
        if hedef == "olay":
            self.defter.select(self.olay_sekme)
        elif hedef == "karne":
            self.defter.select(self.karne_sekme)
        elif hedef == "saglik":
            self._saglik_penceresi()

    def _kart_yaz(self, anahtar, deger, alt="", renk="#cbd5e1"):
        serit_renk, l2, l3 = self._kartlar[anahtar]
        serit_renk.configure(bg=renk)
        l2.configure(text=deger)
        l3.configure(text=alt)

    def _kartlari_guncelle(self, _=None):
        try:
            bugun_s = date.today().isoformat()
            tum = veri.tum_fiksturler()
            bugun = [m for m in tum if str(m.get("match_date", ""))[:10] == bugun_s]
            canli = akis.canli_sayisi()
            self._kart_yaz("bugun", f"{len(bugun)} maç",
                           f"{canli} maç şu an oynanıyor" if canli else "şu an canlı maç yok",
                           "#16a34a" if canli else "#cbd5e1")
            t = self.tahminler
            yuksek = sum(1 for x in t if x["guven"] >= 65)
            self._kart_yaz("ekran", str(len(t)), f"{yuksek} yüksek güvenli · süzgece göre", "#2563eb")
            oranli = sum(1 for x in t if x.get("piyasa"))
            self._kart_yaz("oran", f"{oranli} / {len(t)}",
                           f"%{oranli * 100 // len(t)} maçta ESPN oranı" if t else "", "#7c3aed")
            n = akis.okunmamis_sayisi()
            self._kart_yaz("olay", str(n), "okunmamış · tıkla: Gelişmeler" if n else "yeni bir şey yok",
                           "#ea580c" if n else "#cbd5e1")
            k = akis.karne_ozet()
            b = next((x for x in k["ozet"] if x["kaynak"].startswith("Birleşik (")), None)
            if b and b["n"]:
                self._kart_yaz("karne", f"%{b['dogruluk'] * 100:.0f} isabet",
                               f"{b['n']} maç · log-kayıp {b['logloss']:.2f}", "#0891b2")
            else:
                self._kart_yaz("karne", "henüz yok", f"{akis.bekleyen_tahmin_sayisi()} tahmin sonucunu bekliyor")
            oz = getattr(self, "_son_saglik", None)
            if oz:
                kullanilan = [x for x in oz["kaynaklar"] if x["sinif"] != "bos"]
                sorunlu = [x["ad"] for x in kullanilan if x["sinif"] in ("orta", "kotu")]
                if sorunlu:
                    self._kart_yaz("kaynak", f"⚠ {len(sorunlu)} sorunlu", ", ".join(sorunlu)[:40], "#dc2626")
                else:
                    self._kart_yaz("kaynak", f"{len(kullanilan)} / {len(kullanilan)} sağlıklı",
                                   "son 24 saat · tıkla: ayrıntı", "#16a34a")
            else:
                self._kart_yaz("kaynak", "ölçülüyor", "ilk otomatik kontrolden sonra")
        except Exception:
            veri.log.exception("özet kartları")

    # --- Aşama 4: kaynak sağlığı ---------------------------------------------------
    def _saglik_dugme(self, oz):
        sorunlu = [k["ad"] for k in oz.get("kaynaklar", []) if k["sinif"] in ("orta", "kotu")]
        self.saglik_btn_var.set(f"Kaynak Sağlığı (⚠ {len(sorunlu)})" if sorunlu else "Kaynak Sağlığı ✓")
        self._son_saglik = oz

    def _sure(self, ms):
        if ms is None:
            return "-"
        return f"{ms / 1000:.1f} sn" if ms >= 1000 else f"{ms} ms"

    def _ne_zaman(self, iso):
        if not iso:
            return "hiç"
        try:
            t = datetime.fromisoformat(str(iso)[:19])
        except ValueError:
            return str(iso)
        fark = (datetime.now() - t).total_seconds()
        if fark < 90:
            return "az önce"
        if fark < 3600:
            return f"{int(fark // 60)} dk önce"
        if fark < 86400:
            return f"{int(fark // 3600)} sa önce"
        return f"{int(fark // 86400)} gün önce ({t:%d.%m %H:%M})"

    def _saglik_bloklari(self, saat):
        oz = saglik.ozet(saat)
        taz = akis.tazelik_ozeti()
        donem = {1: "son 1 saat", 24: "son 24 saat", 168: "son 7 gün"}.get(saat, f"son {saat} saat")
        b = [("baslik", "Kaynak Sağlığı",
              f"{donem} · {oz.get('toplam', 0)} istek kaydı · {datetime.now():%H:%M} itibarıyla")]
        b.append(("bilgi", "Başarı oranına yalnız geçici arızalar (zaman aşımı, sunucu hatası, ağ) girer. "
                           "Kaynakta hiç olmayan lig/uç noktalar (HTTP 400/404) ayrıca listelenir."))
        b.append(("bolum", "Kaynaklar"))
        kota = veri.kota_durumu()
        for k in oz["kaynaklar"]:
            olc = [("İstek", str(k["istek"])),
                   ("Başarı", f"%{k['basari'] * 100:.0f}" if k["istek"] else "-"),
                   ("Ortalama süre", self._sure(k["ort_ms"])),
                   ("Son başarılı", self._ne_zaman(k["son_ok"])),
                   ("Önbellekten", f"{k['onbellek']} yanıt"),
                   ("İndirilen", f"{k['veri_kb']:,} KB".replace(",", "."))]
            if k["anahtar"] == "football-charts":
                olc.append(("Günlük kota", f"{kota['remaining']}/{kota['limit']} kaldı"))
            dip = ""
            if k["son_hata"]:
                dip = f"Son hata ({self._ne_zaman(k['son_hata_zaman'])}): {k['son_hata']}"
            if k["yedek"]:
                dip += ("\n" if dip else "") + f"Hata anında {k['yedek']} kez eski önbellekle devam edildi."
            if k["desteksiz"]:
                dip += ("\n" if dip else "") + f"{k['desteksiz']} istek kaynakta olmayan uç noktaya gitti (aşağıda)."
            if not k["istek"]:
                olc = []
                dip = (f"Bu dönemde ağa çıkılmadı; {k['onbellek']} yanıt önbellekten verildi."
                       if k["onbellek"] else "Bu dönemde bu kaynağa ihtiyaç olmadı.")
                if k["son_ok"]:
                    dip += f" Son başarılı istek: {self._ne_zaman(k['son_ok'])}."
            b.append(("durum_kart", k["ad"], k["durum"], k["sinif"], k["aciklama"], olc, dip))
        if oz["desteksiz"]:
            b.append(("bolum", "Kaynakta olmayan uç noktalar"))
            b.append(("tablo", ["Kaynak", "Uç nokta", "Kod", "İstek", "Örnek"],
                      [[d["kaynak"], d["uc"], d["kod"], d["n"], d["ornek"][:34]] for d in oz["desteksiz"][:15]]))
            b.append(("not", "Bu istekler o lig için veri olmadığını gösterir; diğer kaynaklar devreye girer."))
        if oz["son_hatalar"]:
            b.append(("bolum", "Son geçici hatalar"))
            b.append(("tablo", ["Zaman", "Kaynak", "Uç nokta", "Hata"],
                      [[str(r["zaman"])[11:16], saglik.AD.get(r["kaynak"], r["kaynak"]), r["uc"],
                        str(r["hata"] or "")[:60]] for r in oz["son_hatalar"]]))
        b.append(("bolum", "Veri tazeliği"))
        b.append(("kv", [
            ("Fikstür dosyası", self._ne_zaman(taz["fikstur_dosya"])),
            ("Sezon sonuçları", f"{taz['sonuc']['n']} maç · son maç {tarih_tr(taz['sonuc']['son_mac'] or '')}"
                                f" · eşitleme {self._ne_zaman(taz['sonuc']['guncelleme'])}"),
            ("Gelişmeler", f"{taz['olay']['n']} kayıt · son {self._ne_zaman(taz['olay']['son'])}"),
            ("Tahmin karnesi", f"{taz['karne']['degerlendirilen']} değerlendirildi · "
                               f"{taz['karne']['bekleyen']} sonuç bekliyor"),
            ("Otomatik takip", (f"açık · son kontrol {self._takip_saat}" if self._takip_saat else "açık · henüz kontrol yok")
                               if self.takip_var.get() else "kapalı"),
        ]))
        ad = {k: a for a, k in self.lig_harita.items() if k}
        satir = []
        bos = [l for l in taz["ligler"] if not l["mac"]]
        for l in (x for x in taz["ligler"] if x["mac"]):
            satir.append([ad.get(l["lig"], l["lig"])[:30], l["kaynak"][:22], l["yakin"],
                          f"{l['oranli']}/{l['yakin']}" if l["espn"] else "ESPN yok",
                          tarih_tr(l["kontrol"]) if l["kontrol"] != "-" else "-",
                          l["zengin"][11:16] if l["zengin"] != "-" else "-"])
        b.append(("tablo", ["Lig", "Fikstür kaynağı", "7 gün maç", "Oranlı", "Son kontrol", "Oran saati"], satir))
        b.append(("not", "Oranlı: önümüzdeki 7 günde ESPN oranı bulunan maç / toplam maç."))
        if bos:
            b.append(("not", f"Fikstürü bulunamayan {len(bos)} lig gösterilmedi: "
                             + ", ".join(ad.get(l["lig"], l["lig"]) for l in bos[:12]) + ("…" if len(bos) > 12 else "")))
        return b

    def _saglik_penceresi(self):
        win = tk.Toplevel(self.kok)
        win.title("Kaynak Sağlığı")
        win.geometry("860x820")
        cubuk = ttk.Frame(win, padding=(10, 6))
        cubuk.pack(fill="x")
        ttk.Label(cubuk, text="Dönem:").pack(side="left")
        donem = tk.StringVar(value="Son 24 saat")
        secim = ttk.Combobox(cubuk, textvariable=donem, width=12, state="readonly",
                             values=["Son 1 saat", "Son 24 saat", "Son 7 gün"])
        secim.pack(side="left", padx=(4, 10))
        kart = gorunum.Kart(win)
        kart.pack(fill="both", expand=True)

        def yukle(*_):
            saat = {"Son 1 saat": 1, "Son 24 saat": 24, "Son 7 gün": 168}[donem.get()]
            kart.yazi("Hesaplanıyor…", "bilgi")

            def is_():
                try:
                    bloklar = self._saglik_bloklari(saat)
                except Exception as exc:
                    veri.log.exception("kaynak sağlığı ekranı")
                    bloklar = [("uyari", f"Sağlık özeti alınamadı: {exc}")]
                win.after(0, lambda: kart.ciz(bloklar) if win.winfo_exists() else None)
            threading.Thread(target=is_, daemon=True).start()

        secim.bind("<<ComboboxSelected>>", yukle)
        ttk.Button(cubuk, text="Yenile", command=yukle).pack(side="left")
        ttk.Label(cubuk, text="Her dış istek süresi ve sonucuyla kaydedilir (14 gün saklanır).",
                  foreground="#64748b").pack(side="left", padx=12)
        win.after(150, yukle)

    def _veri_guncelle(self):
        threading.Thread(target=self._guncelle, daemon=True).start()

    def _guncelle(self):
        if not self._veri_kilit.acquire(timeout=1):
            self.kuyruk.put(("uyari", "Başka bir güncelleme / otomatik kontrol sürüyor; birazdan tekrar deneyin"))
            return
        try:
            self._guncelle_ic()
        finally:
            self._veri_kilit.release()

    def _guncelle_ic(self):
        try:
            self._ilerleme(5, "Geçmiş veri yeniden indiriliyor")
            veri.gecmis_sagla(self._ilerleme, zorla=True)
            self._ilerleme(60, "Lig listesi yenileniyor")
            veri.ligler_sagla(zorla=True)
            self._ilerleme(70, "Fikstürler yenileniyor")
            veri.fikstur_sagla(self._ilerleme, zorla=True, max_fc=6)
            ozet = self._sonuclari_esitle(zorla=True)
            self.modeller.clear()
            self.durum_cache.clear()
            self.puan_cache.clear()
            self.db_sayisi = veri.veri_imzasi()
            self.kuyruk.put(("ligler", veri.avrupa_ligleri()))
            self.kuyruk.put(("kota", veri.kota_durumu()))
            self._esleme_ozeti_gonder()
            self._ilerleme(100, "Güncelleme tamamlandı")
            self.kuyruk.put(("yenile", None))
            self.kuyruk.put(("durum", self._hazir_metni(ozet)))
        except veri.LimitError as exc:
            self.kuyruk.put(("uyari", str(exc)))
            self.kuyruk.put(("yenile", None))
        except Exception as exc:
            self.kuyruk.put(("uyari", f"Güncelleme hatası: {exc}"))
            self.kuyruk.put(("yenile", None))


if __name__ == "__main__":
    kok = tk.Tk()
    Uygulama(kok)
    kok.mainloop()
