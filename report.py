"""
report.py — GTFS Doğrulama Raporu Üretici (GENİŞLETİLMİŞ)

İki çıktı biçimi:
  1. HTML  — tarayıcıda açılabilir, filtreli, interaktif rapor
  2. JSON  — CI/CD ve programatik tüketim için
"""

from __future__ import annotations
import csv
import glob
import html
import json
import os
from collections import Counter
from urllib.parse import quote
from validator import ValidationReport
from rules_engine import Issue, RuleGroup


GROUP_LABELS = {
    RuleGroup.STRUCTURE: "Yapı",
    RuleGroup.RELATIONS: "İlişkiler",
    RuleGroup.QUALITY:   "Veri Kalitesi",
    RuleGroup.SMARTCARD: "Akıllı Kart",
    RuleGroup.VALIDATOR: "Araç / Plaka",
    RuleGroup.OCCUPANCY: "Doluluk",
    RuleGroup.ALIGHTING: "İniş Tahmini",
    RuleGroup.STATS:     "İstatistik",
}

GROUP_ICONS = {
    RuleGroup.STRUCTURE: "⬡",
    RuleGroup.RELATIONS: "⇌",
    RuleGroup.QUALITY:   "◈",
    RuleGroup.SMARTCARD: "◉",
    RuleGroup.VALIDATOR: "🚍",
    RuleGroup.OCCUPANCY: "👥",
    RuleGroup.ALIGHTING: "🚏",
    RuleGroup.STATS:     "∑",
}

# Harita tanımları: (dosya adı, başlık, kısa açıklama, ikon, uzun açıklama)
MAP_DEFINITIONS = [
    (
        "pressure_heatmap.html",
        "Durak Yoğunluğu",
        "Isı haritası",
        "🌡️",
        "Duraklarda gerçekleşen geçiş sayısını ısı haritası olarak gösterir. Kırmızı/sıcak bölgeler en çok kullanılan durakları, mavi/soğuk bölgeler ise az kullanılan durakları temsil eder. Ağ yükünü ve yoğunluk noktalarını tespit etmek için kullanılır."
    ),
    (
        "anomaly_analysis_map.html",
        "Anomali Analizi",
        "Anormal duraklar",
        "⚠️",
        "Ortalamadan 2 standart sapma üzerinde geçiş sayısına sahip durakları işaretler. Bu duraklar beklenmedik derecede yoğun kullanım gösteren, incelenmesi gereken noktalardır. Veri kalitesi sorunlarını veya gerçek yoğunluk anormalliklerini ortaya koyar."
    ),
    (
        "route_flow_map.html",
        "Güzergah Akışı",
        "Hat × durak yoğunluğu",
        "🔀",
        "Her hattın her durağındaki geçiş yoğunluğunu daire büyüklüğüyle gösterir. Büyük daireler o hat için o durağın ne kadar kritik olduğunu gösterir. Hat bazlı yük dağılımını ve kritik durakları analiz etmek için kullanılır."
    ),
    (
        "transfer_analysis_map.html",
        "Aktarma Analizi",
        "Aktarma yoğunluğu",
        "🔁",
        "Durak bazlı aktarma yoğunluğunu görselleştirir. Büyük yeşil daireler çok sayıda seferin geçtiği aktarma düğümlerini gösterir. Ağdaki kritik aktarma noktalarını ve yolcu transferi yükünü analiz etmek için kullanılır."
    ),
    (
        "network_stops_map.html",
        "Ağ Durakları",
        "Tüm durakların dağılımı",
        "📍",
        "GTFS feed'indeki tüm durakları harita üzerinde gösterir. Coğrafi kapsama alanını, durak dağılımını ve olası koordinat hatalarını (yanlış konumlandırılmış duraklar) tespit etmek için kullanılır."
    ),
    (
        "route_lines_map.html",
        "Güzergah Hatları",
        "Shape bazlı çizgiler",
        "🗺️",
        "shapes.txt dosyasındaki geometri verilerini kullanarak hat güzergahlarını çizer. Güzergah geometrisinin doğruluğunu, hizmet alanını ve hatların coğrafi dağılımını görsel olarak doğrulamak için kullanılır."
    ),
    (
        "gidis_donus_map.html",
        "Gidiş-Dönüş",
        "Hat seçimli yön haritası",
        "↔️",
        "Seçilen hat için gidiş (mavi) ve dönüş (kırmızı) yönündeki durakları ayrı renklerle gösterir. Sağ panelde sefer sayıları, yön dengesi, ilk/son kalkış saatleri ve akıllı kart verisi (varsa) yer alır. Yön dengesizliklerini tespit etmek için kullanılır."
    ),
    (
        "sefer_kart_grafik.html",
        "Sefer Bazlı Kart",
        "Kalkış saati × kart sayısı",
        "📊",
        "Her sefer için kalkış saatine göre benzersiz akıllı kart basım sayısını bar grafik olarak gösterir. Yolcu yükünün saate göre dağılımını, yoğun sefer saatlerini ve düşük doluluklu seferleri tespit etmek için kullanılır."
    ),
    (
        "gidis_donus_pie_chart.html",
        "Gidiş-Dönüş Oranları",
        "Pasta grafik",
        "🥧",
        "Seçilen hat için gidiş ve dönüş sefer sayılarını pasta grafik olarak gösterir. Yön oranlarındaki dengesizlikleri hızlıca görselleştirmek için kullanılır. Tek yönde sefer olan veya ciddi dengesizlik olan hatlar uyarıyla işaretlenir."
    ),
    (
        "smartcard_match_report.html",
        "SC ↔ GTFS Eşleşme",
        "ID uyumluluk raporu",
        "🔗",
        "Akıllı kart verisindeki stop_id, route_id ve trip_id değerlerini GTFS feed'iyle karşılaştırır. Sadece GTFS'de olan, sadece akıllı kartta olan ve her ikisinde de eşleşen ID'leri üç sütunda listeler. Veri bütünlüğü sorunlarını tespit etmek için kullanılır."
    ),
    (
        "route_analysis.html",
        "Route Analysis",
        "Hat bazlı işlem ve sefer özeti",
        "📋",
        "Her hat için toplam işlem/sefer, benzersiz kart, araç, durak, sefer, peak saat ve en yoğun durak/araç gibi özetleri gösterir. Hat performansını ve akıllı kart kullanım yoğunluğunu hızlı incelemek için kullanılır."
    ),
]

# Akıllı kart anomali rule_id'leri
SMARTCARD_ANOMALY_RULES = {
    "ABNORMAL_DAILY_CARD_TAPS",
    "RAPID_RETAP_SAME_STOP",
    "MIDNIGHT_CARD_ACTIVITY",
    "ABNORMAL_TRIP_CAPACITY",
    "SMARTCARD_CARD_DOUBLE_TAP",
    "SMARTCARD_TRIP_NOT_IN_GTFS",
    "SMARTCARD_ROUTE_NOT_IN_GTFS",
    "SMARTCARD_STOP_NOT_IN_GTFS",
    "SMARTCARD_TRIP_ROUTE_MISMATCH",
}

PREVIEW_COUNT = 5  # her kategoride başlangıçta gösterilecek satır sayısı

# Faz 1 ve faz etiketi olmayan 18 kural (phase1_rules.py'deki tüm P1-* kuralları)
PHASE1_RULES = [
    ("P1-01", "Timestamp yığılması",                         "Yapı / Zaman"),
    ("P1-02", "Tam-satır duplicate boarding",                "Yapı"),
    ("P1-03", "Bbox dışı koordinat",                         "Konum"),
    ("P1-04", "Null island (0,0)",                           "Konum"),
    ("P1-05", "Koord ↔ stop_id mesafe uyumsuzluğu",          "Konum"),
    ("P1-06", "Validatör donmuş GPS",                        "Validatör / GPS"),
    ("P1-07", "Trip'teki tüm basımlar tek duraktan",         "Sefer"),
    ("P1-08", "Trip'te <3 farklı durak (yüksek tap)",        "Sefer"),
    ("P1-09", "Yön alanı eksik / geçersiz",                  "Yön"),
    ("P1-10", "SC yön dengesizliği / tek yön",               "Yön"),
    ("P1-11", "SC trip süresi anomalisi (kısa/uzun)",        "Zaman"),
    ("P1-12", "TripId tekrar kullanımı",                     "Sefer / TripId"),
    ("P1-13", "Trip içi stop_order geri sıçraması",          "Sefer"),
    ("P1-14", "Plaka format ihlali",                         "Araç"),
    ("P1-15", "GTFS shape_id kapsama eksikliği",             "GTFS"),
    ("P1-16", "Kolon domain mismatch",                       "Yapı"),
    ("P1-17", "Random outlier koordinat",                    "Konum"),
    ("P1-18", "isTransfer ↔ önceki basım tutarsızlığı",      "Kart"),
]

# Faz 2 kuralları (phase2_rules.py'deki tüm P2-* kuralları)
PHASE2_RULES = [
    ("P2-01", "Kart imkansız hız (klonlama/zaman hatası)",   "Kart / Hız"),
    ("P2-02", "Plaka imkansız konum değişimi",               "Araç / Hız"),
    ("P2-03", "Araç sefer zinciri kopukluğu / boşluk",       "Sefer Zinciri"),
    ("P2-04", "Planlı kalkıştan sapma (erken/geç/kritik)",   "Zaman / Plan"),
    ("P2-05", "Sahte kısa gidiş seferi (validatör reseti)",  "Sefer"),
    ("P2-06", "Yön etiketi ↔ coğrafi yön uyumsuzluğu",       "Yön"),
    ("P2-07", "Ring / halka hat tespiti",                    "Hat / Şekil"),
    ("P2-08", "Aynı plaka aynı anda iki hatta (overlap)",    "Araç / Plaka"),
    ("P2-09", "Plaka+validatör cihaz değişimi",              "Validatör"),
    ("P2-10", "Yön düzeltmesi yüksek validatör",             "Validatör"),
    ("P2-11", "StopId düzeltmesi yüksek validatör",          "Validatör"),
    ("P2-12", "Araç tipi bazlı kapasite aşımı",              "Doluluk"),
]

# Faz 3 kuralları (phase3_rules.py'deki tüm P3-* kuralları)
PHASE3_RULES = [
    ("P3-01", "Geçiş günü / konfigürasyon kırılması",        "Zaman Serisi"),
    ("P3-02", "İniş zamanı tüm tahminlerde boş",             "Doluluk / İniş"),
    ("P3-03", "Cihaz değişimi sonrası kalite kopması",       "Validatör"),
    ("P3-04", "Aynı plaka dar pencerede iki hatta",          "Araç / Plaka"),
]


