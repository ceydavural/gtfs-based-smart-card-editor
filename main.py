"""
main.py — GTFS Validator CLI (GENİŞLETİLMİŞ)

Kullanım:
    python main.py <gtfs_klasoru_veya_.zip> [seçenekler]

Seçenekler:
    --html                    HTML raporu oluştur
    --html-out FILE           HTML çıktı dosyası adı (varsayılan: gtfs_report.html)
    --json                    JSON raporu oluştur
    --json-out FILE           JSON çıktı dosyası adı (varsayılan: gtfs_report.json)
    --smartcard-stops FILE    Akıllı kart stop_id listesi (.txt / .csv, her satır bir ID)
    --smartcard-routes FILE   Akıllı kart route_id listesi
    --smartcard-trips FILE    Akıllı kart trip_id listesi  ← YENİ
    --smartcard-data FILE     Tam akıllı kart CSV/TSV (card_id,stop_id,route_id,trip_id,timestamp)  ← YENİ
    --quiet                   Sadece çıkış kodu döndür (0=geçerli, 1=hatalı)
    --no-stats                İstatistik (INFO/STATS) grubunu gizle

Çıkış kodu:
    0 — hata yok
    1 — en az bir ERROR
    2 — dosya bulunamadı
"""

import sys
import os
import argparse
import pandas as pd

from validator import GTFSValidator
from report import ReportBuilder
from rules_engine import RuleGroup
from maps import GTFSVisualizer


# ──────────────────────────────────────────────────────────────
# Yardımcılar
# ──────────────────────────────────────────────────────────────

def load_id_file(path: str) -> set[str]:
    """Her satırda bir ID olan düz metin / CSV dosyasını okur."""
    ids: set[str] = set()
    with open(path, encoding="utf-8") as f:
        for line in f:
            val = line.strip().split(",")[0].strip()
            if val and not val.startswith("#"):
                ids.add(val)
    return ids


def load_smartcard_data(path: str) -> pd.DataFrame | None:
    """
    Tam akıllı kart CSV/TSV dosyasını okur.
    Beklenen kolonlar (esnek): card_id, stop_id, route_id, trip_id, timestamp
    Gerçek kolon adları farklı olabilir; sistem otomatik eşleştirir.
    """
    try:
        sep = "\t" if path.endswith(".tsv") else ","
        df  = pd.read_csv(path, sep=sep, encoding="utf-8", dtype=str, low_memory=False)
        df  = df.fillna("").apply(lambda col: col.str.strip() if col.dtype == object else col)
        print(f"  📋 Akıllı kart verisi yüklendi: {len(df):,} satır, kolonlar: {list(df.columns)}")
        return df
    except Exception as e:
        print(f"  ⚠️  Akıllı kart verisi okunamadı: {e}", file=sys.stderr)
        return None


def _extract_ids_from_df(df: pd.DataFrame, *col_candidates: str) -> set[str]:
    for col in col_candidates:
        if col in df.columns:
            return set(df[col].dropna().astype(str).str.strip()) - {""}
    return set()


# ──────────────────────────────────────────────────────────────
# Terminal çıktısı
# ──────────────────────────────────────────────────────────────

