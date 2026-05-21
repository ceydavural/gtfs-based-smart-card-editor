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
    --smartcard-data FILE     Tam akıllı kart CSV/TSV/Excel (card_id,stop_id,route_id,trip_id,timestamp)  ← YENİ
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
import csv
import html as html_lib
import re
import pandas as pd

from validator import GTFSValidator
from report import ReportBuilder
from rules_engine import RuleGroup, build_trip_time_alignment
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


def _detect_excel_header_row(path: str, max_rows: int = 20) -> int:
    preview = pd.read_excel(path, header=None, nrows=max_rows, dtype=str)
    known_headers = {
        "card_id", "stop_id", "route_id", "trip_id", "timestamp",
        "tarih", "terminal", "term. adı", "yolculuk id", "plan id", "masked pan",
    }
    for row_idx, row in preview.iterrows():
        values = [str(value).strip().lower() for value in row.dropna()]
        if len(values) >= 3 and any(value in known_headers for value in values):
            return int(row_idx)
    return 0


def _value_before_dash(series: pd.Series) -> pd.Series:
    return series.astype(str).str.split("-", n=1).str[0].str.strip()


def _add_smartcard_alias_columns(df: pd.DataFrame) -> pd.DataFrame:
    aliases = {
        "card_id": "Masked PAN",
        "trip_id": "Yolculuk ID",
        "timestamp": "Sefer Zamanı",
    }
    for target, source in aliases.items():
        if target not in df.columns and source in df.columns:
            df[target] = df[source]

    if "route_id" not in df.columns and "Hat" in df.columns:
        df["route_id"] = _value_before_dash(df["Hat"])
    if "stop_id" not in df.columns and "Durak" in df.columns:
        df["stop_id"] = _value_before_dash(df["Durak"])
    if "direction_id" not in df.columns and "Yön" in df.columns:
        direction = df["Yön"].astype(str).str.strip().str.lower()
        df["direction_id"] = direction.map({"gidiş": "0", "gidis": "0", "dönüş": "1", "donus": "1"}).fillna(direction)

    return df


def _filter_df_by_service_date(df: pd.DataFrame, service_date: str, *date_columns: str) -> pd.DataFrame:
    if not service_date:
        return df
    for col in date_columns:
        if col in df.columns:
            sample = next((str(value).strip() for value in df[col].dropna().head(20) if str(value).strip()), "")
            dayfirst = bool(re.match(r"\d{1,2}[./]\d{1,2}[./]\d{4}", sample))
            dates = pd.to_datetime(df[col], errors="coerce", dayfirst=dayfirst).dt.strftime("%Y-%m-%d")
            filtered = df[dates == service_date].copy()
            if not filtered.empty:
                return filtered
    return df.iloc[0:0].copy()


def load_smartcard_data(path: str) -> pd.DataFrame | None:
    """
    Tam akıllı kart CSV/TSV/Excel dosyasını okur.
    Beklenen kolonlar (esnek): card_id, stop_id, route_id, trip_id, timestamp
    Gerçek kolon adları farklı olabilir; sistem otomatik eşleştirir.
    """
    try:
        ext = os.path.splitext(path)[1].lower()
        if ext in {".xlsx", ".xls"}:
            df = pd.read_excel(path, header=_detect_excel_header_row(path), dtype=str)
        else:
            sep = "\t" if ext == ".tsv" else ","
            df  = pd.read_csv(path, sep=sep, encoding="utf-8", dtype=str, low_memory=False)
        df  = df.fillna("").apply(lambda col: col.str.strip() if col.dtype == object else col)
        df  = _add_smartcard_alias_columns(df)
        print(f"  📋 Akıllı kart verisi yüklendi: {len(df):,} satır, kolonlar: {list(df.columns)}")
        return df
    except Exception as e:
        print(f"  ⚠️  Akıllı kart verisi okunamadı: {e}", file=sys.stderr)
        return None