class ReportBuilder:
    def __init__(self, report: ValidationReport, reports_dir: str = "reports", metadata: dict | None = None, ctx=None):
        self.r = report
        self.reports_dir = reports_dir
        self.metadata = metadata or {}
        self.ctx = ctx                  # RuleContext — drill-down için ham veri kaynağı
        self._drill_cache: dict[int, dict] = {}   # issue_idx -> {source, rows}

    # ─────────────────────────────────────────────────────────
    # DRILL-DOWN: bir Issue için ilgili ham satırları çöz
    # ─────────────────────────────────────────────────────────
    def _related_rows(self, issue: Issue) -> dict | None:
        """Issue'nin entity_id ve rule_id'sine göre ham veri satırlarını döner."""
        if self.ctx is None:
            return None
        eid = (str(issue.entity_id).strip() if issue.entity_id else "")
        rule = (issue.rule_id or "").upper()
        fname = issue.file or ""

        sc_cols: list[str] = []
        gtfs_files: list[tuple[str, str]] = []

        # ID tipine göre arama kolonlarını belirle
        if "TRIP" in rule:
            sc_cols += ["trip_id", "tripId", "Yolculuk ID", "sefer_id"]
            gtfs_files.append(("trips.txt", "trip_id"))
        if "ROUTE" in rule or "HAT" in rule:
            sc_cols += ["route_id", "routeNo", "hat_id", "Hat"]
            gtfs_files.append(("routes.txt", "route_id"))
        if "STOP" in rule:
            sc_cols += ["stop_id", "Durak ID", "durak_id"]
            gtfs_files.append(("stops.txt", "stop_id"))
        if "PLATE" in rule or "PLAKA" in rule or "VEHICLE" in rule or "ARAC" in rule:
            sc_cols += ["plate", "plaka", "vehicle_plate"]
        if "CARD" in rule or "KART" in rule or "MIFARE" in rule:
            sc_cols += ["card_id", "mifareId", "masked_card_id", "Masked PAN", "kart_id"]
        if "VAL" in rule or "VALIDATOR" in rule:
            sc_cols += ["validatorNo", "validator_id", "validatorId"]
        if "SHAPE" in rule:
            gtfs_files.append(("shapes.txt", "shape_id"))
        if "TRANSFER" in rule or "AKTARMA" in rule:
            sc_cols += ["isTransfer", "transfer_id"]
            gtfs_files.append(("transfers.txt", "from_stop_id"))
        if "AGENCY" in rule:
            gtfs_files.append(("agency.txt", "agency_id"))

        # Fallback — kural adından çıkaramadıysak
        if not sc_cols and not gtfs_files:
            sc_cols = ["trip_id", "route_id", "stop_id", "plate", "card_id"]
            for f, c in [("trips.txt", "trip_id"), ("routes.txt", "route_id"),
                         ("stops.txt", "stop_id")]:
                gtfs_files.append((f, c))

        # Dosya alanındaki dosyayı kesinlikle dahil et
        if fname and fname.endswith(".txt") and fname not in [f for f, _ in gtfs_files]:
            schema_id_col = {
                "trips.txt": "trip_id", "routes.txt": "route_id",
                "stops.txt": "stop_id", "stop_times.txt": "trip_id",
                "calendar.txt": "service_id", "calendar_dates.txt": "service_id",
                "shapes.txt": "shape_id", "agency.txt": "agency_id",
                "transfers.txt": "from_stop_id",
            }.get(fname)
            if schema_id_col:
                gtfs_files.append((fname, schema_id_col))

        groups: list[tuple[str, list[dict]]] = []

        # GTFS dosyalarından
        seen = set()
        for fn, col in gtfs_files:
            if (fn, col) in seen:
                continue
            seen.add((fn, col))
            rows_all = self.ctx.files.get(fn, [])
            if not rows_all:
                continue
            if eid:
                matched = [r for r in rows_all if str(r.get(col, "")).strip() == eid]
            else:
                # entity_id yoksa file alanındaki ilk 30 satır
                matched = rows_all[:30] if fn == fname else []
            if matched:
                groups.append((fn, matched[:50]))

        # Akıllı kart satırları
        if eid and self.ctx.smartcard_rows and sc_cols:
            matched = []
            for r in self.ctx.smartcard_rows:
                for c in sc_cols:
                    val = r.get(c)
                    if val is not None and str(val).strip() == eid:
                        matched.append(r)
                        break
            if matched:
                groups.append(("smartcard", matched[:50]))

        # stop_times.txt için trip_id eşleşmesi (ek bağlam)
        if "TRIP" in rule and eid and "stop_times.txt" not in [g[0] for g in groups]:
            st = [r for r in self.ctx.files.get("stop_times.txt", [])
                  if str(r.get("trip_id", "")).strip() == eid]
            if st:
                groups.append(("stop_times.txt", st[:50]))

        if not groups:
            return None

        return {
            "entity_id": eid,
            "rule_id": issue.rule_id,
            "groups": [
                {"source": g[0], "rows": g[1], "columns": list(g[1][0].keys()) if g[1] else []}
                for g in groups
            ],
        }

    # ── JSON ─────────────────────────────────────────────────

    def save_json(self, path: str = "gtfs_report.json"):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.r.to_dict(), f, ensure_ascii=False, indent=2)
        print(f"JSON raporu: {os.path.abspath(path)}")

    # ── HTML ─────────────────────────────────────────────────

    def save_html(self, path: str = "gtfs_report.html"):
        with open(path, "w", encoding="utf-8") as f:
            f.write(self._build_html())
        print(f"HTML raporu: {os.path.abspath(path)}")

    def _latest_report_file(self, pattern: str) -> str:
        paths = glob.glob(os.path.join(self.reports_dir, pattern))
        return max(paths, key=os.path.getmtime) if paths else ""

    def _annotated_impact_stats(self) -> dict:
        path = self._latest_report_file("smartcard_raw_annotated*.csv")
        if not path:
            return {"available": False}

        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))

        def first_value(row: dict, candidates: list[str]) -> str:
            for col in candidates:
                value = str(row.get(col, "")).strip()
                if value:
                    return value
            return ""

        def entity_stats(candidates: list[str]) -> dict:
            entities: dict[str, dict[str, bool]] = {}
            for row in rows:
                key = first_value(row, candidates)
                if not key:
                    continue
                codes = row.get("validation_codes", "")
                state = entities.setdefault(key, {"error": False, "warning": False})
                state["error"] = state["error"] or "ERROR:" in codes
                state["warning"] = state["warning"] or "WARNING:" in codes
            return {
                "total": len(entities),
                "error": sum(1 for state in entities.values() if state["error"]),
                "warning": sum(1 for state in entities.values() if state["warning"]),
            }

        boarding_total = len(rows)
        metrics = {
            "trips": entity_stats(["trip_id", "Yolculuk ID", "tripId", "sefer_id"]),
            "boardings": {
                "total": boarding_total,
                "error": sum(1 for row in rows if "ERROR:" in row.get("validation_codes", "")),
                "warning": sum(1 for row in rows if "WARNING:" in row.get("validation_codes", "")),
            },
            "vehicles": entity_stats(["vehicle_plate", "plate", "plaka", "Term. Adı", "Terminal"]),
            "cards": entity_stats(["card_id", "masked_card_id", "Masked PAN", "kart_id", "mifareId"]),
        }
        html_path = os.path.splitext(path)[0] + ".html"
        return {
            "available": True,
            "csv_href": f"{self.reports_dir}/{os.path.basename(path)}",
            "html_href": f"{self.reports_dir}/{os.path.basename(html_path)}" if os.path.exists(html_path) else "",
            "metrics": metrics,
        }

    # ─────────────────────────────────────────────────────────
    # Yardımcı: satır oluştur
    # ─────────────────────────────────────────────────────────
    def _issue_row(self, issue: Issue, extra_class: str = "") -> str:
        sev_cls   = issue.severity.lower()
        badge_txt = {"ERROR": "❌ HATA", "WARNING": "⚠️ UYARI", "INFO": "ℹ️ BİLGİ"}.get(issue.severity, "")
        grp_label = GROUP_LABELS.get(issue.group, issue.group.value)
        row_info  = f"satır {issue.row}" if issue.row else "–"
        col_info  = issue.column    or "–"
        eid_info  = issue.entity_id or "–"
        is_anomaly = "sc-anomaly-row" if issue.rule_id in SMARTCARD_ANOMALY_RULES else ""

        # Drill-down butonu — ham veri varsa göster
        drill_btn = "–"
        try:
            issue_idx = id(issue)
        except Exception:
            issue_idx = 0
        if self.ctx is not None:
            related = self._drill_cache.get(issue_idx)
            if related is None:
                related = self._related_rows(issue)
                self._drill_cache[issue_idx] = related
            if related and related.get("groups"):
                total_rows = sum(len(g["rows"]) for g in related["groups"])
                drill_btn = (
                    f'<button class="drill-btn" data-idx="{issue_idx}" '
                    f'title="Ham veride göster ({total_rows} satır)">🔍 Gör</button>'
                )

        return f"""
        <tr class="{sev_cls}-row {is_anomaly} {extra_class}" data-group="{issue.group.value}" data-sev="{issue.severity.lower()}">
            <td><span class="badge {sev_cls}">{badge_txt}</span></td>
            <td><span class="grp-tag">{grp_label}</span></td>
            <td class="mono">{issue.file}</td>
            <td class="mono small">{issue.rule_id}</td>
            <td class="center">{row_info}</td>
            <td class="center">{col_info}</td>
            <td class="center mono small">{eid_info}</td>
            <td class="msg-cell">{issue.message}</td>
            <td class="center drill-cell">{drill_btn}</td>
        </tr>"""

    # ─────────────────────────────────────────────────────────
    # Yardımcı: katlanabilir sorun bölümü
    # ─────────────────────────────────────────────────────────
    def _collapsible_section(self, title: str, issues: list[Issue], sev_key: str, color: str, icon: str) -> str:
        if not issues:
            return ""

        total = len(issues)
        preview = issues[:PREVIEW_COUNT]
        rest    = issues[PREVIEW_COUNT:]
        has_more = len(rest) > 0

        preview_rows = "".join(self._issue_row(i) for i in preview)
        rest_rows    = "".join(self._issue_row(i, "extra-row") for i in rest)

        toggle_btn = ""
        if has_more:
            toggle_btn = f"""
            <tr class="toggle-row" id="toggle-{sev_key}">
                <td colspan="9">
                    <button class="expand-btn" onclick="toggleSection('{sev_key}', {len(rest)}, this)">
                        <span class="expand-arrow">▼</span>
                        <span class="expand-text">{len(rest)} sonuç daha göster</span>
                    </button>
                </td>
            </tr>"""

        return f"""
    <div class="issue-section" id="section-{sev_key}">
        <div class="section-header" style="border-left: 4px solid {color}">
            <span class="section-icon">{icon}</span>
            <span class="section-title">{title}</span>
            <span class="section-badge" style="background:{color}22; color:{color}; border:1px solid {color}44">{total}</span>
        </div>
        <table class="issue-table">
            <thead>
                <tr>
                    <th>Seviye</th><th>Grup</th><th>Dosya</th><th>Kural ID</th>
                    <th>Satır</th><th>Kolon</th><th>Entity ID</th><th>Mesaj</th><th>Ham Veri</th>
                </tr>
            </thead>
            <tbody id="tbody-{sev_key}">
                {preview_rows}
                {rest_rows}
                {toggle_btn}
            </tbody>
        </table>
    </div>"""

    def _group_info_panels(self) -> str:
        """Always-visible explanations for analysis groups that are easy to miss in filters."""
        configs = [
            (
                RuleGroup.VALIDATOR,
                "Araç / Plaka",
                "Araç plakası bazında tekrar okutma, işlem hacmi, hat/sefer yoğunluğu ve sahadan gelen kayıt tutarlılığı kontrolleri.",
                "#f97316",
            ),
            (
                RuleGroup.OCCUPANCY,
                "Doluluk",
                "Trip bazlı max_onboard, ridership, GTFS eşleşmesi ve sentetik/eşleşmeyen sefer oranı kontrolleri.",
                "#22c55e",
            ),
            (
                RuleGroup.ALIGHTING,
                "İniş Tahmini",
                "alighting_predictions.csv içindeki iniş durağı, iniş zamanı, tahmin kaynağı ve GTFS durak uyumu kontrolleri.",
                "#79c0ff",
            ),
        ]

        cards = []
        by_group = self.r.by_group()
        for group, title, desc, color in configs:
            items = by_group.get(group, [])
            if not items:
                continue

            sev_counts = Counter(i.severity for i in items)
            rule_counts = Counter(i.rule_id for i in items)
            top_rules = "".join(
                f"<span class='info-pill'>{html.escape(rule)} <b>{count}</b></span>"
                for rule, count in rule_counts.most_common(6)
            )
            sample_rows = "".join(
                f"""
                <li>
                    <span class="mini-sev {i.severity.lower()}">{html.escape(i.severity)}</span>
                    <span class="mono">{html.escape(i.rule_id)}</span>
                    {f'<span class="mini-entity">{html.escape(str(i.entity_id))}</span>' if i.entity_id else ''}
                    <div>{html.escape(i.message)}</div>
                </li>"""
                for i in items[:8]
            )

            cards.append(
                f"""
                <article class="analysis-card" style="border-left-color:{color}">
                    <div class="analysis-head">
                        <div>
                            <h3>{GROUP_ICONS[group]} {title}</h3>
                            <p>{desc}</p>
                        </div>
                        <button class="jump-btn" onclick="filterGroup('{group.value}', document.querySelector('[data-group=&quot;{group.value}&quot;]')); document.getElementById('section-errors').scrollIntoView({{behavior:'smooth',block:'start'}});">
                            Tabloda göster
                        </button>
                    </div>
                    <div class="analysis-metrics">
                        <div><span>Toplam</span><b>{len(items)}</b></div>
                        <div><span>Hata</span><b class="err">{sev_counts.get('ERROR', 0)}</b></div>
                        <div><span>Uyarı</span><b class="warn">{sev_counts.get('WARNING', 0)}</b></div>
                        <div><span>Bilgi</span><b class="info">{sev_counts.get('INFO', 0)}</b></div>
                    </div>
                    <div class="info-pill-row">{top_rules}</div>
                    <ul class="analysis-list">{sample_rows}</ul>
                </article>"""
            )

        if not cards:
            return ""
        return f"""
        <h2>Analiz Bilgi Kutuları</h2>
        <div class="analysis-grid">
            {''.join(cards)}
        </div>"""

    # ─────────────────────────────────────────────────────────
    # Yardımcı: harita kartı (iframe gömülü)
    # ─────────────────────────────────────────────────────────
    def _map_card(self, fname: str, title: str, short_desc: str, icon: str, long_desc: str, idx: int) -> str:
        fpath  = os.path.join(self.reports_dir, fname)
        exists = os.path.exists(fpath)

        if not exists:
            return f"""
        <div class="map-card disabled">
            <div class="map-card-header">
                <span class="map-icon-lg">{icon}</span>
                <div class="map-card-meta">
                    <div class="map-card-title muted">{title}</div>
                    <div class="map-card-desc">{short_desc}</div>
                </div>
                <span class="map-status-badge unavailable">Mevcut Değil</span>
            </div>
            <div class="map-unavailable-body">
                <p>Bu harita için gerekli veriler feed'de bulunamadı.</p>
            </div>
        </div>"""

        card_id = f"map-card-{idx}"
        iframe_id = f"iframe-{idx}"

        return f"""
        <div class="map-card available" id="{card_id}">
            <div class="map-card-header" onclick="toggleMapCard('{card_id}', '{iframe_id}', this)">
                <span class="map-icon-lg">{icon}</span>
                <div class="map-card-meta">
                    <div class="map-card-title">{title}</div>
                    <div class="map-card-desc">{short_desc}</div>
                </div>
                <div class="map-header-right">
                    <a href="{self.reports_dir}/{fname}" target="_blank" class="map-ext-link"
                       onclick="event.stopPropagation()" title="Yeni sekmede aç">↗</a>
                    <span class="map-toggle-arrow open">▼</span>
                </div>
            </div>
            <div class="map-info-box" id="info-{idx}">
                <div class="map-info-icon">ℹ</div>
                <div class="map-info-text">{long_desc}</div>
                <button class="map-info-close" onclick="document.getElementById('info-{idx}').style.display='none'">✕</button>
            </div>
            <div class="map-body" id="map-body-{card_id}">
                <iframe
                    id="{iframe_id}"
                    src="{self.reports_dir}/{fname}"
                    data-src="{self.reports_dir}/{fname}"
                    class="map-iframe"
                    loading="lazy"
                    frameborder="0">
                </iframe>
            </div>
        </div>"""

    # ─────────────────────────────────────────────────────────
    # Ana HTML oluşturucu
    # ─────────────────────────────────────────────────────────
    def _build_html(self) -> str:
        r = self.r

        # Sorunları türe göre ayır
        errors   = [i for i in r.issues if i.severity == "ERROR"]
        warnings = [i for i in r.issues if i.severity == "WARNING"]
        infos    = [i for i in r.issues if i.severity == "INFO"]

        sc_anomaly_count  = sum(1 for i in r.issues if i.group == RuleGroup.SMARTCARD and i.rule_id in SMARTCARD_ANOMALY_RULES)
        sc_mismatch_count = sum(1 for i in r.issues if i.group == RuleGroup.SMARTCARD and "NOT_IN_GTFS" in i.rule_id)

        # ── Özet kartlar ──────────────────────────────────────────
        impact = self._annotated_impact_stats()
        annotated_href = impact.get("html_href") or impact.get("csv_href", "")

        def pct(part: int, total: int) -> str:
            return f"{(part / total * 100):.1f}%" if total else "0.0%"

        def raw_data_href(severity: str = "", query: str = "") -> str:
            if not annotated_href:
                return ""
            params = []
            if severity:
                params.append(f"sev={quote(severity)}")
            if query:
                params.append(f"q={quote(query)}")
            return annotated_href + (("?" + "&".join(params)) if params else "")

        def stat_card(label, value, cls="", href=""):
            link_open  = f'<a href="{href}" style="text-decoration:none;color:inherit">' if href else ""
            link_close = "</a>" if href else ""
            return f"""{link_open}<div class="card">
                <div class="label">{label}</div>
                <div class="value {cls}">{value}</div>
            </div>{link_close}"""

        def impact_card(label: str, data: dict) -> str:
            total = data.get("total", 0)
            err = data.get("error", 0)
            warn = data.get("warning", 0)
            return f"""<div class="card impact-card">
                <div class="label">{label}</div>
                <div class="impact-total">Toplam: {total:,}</div>
                <div class="impact-line"><span class="impact-name err">ERROR</span><span>{err:,} ({pct(err, total)})</span></div>
                <div class="impact-line"><span class="impact-name warn">WARNING</span><span>{warn:,} ({pct(warn, total)})</span></div>
            </div>"""

        impact_cards = ""
        if impact.get("available"):
            metrics = impact["metrics"]
            impact_cards = "".join([
                impact_card("Trip Etkisi", metrics["trips"]),
                impact_card("Basım Etkisi", metrics["boardings"]),
                impact_card("Araç Etkisi", metrics["vehicles"]),
                impact_card("Kart Etkisi", metrics["cards"]),
            ])

        cards = impact_cards + "".join([
            stat_card("Toplam Sorun",   len(r.issues)),
            stat_card("❌ Hata",        len(errors),         "err",  "#section-errors"),
            stat_card("⚠️ Uyarı",       len(warnings),       "warn", "#section-warnings"),
            stat_card("ℹ️ Bilgi",        len(infos),          "info", "#section-infos"),
            stat_card("💳 SC Anomali",  sc_anomaly_count,    "sc-anomaly")  if sc_anomaly_count  else "",
            stat_card("🔗 SC Uyuşmaz", sc_mismatch_count,   "sc-mismatch") if sc_mismatch_count else "",
        ])

        issue_total = len(r.issues)
        non_info_total = len(errors) + len(warnings)
        error_pct = pct(len(errors), issue_total)
        warning_pct = pct(len(warnings), issue_total)
        info_pct = pct(len(infos), issue_total)
        important_pct = pct(len(errors), non_info_total)
        status_label = "Kritik hata var" if errors else "Kritik hata yok"
        status_cls = "bad" if errors else "good"
        status_text = (
            "Rapor üretildi; önce kırmızı HATA kayıtları incelenmeli. Bu kayıtlar veri kullanımı veya eşleşme sonuçlarını doğrudan etkileyebilir."
            if errors else
            "Rapor üretildi; kritik hata bulunmadı. Uyarılar yine de veri kalitesi açısından gözden geçirilmeli."
        )
        data_items = [
            ("GTFS verisi", self.metadata.get("gtfs_path", "Belirtilmedi")),
            ("Smartcard verisi", self.metadata.get("smartcard_data", "Yok")),
            ("Doluluk verisi", self.metadata.get("trip_occupancy", "Yok")),
            ("Tarih", self.metadata.get("service_date") or self.metadata.get("report_date") or "Tüm veri"),
        ]
        data_source_cards = "".join(
            f"""<div class="source-item">
                <span>{html.escape(label)}</span>
                <b>{html.escape(str(value))}</b>
            </div>"""
            for label, value in data_items
        )

        def executive_metric(label: str, value: str, detail: str, cls: str = "", href: str = "") -> str:
            link_open = f'<a class="exec-metric-link" href="{href}" target="_blank">' if href else ""
            link_close = "</a>" if href else ""
            return f"""{link_open}<div class="exec-metric {cls}">
                <div class="exec-metric-label">{label}</div>
                <div class="exec-metric-value">{value}</div>
                <div class="exec-metric-detail">{detail}</div>
            </div>{link_close}"""

        executive_metrics = "".join([
            executive_metric("Önemli hata oranı", important_pct, f"{len(errors):,} hata / {non_info_total:,} hata+uyarı", "danger" if errors else "ok", raw_data_href("error")),
            executive_metric("Tüm sorunlarda hata", error_pct, f"Toplam {issue_total:,} kaydın {len(errors):,} tanesi", "danger" if errors else "ok", raw_data_href("error")),
            executive_metric("Uyarı oranı", warning_pct, f"{len(warnings):,} uyarı kaydı", "warn" if warnings else "", raw_data_href("warning")),
            executive_metric("Bilgi oranı", info_pct, f"{len(infos):,} bilgilendirme kaydı", "info"),
            executive_metric("SC anomali", f"{sc_anomaly_count:,}", "Akıllı kart anomali kuralı", "purple" if sc_anomaly_count else ""),
            executive_metric("SC uyuşmazlık", f"{sc_mismatch_count:,}", "GTFS ile eşleşmeyen kayıt", "orange" if sc_mismatch_count else ""),
        ])

        impact_summary_cards = ""
        if impact.get("available"):
            m = impact["metrics"]
            impact_summary_cards = "".join([
                executive_metric("Etkilenen basım", pct(m["boardings"]["error"], m["boardings"]["total"]), f'{m["boardings"]["error"]:,} / {m["boardings"]["total"]:,} ERROR', "danger" if m["boardings"]["error"] else "ok"),
                executive_metric("Etkilenen trip", pct(m["trips"]["error"], m["trips"]["total"]), f'{m["trips"]["error"]:,} / {m["trips"]["total"]:,} ERROR', "danger" if m["trips"]["error"] else "ok"),
                executive_metric("Etkilenen araç", pct(m["vehicles"]["error"], m["vehicles"]["total"]), f'{m["vehicles"]["error"]:,} / {m["vehicles"]["total"]:,} ERROR', "danger" if m["vehicles"]["error"] else "ok"),
                executive_metric("Etkilenen kart", pct(m["cards"]["error"], m["cards"]["total"]), f'{m["cards"]["error"]:,} / {m["cards"]["total"]:,} ERROR', "danger" if m["cards"]["error"] else "ok"),
            ])

        group_summary_rows = ""
        for grp, items in sorted(r.by_group().items(), key=lambda kv: sum(1 for i in kv[1] if i.severity == "ERROR"), reverse=True)[:6]:
            e = sum(1 for i in items if i.severity == "ERROR")
            w = sum(1 for i in items if i.severity == "WARNING")
            inf = sum(1 for i in items if i.severity == "INFO")
            group_summary_rows += f"""
            <tr>
                <td>{GROUP_ICONS.get(grp, '')} {GROUP_LABELS.get(grp, grp.value)}</td>
                <td class="num"><span class="badge err">{e}</span></td>
                <td class="num"><span class="badge warn">{w}</span></td>
                <td class="num"><span class="badge info">{inf}</span></td>
            </tr>"""

        important_rule_rows = ""
        for rule_id, count in Counter(i.rule_id for i in errors).most_common(5):
            sample = next((i for i in errors if i.rule_id == rule_id), None)
            rule_link = raw_data_href("error", rule_id)
            rule_cell = (
                f'<a class="raw-link mono" href="{rule_link}" target="_blank">{html.escape(rule_id)}</a>'
                if rule_link else html.escape(rule_id)
            )
            important_rule_rows += f"""
            <tr>
                <td>{rule_cell}</td>
                <td class="num"><span class="badge err">{count}</span></td>
                <td>{html.escape(sample.message if sample else '')}</td>
            </tr>"""
        if not important_rule_rows:
            important_rule_rows = """<tr><td colspan="3" class="empty-cell">Kritik hata bulunmadı.</td></tr>"""

        executive_impact_block = (
            f"""<h2>Etkilenen veri yüzdeleri</h2>
            <div class="exec-grid impact-exec-grid">{impact_summary_cards}</div>"""
            if impact_summary_cards else
            """<div class="exec-note">Etkilenen basım/trip/araç/kart yüzdeleri için etiketli smartcard ham veri çıktısı bulunamadı.</div>"""
        )

        phase1_issues: list[Issue] = []
        phase2_issues: list[Issue] = []
        phase3_issues: list[Issue] = []
        phase_rule_severity: dict[str, Counter] = {
            prefix: Counter()
            for prefix, _title, _category in (PHASE1_RULES + PHASE2_RULES + PHASE3_RULES)
        }
        for issue in r.issues:
            rid = issue.rule_id or ""
            if rid.startswith("P1-"):
                phase1_issues.append(issue)
            elif rid.startswith("P2-"):
                phase2_issues.append(issue)
            elif rid.startswith("P3-"):
                phase3_issues.append(issue)

            prefix = rid[:5]
            if prefix in phase_rule_severity:
                phase_rule_severity[prefix][issue.severity] += 1

        def phase_card(title: str, desc: str, items: list[Issue], accent: str) -> str:
            sev_counts = Counter(i.severity for i in items)
            rule_counts = Counter(i.rule_id for i in items)
            top_rules = "".join(
                f"""<a class="phase-rule-pill" href="{raw_data_href('', rule_id)}" target="_blank">
                    <span>{html.escape(rule_id)}</span><b>{count}</b>
                </a>"""
                if raw_data_href('', rule_id) else
                f"""<span class="phase-rule-pill"><span>{html.escape(rule_id)}</span><b>{count}</b></span>"""
                for rule_id, count in rule_counts.most_common(8)
            )
            if not top_rules:
                top_rules = "<span class='phase-empty'>Bu fazdan bulgu üretilmedi.</span>"
            return f"""
            <article class="phase-card" style="border-left-color:{accent}">
                <div class="phase-card-head">
                    <div>
                        <h3>{title}</h3>
                        <p>{desc}</p>
                    </div>
                    <strong>{len(items):,}</strong>
                </div>
                <div class="phase-metrics">
                    <span><b class="err">{sev_counts.get("ERROR", 0):,}</b> Hata</span>
                    <span><b class="warn">{sev_counts.get("WARNING", 0):,}</b> Uyarı</span>
                    <span><b class="info">{sev_counts.get("INFO", 0):,}</b> Bilgi</span>
                </div>
                <div class="phase-rule-row">{top_rules}</div>
            </article>"""

        phase_summary_block = f"""
        <h2>Faz Kuralları</h2>
        <div class="phase-grid">
            {phase_card("Faz 1 Kuralları", "Temel akıllı kart, validatör, koordinat, trip ve kolon tutarlılığı kontrolleri.", phase1_issues, "#79c0ff")}
            {phase_card("Faz 2 Kuralları", "İleri seviye hız, sefer zinciri, plan sapması, ring/overlap ve validatör düzeltme kontrolleri.", phase2_issues, "#a855f7")}
            {phase_card("Faz 3 Kuralları", "Gün bazlı konfigürasyon kırılması, doluluk pipeline tamlığı ve cihaz/plaka değişimi sonrası kopma örüntüleri.", phase3_issues, "#10b981")}
        </div>"""

        # ── Grup nav ──────────────────────────────────────────────
        group_nav = ""
        for grp in RuleGroup:
            items = r.by_group().get(grp, [])
            if not items: continue
            e = sum(1 for i in items if i.severity == "ERROR")
            w = sum(1 for i in items if i.severity == "WARNING")
            badge = (f'<span class="badge err">{e}</span>' if e else
                     f'<span class="badge warn">{w}</span>' if w else
                     f'<span class="badge info">{len(items)}</span>')
            group_nav += f"""
            <button class="grp-btn" data-group="{grp.value}" onclick="filterGroup('{grp.value}',this)">
                {GROUP_ICONS[grp]} {GROUP_LABELS[grp]} {badge}
            </button>"""

        # ── Dosya özeti tablosu ───────────────────────────────────
        file_rows = ""
        for fname in sorted(r.by_file()):
            items = r.by_file()[fname]
            e   = sum(1 for x in items if x.severity == "ERROR")
            w   = sum(1 for x in items if x.severity == "WARNING")
            inf = sum(1 for x in items if x.severity == "INFO")
            file_rows += f"""
            <tr>
                <td class="mono">{fname}</td>
                <td class="num">{f'<span class="badge err">{e}</span>'    if e   else '–'}</td>
                <td class="num">{f'<span class="badge warn">{w}</span>'   if w   else '–'}</td>
                <td class="num">{f'<span class="badge info">{inf}</span>' if inf else '–'}</td>
            </tr>"""

        # ── Bar chart ─────────────────────────────────────────────
        rc: Counter = Counter(i.rule_id for i in r.issues)
        max_c = rc.most_common(1)[0][1] if rc else 1
        bar_rows = ""
        for rule_id, count in rc.most_common(15):
            pct     = round(count / max_c * 100)
            sev     = next((x.severity for x in r.issues if x.rule_id == rule_id), "INFO")
            bar_cls = sev.lower()
            extra   = "background:#a855f7" if rule_id in SMARTCARD_ANOMALY_RULES else ""
            bar_rows += f"""
            <div class="bar-row">
                <span class="bar-label">{rule_id}</span>
                <div class="bar-track">
                    <div class="bar-fill {bar_cls}" style="width:{pct}%;{extra}"></div>
                </div>
                <span class="bar-count">{count}</span>
            </div>"""

        def phase_table_rows(rules: list[tuple[str, str, str]], css_prefix: str) -> tuple[str, int, int]:
            rows_html = ""
            total_issues = 0
            active_count = 0
            for prefix, title, kategori in rules:
                sev_counts = phase_rule_severity[prefix]
                count = sum(sev_counts.values())
                total_issues += count
                if count > 0:
                    active_count += 1
                    badges = []
                    err_n = sev_counts.get("ERROR", 0)
                    warn_n = sev_counts.get("WARNING", 0)
                    info_n = sev_counts.get("INFO", 0)
                    if err_n:  badges.append(f'<span class="badge err">{err_n} hata</span>')
                    if warn_n: badges.append(f'<span class="badge warn">{warn_n} uyarı</span>')
                    if info_n: badges.append(f'<span class="badge info">{info_n} bilgi</span>')
                    badge_str = " ".join(badges)
                    status_icon = "✅"
                    row_class = f"{css_prefix}-active"
                else:
                    badge_str = '<span class="badge" style="background:#30363d;color:#8b949e">0 bulgu</span>'
                    status_icon = "⚪"
                    row_class = f"{css_prefix}-silent"

                rows_html += f"""
                <tr class="{row_class}">
                    <td class="mono small">{status_icon} {prefix}</td>
                    <td>{html.escape(title)}</td>
                    <td><span class="badge" style="background:#21262d;color:#8b949e">{kategori}</span></td>
                    <td class="num">{count}</td>
                    <td>{badge_str}</td>
                </tr>"""
            return rows_html, total_issues, active_count

        # ── Faz özet tabloları — bulgu üretmeyen kurallar 0 ile gösterilir ─────
        phase1_rows, phase1_total_issues, phase1_active_count = phase_table_rows(PHASE1_RULES, "phase1")
        phase2_rows, phase2_total_issues, phase2_active_count = phase_table_rows(PHASE2_RULES, "phase2")
        phase3_rows, phase3_total_issues, phase3_active_count = phase_table_rows(PHASE3_RULES, "phase3")

        # ── İstatistik kutuları ───────────────────────────────────
        stat_boxes = ""
        for issue in r.filter(severity="INFO", group=RuleGroup.STATS):
            stat_boxes += f"""<div class="stat-box">
                <span class="stat-rule">{issue.rule_id}</span>
                <span class="stat-msg">{issue.message}</span>
            </div>"""

        analysis_info_boxes = self._group_info_panels()
        trip_summary = next((i for i in r.issues if i.rule_id == "SMARTCARD_TRIP_TIME_MATCH_SUMMARY"), None)
        trip_time_box = ""
        if trip_summary:
            msg = trip_summary.message
            if ": " in msg:
                msg = msg.split(": ", 1)[1]
            lines = []
            for part in msg.split(";")[:3]:
                line = part.strip()
                if ". " in line:
                    line = line.split(". ", 1)[0]
                lines.append(line.rstrip("."))
            trip_rows = "".join(f"<li>{html.escape(line)}</li>" for line in lines if line)
            trip_time_box = f"""
            <h2>Trip Zaman Eşleşmesi</h2>
            <div class="trip-match-box">
                <div class="trip-match-title">Kart trip ↔ GTFS başlangıç saati</div>
                <ul>{trip_rows}</ul>
            </div>"""

        # ── 3 katlanabilir sorun bölümü ───────────────────────────
        errors_section   = self._collapsible_section("Hatalar",  errors,   "errors",   "#ff7b72", "❌")
        warnings_section = self._collapsible_section("Uyarılar", warnings, "warnings", "#e3b341", "⚠️")
        infos_section    = self._collapsible_section("Bilgiler", infos,    "infos",    "#79c0ff", "ℹ️")

        pure_gtfs_issues = [
            i for i in r.issues
            if i.group in {RuleGroup.STRUCTURE, RuleGroup.RELATIONS, RuleGroup.QUALITY}
        ]
        smartcard_issues = [
            i for i in r.issues
            if i.group in {RuleGroup.SMARTCARD, RuleGroup.VALIDATOR}
        ]
        occupancy_output_issues = [
            i for i in r.issues
            if i.group in {RuleGroup.OCCUPANCY, RuleGroup.ALIGHTING}
        ]
        category_sections = "".join([
            self._collapsible_section("GTFS Hataları / Pure GTFS Tutarsızlıkları", pure_gtfs_issues, "cat-gtfs", "#79c0ff", "GTFS"),
            self._collapsible_section("Smartcard Hataları", smartcard_issues, "cat-smartcard", "#f97316", "SC"),
            self._collapsible_section("Doluluk Çıktı Hataları", occupancy_output_issues, "cat-occupancy", "#22c55e", "OCC"),
        ])

        # ── Harita kartları ───────────────────────────────────────
        available_count = 0
        map_cards_html  = ""
        for idx, (fname, title, short_desc, icon, long_desc) in enumerate(MAP_DEFINITIONS):
            fpath = os.path.join(self.reports_dir, fname)
            if os.path.exists(fpath):
                available_count += 1
            map_cards_html += self._map_card(fname, title, short_desc, icon, long_desc, idx)
        maps_open_note = "<p class='muted-note'>Harita kartları açık gelir; kart içeriği görünmezse başlıktaki ↗ bağlantısıyla çıktıyı yeni sekmede açın.</p>"
        trip_match_header_link = (
            f'<a class="header-btn" href="{self.reports_dir}/trip_start_time_match.html" target="_blank">Trip Saat Eşleşmesi</a>'
            if os.path.exists(os.path.join(self.reports_dir, "trip_start_time_match.html")) else ""
        )
        annotated_header_link = (
            f'<a class="header-btn" href="{annotated_href}" target="_blank">Etiketli Ham Veri</a>'
            if annotated_href else ""
        )
        raw_error_button = (
            f'<a class="secondary-action" href="{raw_data_href("error")}" target="_blank">Ham Veride Hataları Aç</a>'
            if annotated_href else ""
        )

        # Drill-down JSON payload — _issue_row aramaları sırasında dolan cache'i JSON'a dönüştür
        drill_payload = {
            str(k): v for k, v in self._drill_cache.items() if v
        }
        drill_json = json.dumps(drill_payload, ensure_ascii=False, default=str)

        # ──────────────────────────────────────────────────────────
        # HTML
        # ──────────────────────────────────────────────────────────
        return f"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>GTFS Doğrulama Raporu</title>