def print_terminal(report, no_stats: bool):
    r = report
    W = 72

    C = {
        "reset":  "\033[0m",  "bold":   "\033[1m",
        "red":    "\033[91m", "yellow": "\033[93m",
        "cyan":   "\033[96m", "green":  "\033[92m",
        "grey":   "\033[90m", "white":  "\033[97m",
        "purple": "\033[95m", "orange": "\033[33m",
    }
    def c(text, *codes): return "".join(codes) + str(text) + C["reset"]

    print()
    print(c("═" * W, C["bold"]))
    print(c("  GTFS DOĞRULAMA RAPORU", C["bold"], C["white"]))
    print(c("═" * W, C["bold"]))

    status = (c("✅ GEÇERLİ", C["bold"], C["green"]) if r.is_valid()
              else c("❌ GEÇERSİZ", C["bold"], C["red"]))
    print(f"  Durum    : {status}")
    print(f"  Toplam   : {c(len(r.issues), C['bold'])} sorun")
    print(f"  ❌ Hata  : {c(len(r.errors),   C['bold'], C['red'])}")
    print(f"  ⚠️  Uyarı : {c(len(r.warnings), C['bold'], C['yellow'])}")
    print(f"  ℹ️  Bilgi  : {c(len(r.infos),    C['bold'], C['cyan'])}")

    # Akıllı kart anomali özeti
    from report import SMARTCARD_ANOMALY_RULES
    from rules_engine import VALIDATOR_ANOMALY_RULES
    sc_anomalies  = [i for i in r.issues
                     if i.group == RuleGroup.SMARTCARD
                     and i.rule_id in SMARTCARD_ANOMALY_RULES]
    val_anomalies = [i for i in r.issues
                     if i.group == RuleGroup.VALIDATOR]
    if sc_anomalies:
        print(f"  💳 SC Anomali: {c(len(sc_anomalies), C['bold'], C['purple'])}")
    if val_anomalies:
        val_errors   = sum(1 for x in val_anomalies if x.severity == "ERROR")
        val_warnings = sum(1 for x in val_anomalies if x.severity == "WARNING")
        print(f"  📡 Validatör : {c(len(val_anomalies), C['bold'], C['orange'])} "
              f"({c(f'E:{val_errors}', C['red'])} / {c(f'W:{val_warnings}', C['yellow'])})")

    # Grup özeti
    print()
    print(c("  GRUP ÖZETİ", C["bold"]))
    print(c("  " + "─" * 68, C["grey"]))
    group_labels = {
        RuleGroup.STRUCTURE: "Yapı",
        RuleGroup.RELATIONS: "İlişkiler",
        RuleGroup.QUALITY:   "Veri Kalitesi",
        RuleGroup.SMARTCARD: "Akıllı Kart",
        RuleGroup.VALIDATOR: "Validatör",
        RuleGroup.OCCUPANCY: "Doluluk",
        RuleGroup.ALIGHTING: "İniş Tahmini",
        RuleGroup.STATS:     "İstatistik",
    }
    for grp, label in group_labels.items():
        items = r.by_group().get(grp, [])
        if not items: continue
        if no_stats and grp == RuleGroup.STATS: continue
        e   = sum(1 for x in items if x.severity == "ERROR")
        w   = sum(1 for x in items if x.severity == "WARNING")
        inf = sum(1 for x in items if x.severity == "INFO")
        es  = c(f"E:{e}",   C["red"])    if e   else f"E:{e}"
        ws  = c(f"W:{w}",   C["yellow"]) if w   else f"W:{w}"
        is_ = c(f"I:{inf}", C["cyan"])   if inf else f"I:{inf}"
        print(f"  {label:<18} {es}  {ws}  {is_}")

    # Akıllı kart anomali detayları
    if sc_anomalies:
        print()
        print(c("  💳 AKILLI KART ANOMALİLERİ", C["bold"], C["purple"]))
        print(c("  " + "─" * 68, C["grey"]))
        for issue in sc_anomalies[:20]:  # max 20 göster
            icon, col = {
                "WARNING": ("⚠️ ", C["yellow"]),
                "ERROR":   ("❌", C["red"]),
                "INFO":    ("ℹ️ ", C["cyan"]),
            }.get(issue.severity, ("•", C["grey"]))
            eid = f" <{issue.entity_id}>" if issue.entity_id else ""
            print(f"  {icon} {c(issue.rule_id + eid, col)}")
            print(f"     {issue.message}")
        if len(sc_anomalies) > 20:
            print(c(f"  ... ve {len(sc_anomalies)-20} anomali daha (HTML raporunda görüntüleyin)", C["grey"]))

    # Validatör anomali detayları
    if val_anomalies:
        print()
        print(c("  📡 VALIDATÖR ANOMALİLERİ", C["bold"], C["orange"]))
        print(c("  " + "─" * 68, C["grey"]))
        # Kural açıklamaları
        VAL_RULE_LABELS = {
            "VAL-01_EXPIRED_CARD_HIGH":    "Süresi Geçmiş Kart Oranı Yüksek",
            "VAL-02_RETAP_RATE_HIGH":      "Tekrar Okutma Oranı Yüksek",
            "VAL-03_MISSING_COORD_HIGH":   "Eksik Koordinat Oranı Yüksek",
            "VAL-04_DUPLICATE_BOARDING":   "Çakışan Normal Biniş",
            "VAL-05_CHARGED_SUBSCRIPTION": "Ücret Alınan Abonman",
            "VAL-06_VOLUME_ANOMALY":       "Anormal İşlem Hacmi",
            "VAL-07_RISK_SCORE":           "Risk Skoru",
            "VAL-00_NO_VALIDATOR_COLUMN":  "Validatör Sütunu Eksik",
        }
        # Özet satırlarını önce göster (entity_id yok), sonra detayları
        summary   = [i for i in val_anomalies if not i.entity_id]
        details   = [i for i in val_anomalies if     i.entity_id]
        shown     = 0
        MAX_SHOW  = 25
        for issue in summary + details:
            if shown >= MAX_SHOW:
                break
            icon, col = {
                "WARNING": ("⚠️ ", C["yellow"]),
                "ERROR":   ("❌", C["red"]),
                "INFO":    ("ℹ️ ", C["cyan"]),
            }.get(issue.severity, ("•", C["grey"]))
            label = VAL_RULE_LABELS.get(issue.rule_id, issue.rule_id)
            eid   = f" <{issue.entity_id}>" if issue.entity_id else ""
            print(f"  {icon} {c(label + eid, col)}")
            print(f"     {issue.message}")
            shown += 1
        if len(val_anomalies) > MAX_SHOW:
            print(c(f"  ... ve {len(val_anomalies)-MAX_SHOW} bulgu daha (HTML raporunda görüntüleyin)", C["grey"]))

    # Tüm sorunlar
    print()
    print(c("  SORUNLAR", C["bold"]))
    print(c("  " + "─" * 68, C["grey"]))
    non_sc_issues = [i for i in r.issues
                     if not (i.group == RuleGroup.SMARTCARD and i.rule_id in SMARTCARD_ANOMALY_RULES)]
    for issue in non_sc_issues:
        if no_stats and issue.group == RuleGroup.STATS: continue
        if issue.severity == "INFO" and issue.group == RuleGroup.STATS: continue
        icon, col = {
            "ERROR":   ("❌", C["red"]),
            "WARNING": ("⚠️ ", C["yellow"]),
            "INFO":    ("ℹ️ ", C["cyan"]),
        }.get(issue.severity, ("•", C["grey"]))
        loc      = f" satır {issue.row}"   if issue.row      else ""
        col_info = f" [{issue.column}]"    if issue.column   else ""
        eid      = f" <{issue.entity_id}>" if issue.entity_id else ""
        file_str = c(f"{issue.file}{loc}{col_info}{eid}", col)
        rule_str = c(issue.rule_id, C["grey"])
        print(f"  {icon} {file_str}  {rule_str}")
        print(f"     {issue.message}")

    print(c("═" * W, C["bold"]))
    print()