def _extract_ids_from_df(df: pd.DataFrame, *col_candidates: str) -> set[str]:
    invalid_ids = {"", "0", "0.0", "nan", "none", "null", "-"}
    for col in col_candidates:
        if col in df.columns:
            values = df[col].dropna().astype(str).str.strip()
            return {value for value in values if value.lower() not in invalid_ids}
    return set()


def save_trip_start_time_match_report(ctx, reports_dir: str = "reports") -> None:
    alignment = build_trip_time_alignment(ctx)
    rows = alignment.get("rows", [])
    if not rows:
        return

    os.makedirs(reports_dir, exist_ok=True)
    columns = [
        "id", "tenant_id", "route_id", "direction_id", "service_date",
        "trip_start_time", "max_onboard", "dataset_snapshot_id", "vehicle_plate",
    ]
    csv_path = os.path.join(reports_dir, "trip_start_time_match.csv")
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({col: row.get(col, "") for col in columns})

    matched_rows = alignment.get("matched_rows", [])
    card_only_rows = alignment.get("card_only_rows", [])
    gtfs_only_rows = alignment.get("gtfs_only_rows", [])

    for filename, items in (
        ("trip_start_time_match_matched.csv", matched_rows),
        ("trip_start_time_match_card_only.csv", card_only_rows),
        ("trip_start_time_match_gtfs_only.csv", gtfs_only_rows),
    ):
        with open(os.path.join(reports_dir, filename), "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=columns)
            writer.writeheader()
            for row in items:
                writer.writerow({col: row.get(col, "") for col in columns})

    def render_rows(items: list[dict]) -> str:
        return "\n".join(
            "<tr>" + "".join(f"<td>{html_lib.escape(str(row.get(col, '')))}</td>" for col in columns) + "</tr>"
            for row in items
        )

    html_path = os.path.join(reports_dir, "trip_start_time_match.html")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(f"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Trip Başlangıç Saati Eşleşmesi</title>
<style>
body{{margin:0;background:#0d1117;color:#e6edf3;font-family:Segoe UI,system-ui,sans-serif;font-size:13px}}
header{{position:sticky;top:0;background:#161b22;border-bottom:1px solid #30363d;padding:14px 20px;z-index:2}}
h1{{font-size:18px;margin:0 0 8px}}
.tabs{{display:flex;gap:8px;flex-wrap:wrap}}
button,a.btn{{background:#21262d;border:1px solid #30363d;color:#e6edf3;border-radius:6px;padding:6px 10px;text-decoration:none;cursor:pointer}}
button.active{{border-color:#79c0ff;color:#79c0ff}}
main{{padding:18px 20px}}
table{{width:100%;border-collapse:collapse;background:#161b22;border:1px solid #30363d}}
th,td{{padding:7px 9px;border-bottom:1px solid #30363d;text-align:left;white-space:nowrap}}
th{{position:sticky;top:86px;background:#21262d;color:#8b949e;font-size:11px;text-transform:uppercase}}
tbody tr:hover{{background:#21262d}}
.hidden{{display:none}}
.muted{{color:#8b949e}}
</style>
</head>
<body>
<header>
  <h1>Trip Başlangıç Saati Eşleşmesi</h1>
  <div class="tabs">
    <button class="active" onclick="showTab('matched', this)">Eşleşenler ({len(matched_rows)})</button>
    <button onclick="showTab('card-only', this)">Kartta var GTFS'te yok ({len(card_only_rows)})</button>
    <button onclick="showTab('gtfs-only', this)">GTFS'te var kartta yok ({len(gtfs_only_rows)})</button>
    <button onclick="showTab('all', this)">Tümü ({len(rows)})</button>
    <a class="btn" href="trip_start_time_match.csv">CSV</a>
    <a class="btn" href="trip_start_time_match_matched.csv">Eşleşen CSV</a>
    <a class="btn" href="trip_start_time_match_card_only.csv">Kart-only CSV</a>
    <a class="btn" href="trip_start_time_match_gtfs_only.csv">GTFS-only CSV</a>
  </div>
  <div class="muted" style="margin-top:8px">Doluluk hesaplaması yoktur; 1'e 1 ve ±30 dk başlangıç saati eşleştirmesine göre tüm kart ve GTFS tripleri üç kümeye ayrılır.</div>
</header>
<main>
  <section id="tab-matched">
    <table><thead><tr>{"".join(f"<th>{html_lib.escape(col)}</th>" for col in columns)}</tr></thead><tbody>{render_rows(matched_rows)}</tbody></table>
  </section>
  <section id="tab-card-only" class="hidden">
    <table><thead><tr>{"".join(f"<th>{html_lib.escape(col)}</th>" for col in columns)}</tr></thead><tbody>{render_rows(card_only_rows)}</tbody></table>
  </section>
  <section id="tab-gtfs-only" class="hidden">
    <table><thead><tr>{"".join(f"<th>{html_lib.escape(col)}</th>" for col in columns)}</tr></thead><tbody>{render_rows(gtfs_only_rows)}</tbody></table>
  </section>
  <section id="tab-all" class="hidden">
    <table><thead><tr>{"".join(f"<th>{html_lib.escape(col)}</th>" for col in columns)}</tr></thead><tbody>{render_rows(rows)}</tbody></table>
  </section>
</main>
<script>
function showTab(name, btn){{
  document.querySelectorAll('main section').forEach(s => s.classList.add('hidden'));
  document.getElementById('tab-' + name).classList.remove('hidden');
  document.querySelectorAll('button').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
}}
</script>
</body>
</html>""")
    print(f"Trip başlangıç eşleşme raporu: {os.path.abspath(html_path)}")


def _code_label(issue) -> str:
    return f"{issue.severity}:{issue.rule_id}"


def _append_code(series_codes: dict[int, set[str]], indices, code: str) -> None:
    for idx in indices:
        series_codes.setdefault(int(idx), set()).add(code)


def _matching_indices(df: pd.DataFrame, columns: list[str], value: str):
    if not value:
        return []
    value = str(value).strip()
    matches = pd.Series(False, index=df.index)
    for col in columns:
        if col in df.columns:
            matches = matches | (df[col].astype(str).str.strip() == value)
    return df.index[matches].tolist()


def _write_annotated_table_html(df: pd.DataFrame, csv_path: str, title: str) -> None:
    html_path = os.path.splitext(csv_path)[0] + ".html"
    columns = list(df.columns)

    def row_class(codes: str) -> str:
        if "ERROR:" in codes:
            return "row-error"
        if "WARNING:" in codes:
            return "row-warning"
        if "INFO:" in codes:
            return "row-info"
        return ""

    with open(html_path, "w", encoding="utf-8") as f:
        f.write(f"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html_lib.escape(title)}</title>
<style>
:root{{--bg:#0d1117;--surface:#161b22;--surface2:#21262d;--border:#30363d;--text:#e6edf3;--muted:#8b949e;--err:#ff7b72;--warn:#e3b341;--info:#79c0ff}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--text);font-family:Segoe UI,system-ui,sans-serif;font-size:13px}}
header{{position:sticky;top:0;z-index:3;background:var(--surface);border-bottom:1px solid var(--border);padding:14px 18px}}
h1{{font-size:18px;margin:0 0 10px}}
.toolbar{{display:flex;gap:8px;flex-wrap:wrap;align-items:center}}
input{{flex:1;min-width:240px;background:var(--surface2);border:1px solid var(--border);border-radius:6px;color:var(--text);padding:7px 10px;font-family:Consolas,monospace}}
button,a{{background:var(--surface2);border:1px solid var(--border);color:var(--text);border-radius:6px;padding:7px 10px;text-decoration:none;cursor:pointer}}
button.active{{border-color:var(--info);color:var(--info)}}
main{{padding:16px 18px}}
.table-wrap{{overflow:auto;border:1px solid var(--border);background:var(--surface)}}
table{{border-collapse:collapse;min-width:100%;white-space:nowrap}}
th,td{{padding:6px 8px;border-bottom:1px solid var(--border);border-right:1px solid var(--border);text-align:left;vertical-align:top}}
th{{position:sticky;top:82px;background:var(--surface2);color:var(--muted);font-size:11px;text-transform:uppercase;z-index:2}}
tbody tr:hover{{background:#2a313a}}
.row-error{{background:rgba(255,123,114,.16)}}
.row-warning{{background:rgba(227,179,65,.16)}}
.row-info{{background:rgba(121,192,255,.14)}}
.codes{{font-family:Consolas,monospace;font-weight:700}}
.muted{{color:var(--muted)}}
</style>
</head>
<body>
<header>
  <h1>{html_lib.escape(title)}</h1>
  <div class="toolbar">
    <input id="q" placeholder="Satır içinde ara..." oninput="applyFilters()">
    <button class="active" data-sev="all" onclick="setSeverity('all', this)">Tümü</button>
    <button data-sev="error" onclick="setSeverity('error', this)">ERROR</button>
    <button data-sev="warning" onclick="setSeverity('warning', this)">WARNING</button>
    <button data-sev="info" onclick="setSeverity('info', this)">INFO</button>
    <button data-sev="clean" onclick="setSeverity('clean', this)">Kodsuz</button>
    <a href="{html_lib.escape(os.path.basename(csv_path))}">CSV</a>
    <span class="muted">{len(df):,} satır</span>
  </div>
</header>
<main>
<div class="table-wrap">
<table>
<thead><tr>{"".join(f"<th>{html_lib.escape(str(col))}</th>" for col in columns)}</tr></thead>
<tbody>
""")
        for _, row in df.iterrows():
            codes = str(row.get("validation_codes", ""))
            cls = row_class(codes)
            sev = "error" if "ERROR:" in codes else "warning" if "WARNING:" in codes else "info" if "INFO:" in codes else "clean"
            cells = []
            for col in columns:
                val = html_lib.escape(str(row.get(col, "")))
                cell_cls = ' class="codes"' if col == "validation_codes" else ""
                cells.append(f"<td{cell_cls}>{val}</td>")
            f.write(f'<tr class="{cls}" data-sev="{sev}">{"".join(cells)}</tr>\n')
        f.write("""</tbody>
</table>
</div>
</main>
<script>
let severity = 'all';
function setSeverity(value, btn){
  severity = value;
  document.querySelectorAll('button[data-sev]').forEach(b => b.classList.remove('active'));
  if (btn) btn.classList.add('active');
  applyFilters();
}
function applyFilters(){
  const q = document.getElementById('q').value.toLowerCase();
  document.querySelectorAll('tbody tr').forEach(row => {
    const sevOk = severity === 'all' || row.dataset.sev === severity;
    const textOk = !q || row.textContent.toLowerCase().includes(q);
    row.style.display = sevOk && textOk ? '' : 'none';
  });
}
window.addEventListener('DOMContentLoaded', () => {
  const params = new URLSearchParams(window.location.search);
  const q = params.get('q') || '';
  const sev = params.get('sev') || 'all';
  if (q) document.getElementById('q').value = q;
  const btn = document.querySelector(`button[data-sev="${sev}"]`);
  setSeverity(btn ? sev : 'all', btn || document.querySelector('button[data-sev="all"]'));
});
</script>
</body>
</html>""")
    print(f"Annotasyonlu ham veri HTML: {os.path.abspath(html_path)}")


def _duplicate_boarding_indices(df: pd.DataFrame, message: str):
    match = re.search(r"Kart '([^']+)'\s*@\s*([^(]+)\s*\(val=([^,]*), trip=([^,]*), stop=([^)]+)\)", message)
    if not match:
        return []
    card, ts, _validator, trip, stop = [part.strip() for part in match.groups()]
    mask = pd.Series(True, index=df.index)
    for cols, value in (
        (["card_id", "masked_card_id", "Masked PAN", "kart_id", "mifareId"], card),
        (["timestamp", "datetime", "time", "zaman", "saat", "boarding_time", "Sefer Zamanı"], ts),
        (["trip_id", "tripId", "sefer_id", "Yolculuk ID"], trip),
        (["stop_id", "durak_id", "stopid"], stop),
    ):
        col_mask = pd.Series(False, index=df.index)
        for col in cols:
            if col in df.columns:
                col_mask = col_mask | (df[col].astype(str).str.strip() == value)
        mask = mask & col_mask
    return df.index[mask].tolist()


def save_annotated_raw_outputs(sc_df: pd.DataFrame | None, occ_rows: list[dict], issues, reports_dir: str = "reports", service_date: str = "") -> None:
    os.makedirs(reports_dir, exist_ok=True)

    if sc_df is not None and not sc_df.empty:
        codes_by_idx: dict[int, set[str]] = {}
        trip_rules = ("TRIP", "SEFER", "OCC")
        stop_rules = ("STOP", "DURAK", "ALIGHTING")
        route_rules = ("ROUTE", "HAT")
        card_rules = ("CARD", "TAP", "BOARDING", "VALIDATOR", "RETAP")
        vehicle_rules = ("PLATE", "PLAKA", "VEHICLE")

        for issue in issues:
            if issue.group not in {RuleGroup.SMARTCARD, RuleGroup.VALIDATOR, RuleGroup.ALIGHTING}:
                continue
            if issue.severity not in {"ERROR", "WARNING"} and not issue.entity_id:
                continue
            code = _code_label(issue)
            if issue.rule_id == "P1-02_DUPLICATE_BOARDING_ROW":
                duplicate_indices = _duplicate_boarding_indices(sc_df, issue.message)
                if duplicate_indices:
                    _append_code(codes_by_idx, duplicate_indices, code)
                    continue
            if issue.row:
                row_idx = int(issue.row) - 1
                if row_idx in sc_df.index:
                    _append_code(codes_by_idx, [row_idx], code)
                    continue
            eid = str(issue.entity_id or "").strip()
            if not eid:
                continue
            rid = issue.rule_id.upper()
            if any(token in rid for token in trip_rules):
                cols = ["trip_id", "tripId", "sefer_id", "Yolculuk ID"]
            elif any(token in rid for token in stop_rules):
                cols = ["stop_id", "durak_id", "stopid", "Durak", "alighting_stop_id", "matched_stop_id"]
            elif any(token in rid for token in route_rules):
                cols = ["route_id", "hat_id", "routeid", "route_no", "Hat"]
            elif any(token in rid for token in card_rules):
                cols = ["card_id", "masked_card_id", "Masked PAN", "kart_id", "mifareId", "validator_id", "validatorNo", "plate", "plaka", "vehicle_id", "vehicle_plate"]
            elif any(token in rid for token in vehicle_rules):
                cols = ["plate", "plaka", "vehicle_id", "vehicle_plate", "Terminal", "Term. Adı"]
            else:
                cols = ["trip_id", "card_id", "stop_id", "route_id", "plate", "plaka", "vehicle_id", "vehicle_plate", "Terminal", "Term. Adı"]
            _append_code(codes_by_idx, _matching_indices(sc_df, cols, eid), code)

        annotated = sc_df.copy()
        annotated["validation_codes"] = [
            ";".join(sorted(codes_by_idx.get(int(idx), set())))
            for idx in annotated.index
        ]
        suffix = f"_{service_date}" if service_date else ""
        path = os.path.join(reports_dir, f"smartcard_raw_annotated{suffix}.csv")
        annotated.to_csv(path, index=False, encoding="utf-8-sig")
        print(f"Annotasyonlu smartcard ham veri: {os.path.abspath(path)}")
        _write_annotated_table_html(annotated, path, "Etiketli Smartcard Ham Veri")

    if occ_rows:
        occ_df = pd.DataFrame(occ_rows).fillna("")
        occ_codes: dict[int, set[str]] = {}
        for issue in issues:
            if issue.group != RuleGroup.OCCUPANCY or issue.severity not in {"ERROR", "WARNING"}:
                continue
            code = _code_label(issue)
            eid = str(issue.entity_id or "").strip()
            if eid:
                _append_code(occ_codes, _matching_indices(occ_df, ["trip_id", "route_id", "vehicle_plate"], eid), code)
        occ_df["validation_codes"] = [
            ";".join(sorted(occ_codes.get(int(idx), set())))
            for idx in occ_df.index
        ]
        suffix = f"_{service_date}" if service_date else ""
        path = os.path.join(reports_dir, f"trip_occupancy_annotated{suffix}.csv")
        occ_df.to_csv(path, index=False, encoding="utf-8-sig")
        print(f"Annotasyonlu doluluk ham veri: {os.path.abspath(path)}")
        _write_annotated_table_html(occ_df, path, "Etiketli Doluluk Ham Veri")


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
        print(f"  🚍 Araç/Plaka: {c(len(val_anomalies), C['bold'], C['orange'])} "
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
        RuleGroup.VALIDATOR: "Araç / Plaka",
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

    # Araç/plaka anomali detayları
    if val_anomalies:
        print()
        print(c("  🚍 ARAÇ / PLAKA ANOMALİLERİ", C["bold"], C["orange"]))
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
            "VAL-00_NO_VALIDATOR_COLUMN":  "Araç/Plaka Kontrol Sütunu Eksik",
            "VAL-00_NO_VEHICLE_COLUMN":    "Araç/Plaka Kontrol Sütunu Eksik",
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
                        help="Tam akıllı kart CSV/TSV/Excel — card_id/stop_id/route_id/trip_id/timestamp  ← YENİ")
    parser.add_argument("--trip-occupancy",    metavar="FILE",
                        help="Trip bazlı doluluk CSV — trip_id/route_id/max_onboard/ridership/is_gtfs_trip/trip_start_source  ← YENİ")
    parser.add_argument("--service-date",      metavar="YYYY-MM-DD",
                        help="Akıllı kart ve doluluk verisini tek servis tarihine filtrele")
    parser.add_argument("--quiet",             action="store_true")
    parser.add_argument("--no-stats",          action="store_true")
    args, unknown = parser.parse_known_args()
    if unknown:
        if args.smartcard_data and all(not item.startswith("-") for item in unknown):
            smartcard_path = " ".join([args.smartcard_data, *unknown])
            if os.path.exists(smartcard_path):
                args.smartcard_data = smartcard_path
            else:
                parser.error(f"unrecognized arguments: {' '.join(unknown)}")
        else:
            parser.error(f"unrecognized arguments: {' '.join(unknown)}")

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
            if args.service_date:
                before = len(sc_df)
                sc_df = _filter_df_by_service_date(sc_df, args.service_date, "service_date", "date", "Tarih", "timestamp", "Sefer Zamanı")
                print(f"  📅 Akıllı kart verisi {args.service_date} tarihine filtrelendi: {before:,} -> {len(sc_df):,} satır")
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
            if args.service_date:
                before = len(occ_df)
                occ_df = _filter_df_by_service_date(occ_df, args.service_date, "service_date", "date", "trip_start_time")
                print(f"  📅 Trip doluluk verisi {args.service_date} tarihine filtrelendi: {before:,} -> {len(occ_df):,} satır")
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

    if sc_rows:
        save_trip_start_time_match_report(validator._ctx, reports_dir="reports")
    save_annotated_raw_outputs(sc_df, occ_rows, report.issues, reports_dir="reports", service_date=args.service_date or "")

    # ── 3. Rapor ────────────────────────────────────────────────────────────
    builder = ReportBuilder(
        report,
        reports_dir="reports",
        metadata={
            "gtfs_path": args.path,
            "smartcard_data": args.smartcard_data or "Yok",
            "trip_occupancy": args.trip_occupancy or "Yok",
            "service_date": args.service_date or "",
        },
        ctx=validator._ctx,   # drill-down "Ham Veride Gör" özelliği için ham veri kaynağı
    )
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
 