<style>
:root{{
  --bg:#0d1117;--surface:#161b22;--surface2:#21262d;--border:#30363d;
  --text:#e6edf3;--muted:#8b949e;
  --err:#ff7b72;--warn:#e3b341;--info:#79c0ff;--green:#56d364;
  --purple:#a855f7;--orange:#f97316;
  --err-bg:rgba(255,123,114,.12);--warn-bg:rgba(227,179,65,.1);
  --info-bg:rgba(121,192,255,.1);--green-bg:rgba(86,211,100,.1);
  --font:'Segoe UI',system-ui,sans-serif;
  --mono:'Cascadia Code','Fira Code',monospace;
}}
*{{box-sizing:border-box;margin:0;padding:0}}
body{{background:var(--bg);color:var(--text);font-family:var(--font);font-size:14px;line-height:1.6}}
a{{color:var(--info);text-decoration:none}}

/* ── Header ── */
header{{background:var(--surface);border-bottom:1px solid var(--border);padding:18px 32px;
        display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap}}
header h1{{font-size:20px;font-weight:700}}
.header-btn{{background:var(--surface2);border:1px solid var(--border);color:var(--info);
              border-radius:7px;padding:7px 14px;font-size:12px;cursor:pointer;
              text-decoration:none;transition:background .15s;white-space:nowrap}}