# ──────────────────────────────────────────────────────────────
# main
# ──────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="GTFS feed doğrulayıcı (genişletilmiş akıllı kart desteğiyle)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("path",                help="GTFS klasörü veya .zip dosyası")
    parser.add_argument("--html",              action="store_true")
    parser.add_argument("--html-out",          default="gtfs_report.html", metavar="FILE")
    parser.add_argument("--json",              action="store_true")
    parser.add_argument("--json-out",          default="gtfs_report.json", metavar="FILE")
    parser.add_argument("--smartcard-stops",   metavar="FILE",
                        help="Akıllı kart stop_id listesi (düz metin / CSV)")
    parser.add_argument("--smartcard-routes",  metavar="FILE",
                        help="Akıllı kart route_id listesi")
    parser.add_argument("--smartcard-trips",   metavar="FILE",
                        help="Akıllı kart trip_id listesi  ← YENİ")
    parser.add_argument("--smartcard-data",    metavar="FILE",
                        help="Tam akıllı kart CSV — card_id/stop_id/route_id/trip_id/timestamp  ← YENİ")
    parser.add_argument("--trip-occupancy",    metavar="FILE",
                        help="Trip bazlı doluluk CSV — trip_id/route_id/max_onboard/ridership/is_gtfs_trip/trip_start_source  ← YENİ")
    parser.add_argument("--quiet",             action="store_true")
    parser.add_argument("--no-stats",          action="store_true")
    args = parser.parse_args()

    if not os.path.exists(args.path):
        print(f"Hata: '{args.path}' bulunamadı.", file=sys.stderr)
        sys.exit(2)

    # ── Akıllı kart ID setleri ──────────────────────────────────────────────
    sc_stops  = load_id_file(args.smartcard_stops)  if args.smartcard_stops  else None
    sc_routes = load_id_file(args.smartcard_routes) if args.smartcard_routes else None
    sc_trips  = load_id_file(args.smartcard_trips)  if args.smartcard_trips  else None

    # Tam veri dosyası varsa, ID setlerini ve raw satırları da çıkar
    sc_df: pd.DataFrame | None = None
    sc_rows: list[dict] = []
    if args.smartcard_data:
        sc_df = load_smartcard_data(args.smartcard_data)
        if sc_df is not None:
            sc_rows = sc_df.to_dict("records")
            # ID setlerini tam veriden türet (listeler verilmediyse)
            if sc_stops  is None:
                sc_stops  = _extract_ids_from_df(sc_df, "stop_id",  "durak_id",  "stopid")  or None
            if sc_routes is None:
                sc_routes = _extract_ids_from_df(sc_df, "route_id", "hat_id",    "routeid") or None
            if sc_trips  is None:
                sc_trips  = _extract_ids_from_df(sc_df, "trip_id",  "sefer_id",  "tripid")  or None

    # ── Trip occupancy ──────────────────────────────────────────────────────
    occ_rows: list[dict] = []
    if args.trip_occupancy:
        try:
            occ_df = pd.read_csv(args.trip_occupancy, dtype=str, low_memory=False).fillna("")
            occ_rows = occ_df.to_dict("records")
            print(f"  📊 Trip doluluk verisi yüklendi: {len(occ_rows):,} satır, kolonlar: {list(occ_df.columns)}")
        except Exception as e:
            print(f"  ⚠️  Trip doluluk verisi okunamadı: {e}", file=sys.stderr)

    # ── 1. Doğrulama ────────────────────────────────────────────────────────
    validator = GTFSValidator(args.path)
    report = validator.validate(
        smartcard_stop_ids=sc_stops,
        smartcard_route_ids=sc_routes,
        smartcard_trip_ids=sc_trips,
        smartcard_rows=sc_rows,
        occupancy_rows=occ_rows,
    )

    if args.quiet:
        sys.exit(0 if report.is_valid() else 1)

    print_terminal(report, no_stats=args.no_stats)

    # ── 2. Haritalar ────────────────────────────────────────────────────────
    os.makedirs("reports", exist_ok=True)
    try:
        data_pool_df = {
            fname: pd.DataFrame(rows)
            for fname, rows in validator._ctx.files.items()
        }
        # Smartcard DataFrame'i de haritacıya ver
        if sc_df is not None:
            data_pool_df["_smartcard"] = sc_df

        GTFSVisualizer(data_pool_df).create_interactive_dashboard()
    except Exception as e:
        print(f"⚠️  Harita üretilemedi: {e}")
        import traceback; traceback.print_exc()

    # ── 3. Rapor ────────────────────────────────────────────────────────────
    builder = ReportBuilder(report, reports_dir="reports")
    if args.html:
        builder.save_html(args.html_out)
    if args.json:
        builder.save_json(args.json_out)
    if not args.html and not args.json:
        builder.save_html(args.html_out)
        builder.save_json(args.json_out)

    sys.exit(0 if report.is_valid() else 1)


if __name__ == "__main__":
    main()
 