.header-btn:hover{{background:var(--border)}}

.container{{max-width:1320px;margin:0 auto;padding:24px 32px}}
.page.hidden-page{{display:none}}

/* ── Yönetici özeti ── */
.executive-page{{min-height:calc(100vh - 78px);display:flex;flex-direction:column;gap:22px}}
.executive-hero{{
    background:var(--surface);
    border:1px solid var(--border);
    border-radius:10px;
    padding:26px;
    display:grid;
    grid-template-columns:minmax(0,1fr) auto;
    gap:24px;
    align-items:center;
}}
.executive-kicker{{font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:1px;margin-bottom:8px}}
.executive-hero h2{{font-size:28px;line-height:1.2;color:var(--text);text-transform:none;letter-spacing:0;margin:0 0 10px;display:block}}
.executive-hero p{{color:var(--muted);font-size:14px;max-width:760px}}
.status-pill{{display:inline-flex;align-items:center;justify-content:center;border-radius:999px;padding:8px 14px;font-weight:700;font-size:13px;white-space:nowrap}}
.status-pill.good{{background:var(--green-bg);color:var(--green);border:1px solid rgba(86,211,100,.3)}}
.status-pill.bad{{background:var(--err-bg);color:var(--err);border:1px solid rgba(255,123,114,.3)}}
.exec-actions{{display:flex;gap:10px;flex-wrap:wrap;margin-top:18px}}
.primary-action,.secondary-action{{border-radius:7px;padding:10px 16px;font-size:13px;font-weight:700;cursor:pointer;text-decoration:none;border:1px solid var(--border)}}
.primary-action{{background:var(--info);color:#0d1117;border-color:var(--info)}}
.primary-action:hover{{filter:brightness(1.08)}}
.secondary-action{{background:var(--surface2);color:var(--info)}}
.secondary-action:hover{{background:var(--border)}}
.exec-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px}}
.exec-metric{{background:var(--surface);border:1px solid var(--border);border-radius:8px;padding:16px;border-left:4px solid var(--border)}}
.exec-metric-link{{display:block;color:inherit;text-decoration:none}}
.exec-metric-link .exec-metric{{cursor:pointer;transition:background .15s,border-color .15s}}
.exec-metric-link:hover .exec-metric{{background:var(--surface2);border-color:#4a5568}}
.exec-metric.danger{{border-left-color:var(--err)}} .exec-metric.warn{{border-left-color:var(--warn)}}
.exec-metric.info{{border-left-color:var(--info)}} .exec-metric.ok{{border-left-color:var(--green)}}
.exec-metric.purple{{border-left-color:var(--purple)}} .exec-metric.orange{{border-left-color:var(--orange)}}
.exec-metric-label{{font-size:10px;color:var(--muted);text-transform:uppercase;letter-spacing:.8px}}
.exec-metric-value{{font-size:28px;font-weight:800;margin-top:4px}}
.exec-metric-detail{{font-size:12px;color:var(--muted);margin-top:4px}}
.exec-two-col{{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.2fr);gap:16px}}
.exec-panel{{background:var(--surface);border:1px solid var(--border);border-radius:8px;padding:16px;min-width:0}}
.exec-panel h2{{margin-top:0}}
.exec-table{{border:1px solid var(--border);border-radius:8px;overflow:hidden}}
.exec-table td:last-child{{font-size:12px;color:var(--muted)}}
.empty-cell{{text-align:center;color:var(--muted);padding:18px!important}}
.exec-note{{background:var(--surface);border:1px dashed var(--border);border-radius:8px;padding:14px;color:var(--muted);font-size:13px}}
.source-strip{{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px}}
.source-item{{background:var(--surface);border:1px solid var(--border);border-radius:8px;padding:12px 14px;min-width:0}}
.source-item span{{display:block;font-size:10px;color:var(--muted);text-transform:uppercase;letter-spacing:.8px;margin-bottom:4px}}
.source-item b{{display:block;font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.label-info-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px}}
.label-info{{background:var(--surface);border:1px solid var(--border);border-radius:8px;padding:14px;border-left:4px solid var(--border)}}
.label-info.error{{border-left-color:var(--err)}} .label-info.warning{{border-left-color:var(--warn)}} .label-info.info{{border-left-color:var(--info)}}
.label-info h3{{font-size:14px;margin-bottom:6px}}
.label-info p{{font-size:12px;color:var(--muted);line-height:1.55}}
.raw-link{{color:var(--info);text-decoration:none;font-weight:700}}
.raw-link:hover{{text-decoration:underline}}

/* ── Özet kartlar ── */
.cards{{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:28px}}
.card{{background:var(--surface);border:1px solid var(--border);border-radius:10px;
       padding:14px 20px;flex:1;min-width:120px;cursor:default}}
.card:hover{{background:var(--surface2)}}
.card .label{{font-size:10px;color:var(--muted);text-transform:uppercase;letter-spacing:.7px}}
.card .value{{font-size:26px;font-weight:700;margin-top:3px}}
.card .value.valid{{color:var(--green)}} .card .value.invalid{{color:var(--err)}}
.card .value.err{{color:var(--err)}}     .card .value.warn{{color:var(--warn)}}
.card .value.info{{color:var(--info)}}   .card .value.sc-anomaly{{color:var(--purple)}}
.card .value.sc-mismatch{{color:var(--orange)}}
.impact-card{{min-width:230px}}
.impact-total{{font-size:12px;color:var(--muted);margin:4px 0 8px}}
.impact-line{{display:flex;justify-content:space-between;gap:10px;font-size:13px;margin:4px 0}}
.impact-name{{font-weight:700;font-family:var(--mono);font-size:11px}}
.impact-name.err{{color:var(--err)}} .impact-name.warn{{color:var(--warn)}}
.trip-match-box{{background:var(--surface);border:1px solid var(--border);border-left:4px solid var(--info);
       border-radius:8px;padding:16px 18px;margin-bottom:24px}}
.trip-match-title{{font-size:13px;font-weight:700;color:var(--info);margin-bottom:8px}}
.trip-match-box ul{{margin:0;padding-left:18px}}
.trip-match-box li{{margin:4px 0;color:var(--text)}}

/* ── Bölüm başlıkları ── */
h2{{font-size:12px;font-weight:600;color:var(--muted);text-transform:uppercase;
    letter-spacing:1px;margin:28px 0 12px;display:flex;align-items:center;gap:10px}}

/* ── Grup nav ── */
.group-nav{{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:20px}}
.grp-btn{{background:var(--surface2);border:1px solid var(--border);color:var(--text);
           border-radius:6px;padding:6px 12px;cursor:pointer;font-size:13px;
           display:flex;align-items:center;gap:6px;transition:all .15s}}
.grp-btn:hover,.grp-btn.active{{background:var(--border)}}

/* ── Tablo ── */
table{{width:100%;border-collapse:collapse}}
thead tr{{background:var(--surface2)}}
th{{text-align:left;padding:8px 12px;font-size:11px;font-weight:600;color:var(--muted);
    text-transform:uppercase;letter-spacing:.6px;border-bottom:1px solid var(--border)}}
td{{padding:7px 12px;border-bottom:1px solid var(--border);vertical-align:top;font-size:13px}}
tbody tr:hover{{background:var(--surface2)}}
.mono{{font-family:var(--mono);font-size:12px}}
.small{{font-size:11px}} .center{{text-align:center}} .num{{text-align:center}}
.msg-cell{{max-width:320px;word-break:break-word;font-size:12px}}

.error-row{{border-left:3px solid var(--err)}}
.warning-row{{border-left:3px solid var(--warn)}}
.info-row{{border-left:3px solid var(--info)}}
.sc-anomaly-row{{border-left:3px solid var(--purple)!important;background:rgba(168,85,247,.08)!important}}

.badge{{display:inline-block;padding:2px 7px;border-radius:4px;font-size:11px;font-weight:700;white-space:nowrap}}
.badge.err{{background:var(--err-bg);color:var(--err)}}
.badge.warn{{background:var(--warn-bg);color:var(--warn)}}
.badge.info{{background:var(--info-bg);color:var(--info)}}
.badge.valid{{background:var(--green-bg);color:var(--green)}}
.badge.invalid{{background:var(--err-bg);color:var(--err)}}
.grp-tag{{display:inline-block;background:var(--surface2);border:1px solid var(--border);
          border-radius:4px;padding:1px 6px;font-size:10px;color:var(--muted);white-space:nowrap}}

/* ── Arama ── */
.toolbar{{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px;align-items:center}}
.filter-btn{{background:var(--surface2);border:1px solid var(--border);color:var(--text);
             border-radius:6px;padding:5px 12px;cursor:pointer;font-size:12px;transition:all .15s}}
.filter-btn:hover,.filter-btn.active{{background:var(--border)}}
.search-box{{flex:1;min-width:180px;background:var(--surface2);border:1px solid var(--border);
             color:var(--text);border-radius:6px;padding:5px 10px;font-size:12px;font-family:var(--mono)}}
.search-box:focus{{outline:none;border-color:#4a5568}}

/* ── Katlanabilir sorun bölümleri ── */
.issue-section{{margin-bottom:24px}}

.section-header{{
    display:flex;align-items:center;gap:10px;
    padding:12px 16px;
    background:var(--surface);
    border:1px solid var(--border);
    border-radius:8px;
    margin-bottom:8px;
}}
.section-icon{{font-size:16px}}
.section-title{{font-size:14px;font-weight:600;flex:1}}
.section-badge{{
    padding:3px 10px;border-radius:20px;
    font-size:12px;font-weight:700;
}}

.issue-table{{border-radius:8px;overflow:hidden;border:1px solid var(--border)}}
.issue-table thead tr{{background:var(--surface2)}}

/* Gizli satırlar */
.extra-row{{display:none}}
.extra-row.visible{{display:table-row}}

/* Toggle butonu */
.toggle-row td{{padding:0!important;border:none!important}}
.expand-btn{{
    width:100%;padding:10px 16px;
    background:var(--surface);
    border:none;border-top:1px solid var(--border);
    color:var(--info);cursor:pointer;
    font-size:13px;font-family:var(--font);
    display:flex;align-items:center;justify-content:center;gap:8px;
    transition:background .15s;
}}
.expand-btn:hover{{background:var(--surface2)}}
.expand-arrow{{
    display:inline-block;transition:transform .25s;
    font-size:11px;
}}
.expand-btn.open .expand-arrow{{transform:rotate(180deg)}}

/* ── Bar chart ── */
.bar-row{{display:flex;align-items:center;gap:10px;margin-bottom:7px}}
.bar-label{{width:280px;font-family:var(--mono);font-size:11px;color:var(--muted);flex-shrink:0;
            overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.bar-track{{flex:1;height:9px;background:var(--surface2);border-radius:5px;overflow:hidden}}
.bar-fill{{height:100%;border-radius:5px}}
.bar-fill.error{{background:var(--err)}} .bar-fill.warning{{background:var(--warn)}} .bar-fill.info{{background:var(--info)}}
.bar-count{{width:32px;text-align:right;font-weight:600;font-size:12px}}

/* ── Stat kutuları ── */
.stat-grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:10px;margin-bottom:24px}}
.stat-box{{background:var(--surface);border:1px solid var(--border);border-radius:8px;
           padding:12px 16px;border-left:3px solid var(--info)}}
.stat-rule{{display:block;font-family:var(--mono);font-size:10px;color:var(--muted);margin-bottom:4px}}
.stat-msg{{font-size:12px;line-height:1.5}}

/* ── Analiz bilgi kutuları ── */
.analysis-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:12px;margin-bottom:24px}}
.analysis-card{{background:var(--surface);border:1px solid var(--border);border-left:4px solid var(--info);
                border-radius:10px;padding:16px;min-width:0}}
.analysis-head{{display:flex;justify-content:space-between;gap:12px;align-items:flex-start;margin-bottom:12px}}
.analysis-head h3{{font-size:15px;margin-bottom:4px}}
.analysis-head p{{font-size:12px;color:var(--muted);line-height:1.5}}
.jump-btn{{background:var(--surface2);border:1px solid var(--border);color:var(--info);
           border-radius:6px;padding:5px 10px;font-size:12px;cursor:pointer;white-space:nowrap}}
.jump-btn:hover{{background:var(--border)}}
.analysis-metrics{{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-bottom:12px}}
.analysis-metrics div{{background:var(--bg);border:1px solid var(--border);border-radius:7px;padding:8px}}
.analysis-metrics span{{display:block;font-size:10px;color:var(--muted);text-transform:uppercase}}
.analysis-metrics b{{display:block;font-size:18px;margin-top:2px}}
.analysis-metrics b.err{{color:var(--err)}} .analysis-metrics b.warn{{color:var(--warn)}} .analysis-metrics b.info{{color:var(--info)}}
.info-pill-row{{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px}}
.info-pill{{background:var(--surface2);border:1px solid var(--border);border-radius:999px;
            padding:3px 8px;font-family:var(--mono);font-size:10px;color:var(--muted)}}
.analysis-list{{list-style:none;display:flex;flex-direction:column;gap:8px;max-height:360px;overflow:auto;padding-right:4px}}
.analysis-list li{{background:var(--bg);border:1px solid var(--border);border-radius:7px;padding:9px;font-size:12px;line-height:1.45}}
.mini-sev{{display:inline-block;border-radius:4px;padding:1px 5px;font-size:10px;font-weight:700;margin-right:6px}}
.mini-sev.error{{background:var(--err-bg);color:var(--err)}} .mini-sev.warning{{background:var(--warn-bg);color:var(--warn)}} .mini-sev.info{{background:var(--info-bg);color:var(--info)}}
.mini-entity{{display:inline-block;color:var(--muted);font-family:var(--mono);font-size:10px;margin-left:6px}}

/* ── Harita kartları ── */
.map-section-header{{
    display:flex;align-items:center;justify-content:space-between;
    margin:28px 0 16px;
}}
.map-count-badge{{
    background:var(--info-bg);color:var(--info);
    border-radius:20px;padding:3px 12px;
    font-size:12px;font-weight:600;
}}

.map-cards-grid{{display:flex;flex-direction:column;gap:12px;}}

.map-card{{
    background:var(--surface);
    border:1px solid var(--border);
    border-radius:12px;
    overflow:hidden;
    transition:border-color .2s;
}}
.map-card.available{{cursor:default}}
.map-card.available:hover{{border-color:#4a5568}}
.map-card.disabled{{opacity:.45}}

.map-card-header{{
    display:flex;align-items:center;gap:12px;
    padding:14px 18px;
    cursor:pointer;
    user-select:none;
}}
.map-card.available .map-card-header:hover{{background:var(--surface2)}}

.map-icon-lg{{font-size:22px;flex-shrink:0;width:36px;text-align:center}}
.map-card-meta{{flex:1;min-width:0}}
.map-card-title{{font-size:14px;font-weight:600;margin-bottom:1px}}
.map-card-title.muted{{color:var(--muted)}}
.map-card-desc{{font-size:12px;color:var(--muted)}}

.map-header-right{{display:flex;align-items:center;gap:10px;flex-shrink:0}}
.map-ext-link{{
    color:var(--info);font-size:14px;
    padding:4px 8px;border-radius:5px;
    border:1px solid var(--border);
    background:var(--surface2);
    transition:background .15s;
    text-decoration:none;
}}
.map-ext-link:hover{{background:var(--border)}}
.map-toggle-arrow{{
    color:var(--muted);font-size:12px;
    transition:transform .25s;display:inline-block;
}}
.map-toggle-arrow.open{{transform:rotate(180deg)}}

.map-status-badge{{
    padding:3px 10px;border-radius:20px;
    font-size:11px;font-weight:600;
}}
.map-status-badge.unavailable{{
    background:rgba(139,148,158,.12);
    color:var(--muted);
    border:1px solid rgba(139,148,158,.25);
}}

/* Bilgi kutusu */
.map-info-box{{
    display:flex;align-items:flex-start;gap:10px;
    margin:0 18px 0;
    padding:10px 14px;
    background:rgba(121,192,255,.07);
    border:1px solid rgba(121,192,255,.2);
    border-radius:8px;
    font-size:12px;
    line-height:1.6;
    color:var(--text);
}}
.map-info-icon{{
    flex-shrink:0;width:20px;height:20px;
    background:var(--info);color:#0d1117;
    border-radius:50%;display:flex;align-items:center;justify-content:center;
    font-size:11px;font-weight:700;margin-top:1px;
}}
.map-info-text{{flex:1}}
.map-info-close{{
    flex-shrink:0;background:none;border:none;
    color:var(--muted);cursor:pointer;font-size:14px;
    padding:0 2px;line-height:1;
}}
.map-info-close:hover{{color:var(--text)}}

/* İframe */
.map-body{{padding:0 18px 18px}}
.map-iframe{{
    width:100%;height:520px;
    border-radius:8px;border:1px solid var(--border);
    background:var(--surface2);
    display:block;margin-top:12px;
}}

.map-unavailable-body{{
    padding:20px 18px;
    color:var(--muted);font-size:13px;
}}

.muted-note{{color:var(--muted);font-size:12px;margin:6px 0 12px}}
.hidden{{display:none!important}}
@media (max-width: 760px){{
    header{{padding:16px}}
    .container{{padding:18px 16px}}
    .executive-hero{{grid-template-columns:1fr;padding:20px}}
    .executive-hero h2{{font-size:23px}}
    .exec-two-col{{grid-template-columns:1fr}}
    .bar-label{{width:150px}}
}}

/* ── Drill-down (Ham veride gör) ─────────────────────── */
.drill-cell{{white-space:nowrap}}
.drill-btn{{
    background:linear-gradient(135deg,#1f6feb,#2ea043);
    color:#fff;border:none;border-radius:6px;
    padding:4px 10px;font-size:11px;cursor:pointer;
    font-weight:600;transition:transform .15s,box-shadow .15s;
}}
.drill-btn:hover{{transform:translateY(-1px);box-shadow:0 4px 10px rgba(31,111,235,.4)}}
.drill-modal{{
    position:fixed;inset:0;background:rgba(0,0,0,.75);
    display:flex;align-items:center;justify-content:center;
    z-index:9999;backdrop-filter:blur(4px);
}}
.drill-modal.hidden{{display:none}}
.drill-modal-card{{
    background:var(--surface);border:1px solid var(--border);
    border-radius:12px;width:min(1300px,95vw);max-height:88vh;
    display:flex;flex-direction:column;overflow:hidden;
    box-shadow:0 25px 50px -12px rgba(0,0,0,.7);
}}
.drill-modal-head{{
    display:flex;align-items:center;justify-content:space-between;
    padding:16px 22px;border-bottom:1px solid var(--border);
    background:var(--surface2);
}}
.drill-modal-head h3{{margin:0;font-size:16px;color:var(--text)}}
.drill-modal-head .drill-sub{{color:var(--muted);font-size:12px;margin-top:3px}}
.drill-modal-close{{
    background:none;border:none;color:var(--muted);font-size:24px;
    cursor:pointer;padding:0 8px;line-height:1;
}}
.drill-modal-close:hover{{color:var(--err)}}
.drill-modal-body{{padding:0;overflow:auto;flex:1}}
.drill-group{{border-bottom:1px solid var(--border)}}
.drill-group-head{{
    padding:10px 22px;background:var(--surface2);
    font-weight:600;color:var(--info);font-size:13px;
    position:sticky;top:0;z-index:5;
    border-bottom:1px solid var(--border);
}}
.drill-group-head .drill-count{{
    background:var(--info);color:#000;padding:2px 8px;
    border-radius:10px;font-size:11px;margin-left:8px;
}}
.drill-table-wrap{{overflow-x:auto;max-height:50vh}}
.drill-table{{width:100%;border-collapse:collapse;font-size:12px;font-family:'JetBrains Mono',monospace}}
.drill-table th{{
    position:sticky;top:0;background:var(--surface2);
    padding:8px 12px;text-align:left;color:var(--muted);
    border-bottom:1px solid var(--border);font-size:11px;
    text-transform:uppercase;white-space:nowrap;
}}
.drill-table td{{padding:6px 12px;border-bottom:1px solid var(--border);color:var(--text);white-space:nowrap}}
.drill-table tr:hover td{{background:rgba(255,255,255,.03)}}
.drill-table td.match{{background:rgba(46,160,67,.15);font-weight:600;color:var(--green)}}
.drill-empty{{padding:40px;text-align:center;color:var(--muted)}}
</style>
</head>
<body>

<header>
	    <div>
	        <h1>🚌 GTFS - Smartcard Raporu</h1>
	        <p style="color:var(--muted);font-size:12px;margin-top:2px">Otomatik oluşturuldu — gtfs-based-smart-card-editor</p>
	    </div>
	    <div style="display:flex;gap:8px;flex-wrap:wrap">
	        <button class="header-btn" onclick="showReportPage('summary')">Yönetici Özeti</button>
	        <button class="header-btn" onclick="showReportPage('detail','#section-errors')">❌ Hatalar</button>
	        <button class="header-btn" onclick="showReportPage('detail','#section-warnings')">⚠️ Uyarılar</button>
	        <button class="header-btn" onclick="showReportPage('detail','#section-infos')">ℹ️ Bilgiler</button>
	        {trip_match_header_link}
	        {annotated_header_link}
	        <button class="header-btn" onclick="showReportPage('detail','#section-maps')">🗺️ Haritalar</button>
	    </div>
	</header>
	
	<div class="container">

    <section id="summary-page" class="page executive-page">
        <div class="executive-hero">
            <div>
                <div class="executive-kicker">1. Sayfa · Yönetici Özeti</div>
	                <h2>GTFS - Smartcard: <span class="status-pill {status_cls}">{status_label}</span></h2>
	                <p>{status_text}</p>
	                <div class="exec-actions">
	                    <button class="primary-action" onclick="showReportPage('detail')">2. Sayfaya Geç: Detaylı Rapor</button>
	                    <button class="secondary-action" onclick="showReportPage('detail','#section-errors')">Hataları Aç</button>
                        {raw_error_button}
	                </div>
            </div>
            <div class="exec-metric {'danger' if errors else 'ok'}">
                <div class="exec-metric-label">Toplam sorun</div>
                <div class="exec-metric-value">{issue_total:,}</div>
                <div class="exec-metric-detail">Hata {len(errors):,} · Uyarı {len(warnings):,} · Bilgi {len(infos):,}</div>
            </div>
	        </div>

        <h2>Kullanılan veriler</h2>
        <div class="source-strip">{data_source_cards}</div>

        <h2>Etiket açıklamaları</h2>
        <div class="label-info-grid">
            <div class="label-info error">
                <h3>❌ HATA / Kritik</h3>
                <p>Veri eşleşmesini, rapor sonucunu veya işletme kararını doğrudan etkileyebilecek kayıt. Öncelik kırmızı etiketli satırlardadır.</p>
            </div>
            <div class="label-info warning">
                <h3>⚠️ UYARI</h3>
                <p>Veri kalitesi veya operasyon açısından kontrol edilmesi gereken durum. Raporu durdurmaz ama iyileştirme gerektirebilir.</p>
            </div>
            <div class="label-info info">
                <h3>ℹ️ BİLGİ</h3>
                <p>Sayım, oran, özet veya bağlam bilgisi. Hata değildir; raporu anlamak için destekleyici metrik sağlar.</p>
            </div>
        </div>

	        <h2>Önemli oranlar</h2>
        <div class="exec-grid">{executive_metrics}</div>

        {executive_impact_block}

        <div class="exec-two-col">
            <div class="exec-panel">
                <h2>Kural grupları</h2>
                <table class="exec-table">
                    <thead><tr><th>Grup</th><th>Hata</th><th>Uyarı</th><th>Bilgi</th></tr></thead>
                    <tbody>{group_summary_rows}</tbody>
                </table>
            </div>
            <div class="exec-panel">
                <h2>En önemli hata kuralları</h2>
                <table class="exec-table">
                    <thead><tr><th>Kural ID</th><th>Adet</th><th>Örnek mesaj</th></tr></thead>
                    <tbody>{important_rule_rows}</tbody>
                </table>
            </div>
        </div>
    </section>

    <section id="detail-page" class="page detail-page hidden-page">
	
	    <!-- Özet kartlar -->
	    <div class="cards">{cards}</div>

    <!-- Grup nav -->
    <h2>Kural Grupları</h2>
    <div class="group-nav">
        <button class="grp-btn active" data-group="all" onclick="filterGroup('all',this)">
            ☰ Tümü <span class="badge info">{len(r.issues)}</span>
        </button>
        {group_nav}
    </div>

    {analysis_info_boxes}

    {trip_time_box}

    <!-- İstatistikler -->
    {f'<h2>İstatistikler</h2><div class="stat-grid">{stat_boxes}</div>' if stat_boxes else ''}

    <!-- Dosya özeti -->
    <h2>Dosya Bazlı Özet</h2>
    <table>
        <thead><tr><th>Dosya</th><th>Hata</th><th>Uyarı</th><th>Bilgi</th></tr></thead>
        <tbody>{file_rows}</tbody>
    </table>

    <!-- Faz 1 özeti — 18 kural kategori kategori -->
    <h2>Faz 1 Kural Özeti
        <span style="font-size:14px;font-weight:normal;color:#8b949e;margin-left:8px">
            ({phase1_active_count}/18 kural tetiklendi · toplam {phase1_total_issues} bulgu)
        </span>
    </h2>
    <table>
        <thead>
            <tr>
                <th>Kural ID</th>
                <th>Açıklama</th>
                <th>Kategori</th>
                <th>Bulgu</th>
                <th>Severity Dağılımı</th>
            </tr>
        </thead>
        <tbody>{phase1_rows}</tbody>
    </table>

    <!-- Faz 2 özeti — 12 kural kategori kategori -->
    <h2>Faz 2 Kural Özeti
        <span style="font-size:14px;font-weight:normal;color:#8b949e;margin-left:8px">
            ({phase2_active_count}/{len(PHASE2_RULES)} kural tetiklendi · toplam {phase2_total_issues} bulgu)
        </span>
    </h2>
    <table>
        <thead>
            <tr>
                <th>Kural ID</th>
                <th>Açıklama</th>
                <th>Kategori</th>
                <th>Bulgu</th>
                <th>Severity Dağılımı</th>
            </tr>
        </thead>
        <tbody>{phase2_rows}</tbody>
    </table>

    <!-- Faz 3 özeti — 4 kural kategori kategori -->
    <h2>Faz 3 Kural Özeti
        <span style="font-size:14px;font-weight:normal;color:#8b949e;margin-left:8px">
            ({phase3_active_count}/{len(PHASE3_RULES)} kural tetiklendi · toplam {phase3_total_issues} bulgu)
        </span>
    </h2>
    <table>
        <thead>
            <tr>
                <th>Kural ID</th>
                <th>Açıklama</th>
                <th>Kategori</th>
                <th>Bulgu</th>
                <th>Severity Dağılımı</th>
            </tr>
        </thead>
        <tbody>{phase3_rows}</tbody>
    </table>

    <!-- Kural sıklığı -->
    <h2>Kural Sıklığı (Top 15)</h2>
    <div>{bar_rows}</div>

    <!-- Katlanabilir sorun bölümleri -->
    <h2 style="margin-top:32px">Sorunlar</h2>
    <div class="toolbar">
        <input class="search-box" id="search" type="text"
               placeholder="Mesaj, kural ID, entity_id, dosya ara..."
               oninput="liveSearch(this.value)">
    </div>

    {errors_section}
    {warnings_section}
    {infos_section}

    <h2 style="margin-top:32px">Kategori Bazlı Hatalar</h2>
    {category_sections}

    <!-- Haritalar -->
    <div class="map-section-header" id="section-maps">
        <h2 style="margin:0">🗺️ Haritalar &amp; Grafikler</h2>
        <span class="map-count-badge">{available_count} / {len(MAP_DEFINITIONS)} hazır</span>
    </div>
    {maps_open_note}
	    <div class="map-cards-grid">
	        {map_cards_html}
	    </div>

    </section>
	
	</div>

<script>
// ── Sayfa geçişi ─────────────────────────────────────────────
function showReportPage(page, anchor) {{
    const summary = document.getElementById('summary-page');
    const detail = document.getElementById('detail-page');
    const showDetail = page === 'detail';

    summary.classList.toggle('hidden-page', showDetail);
    detail.classList.toggle('hidden-page', !showDetail);

    if (showDetail) {{
        window.location.hash = anchor || '#detail-page';
        requestAnimationFrame(() => {{
            const target = anchor ? document.querySelector(anchor) : detail;
            if (target) target.scrollIntoView({{behavior:'smooth', block:'start'}});
        }});
    }} else {{
        window.location.hash = '#summary';
        window.scrollTo({{top:0, behavior:'smooth'}});
    }}
}}

window.addEventListener('DOMContentLoaded', () => {{
    if (window.location.hash && window.location.hash !== '#summary') {{
        showReportPage('detail', window.location.hash);
    }}
}});

// ── Grup filtresi ────────────────────────────────────────────
let _grp = 'all';
function filterGroup(grp, btn) {{
    _grp = grp;
    showReportPage('detail');
    document.querySelectorAll('.grp-btn').forEach(b => b.classList.remove('active'));
    if (btn) btn.classList.add('active');
    applyFilters();
}}

function applyFilters() {{
    const search = document.getElementById('search');
    const q = search ? search.value.toLowerCase() : '';
    const hasActiveFilter = _grp !== 'all' || !!q;
    document.querySelectorAll('.issue-table tbody tr[data-group]').forEach(row => {{
        const grp = row.dataset.group;
        const txt = row.textContent.toLowerCase();
        const grpOk = _grp === 'all' || grp === _grp;
        const txtOk = !q || txt.includes(q);
        const isExtra = row.classList.contains('extra-row');
        if (!grpOk || !txtOk) {{
            row.classList.add('hidden');
            if (isExtra && hasActiveFilter) row.classList.remove('visible');
        }} else {{
            row.classList.remove('hidden');
            if (isExtra && hasActiveFilter) row.classList.add('visible');
            if (isExtra && !hasActiveFilter) row.classList.remove('visible');
        }}
    }});
    document.querySelectorAll('.toggle-row').forEach(tr => {{
        tr.classList.toggle('hidden', hasActiveFilter);
    }});
}}

function liveSearch(q) {{
    applyFilters();
}}

// ── Katlanabilir bölümler ────────────────────────────────────
function toggleSection(key, extraCount, btn) {{
    const tbody = document.getElementById('tbody-' + key);
    const extras = tbody.querySelectorAll('.extra-row');
    const isOpen = btn.classList.contains('open');

    if (isOpen) {{
        extras.forEach(r => {{ r.classList.remove('visible'); r.classList.remove('hidden'); }});
        btn.classList.remove('open');
        btn.querySelector('.expand-text').textContent = extraCount + ' sonuç daha göster';
        btn.querySelector('.expand-arrow').style.transform = '';
    }} else {{
        extras.forEach(r => {{ r.classList.add('visible'); }});
        btn.classList.add('open');
        btn.querySelector('.expand-text').textContent = 'Daha azını göster';
        btn.querySelector('.expand-arrow').style.transform = 'rotate(180deg)';
    }}
}}

// ── Harita kartları ─────────────────────────────────────────
function toggleMapCard(cardId, iframeId, headerEl) {{
    const body    = document.getElementById('map-body-' + cardId);
    const arrow   = headerEl.querySelector('.map-toggle-arrow');
    const iframe  = document.getElementById(iframeId);
    const isOpen  = body.style.display !== 'none';

    if (isOpen) {{
        body.style.display = 'none';
        arrow.classList.remove('open');
    }} else {{
        body.style.display = 'block';
        arrow.classList.add('open');
        // lazy load: src'yi sadece ilk açılışta yükle
        if (!iframe.src || iframe.src === window.location.href) {{
            iframe.src = iframe.dataset.src;
        }}
    }}
}}

// ── Drill-down: Ham Veride Gör ───────────────────────────────
window.RELATED_ROWS = {drill_json};

function _esc(s) {{
    return String(s ?? "").replace(/[&<>"']/g, c => ({{
        '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'
    }})[c]);
}}

function openDrill(idx) {{
    const data = window.RELATED_ROWS[idx];
    if (!data) {{
        alert("Bu sorun için ham veri bulunamadı");
        return;
    }}
    const modal = document.getElementById('drill-modal');
    const titleEl = document.getElementById('drill-title');
    const subEl = document.getElementById('drill-sub');
    const bodyEl = document.getElementById('drill-modal-body');

    titleEl.textContent = data.rule_id || 'Ham Veri';
    subEl.textContent = data.entity_id ? ('Entity ID: ' + data.entity_id) : '';

    let html = '';
    if (!data.groups || !data.groups.length) {{
        html = '<div class="drill-empty">Bu sorun için ham veri yok</div>';
    }} else {{
        for (const g of data.groups) {{
            const cols = g.columns || (g.rows.length ? Object.keys(g.rows[0]) : []);
            const eid = data.entity_id;
            html += `<div class="drill-group">
                <div class="drill-group-head">📂 ${{_esc(g.source)}}<span class="drill-count">${{g.rows.length}} satır</span></div>
                <div class="drill-table-wrap">
                <table class="drill-table">
                    <thead><tr>${{cols.map(c => `<th>${{_esc(c)}}</th>`).join('')}}</tr></thead>
                    <tbody>
                    ${{g.rows.map(r => `<tr>${{cols.map(c => {{
                        const v = r[c];
                        const cls = (eid && String(v ?? '').trim() === eid) ? ' class="match"' : '';
                        return `<td${{cls}}>${{_esc(v)}}</td>`;
                    }}).join('')}}</tr>`).join('')}}
                    </tbody>
                </table>
                </div>
            </div>`;
        }}
    }}
    bodyEl.innerHTML = html;
    modal.classList.remove('hidden');
}}

function closeDrill() {{
    document.getElementById('drill-modal').classList.add('hidden');
}}

document.addEventListener('click', e => {{
    const btn = e.target.closest('.drill-btn');
    if (btn && btn.dataset.idx) {{
        e.preventDefault();
        openDrill(btn.dataset.idx);
    }}
}});
document.addEventListener('keydown', e => {{
    if (e.key === 'Escape') closeDrill();
}});
</script>

<!-- ── Drill-down modal ────────────────────────────── -->
<div id="drill-modal" class="drill-modal hidden" onclick="if(event.target===this)closeDrill()">
    <div class="drill-modal-card">
        <div class="drill-modal-head">
            <div>
                <h3 id="drill-title">Ham Veri</h3>
                <div id="drill-sub" class="drill-sub"></div>
            </div>
            <button class="drill-modal-close" onclick="closeDrill()">✕</button>
        </div>
        <div class="drill-modal-body" id="drill-modal-body"></div>
    </div>
</div>

</body>
</html>
"""
