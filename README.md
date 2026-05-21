# GTFS + Akıllı Kart Validatörü

GTFS feed ile akıllı kart işlem verisini ortak bir kural setiyle doğrulayan Python aracı. Yapısal hatalar, ilişki tutarsızlıkları, validatör cihaz anomalileri, sefer/yön bozuklukları ve doluluk/iniş tahminleri için **76+ kural** çalıştırır.

## Kurulum

```bash
git clone <repo-url>
cd validator
pip install -r requirements.txt
```

## Kullanım

```bash
# Sadece GTFS doğrulama
python main.py path/to/gtfs.zip

# Akıllı kart verisi ile (CSV/TSV/Excel; Faz 1 kuralları için gerekli)
python main.py gtfs.zip --smartcard-data smartcard.csv

# Dosya adında boşluk varsa tırnak kullanın
python main.py gtfs.zip --smartcard-data "05.05-11.05.2026 biniş verisi.xlsx"

# HTML + JSON rapor üret
python main.py gtfs.zip \
    --smartcard-data smartcard.csv \
    --html --html-out rapor.html \
    --json --json-out rapor.json
```

## Modüller

| Dosya | Açıklama |
|---|---|
| `main.py` | CLI giriş noktası |
| `validator.py` | Orkestratör (GTFSValidator sınıfı) |
| `rules_engine.py` | Temel kural motoru (STRUCTURE, RELATIONS, QUALITY, SMARTCARD, VALIDATOR, OCCUPANCY, ALIGHTING, STATS) |
| `phase1_rules.py` | Faz 1 ek kuralları (P1-01 … P1-18) |
| `schemas.py` | GTFS şema tanımları |
| `report.py` | HTML/JSON rapor üreteçleri |
| `maps.py` | GTFSVisualizer — harita çıktıları |

## Çıkış Kodları

| Kod | Anlam |
|---|---|
| 0 | Sorun yok |
| 1 | En az bir ERROR |
| 2 | Dosya bulunamadı |

## Faz 1 Kuralları

Yeni eklenen `phase1_rules.py` modülü 18 ek kural çalıştırır: timestamp yığılması, tam-satır duplicate, bbox dışı koordinat, koord ↔ stop_id mesafe uyumsuzluğu, GPS donması, trip içi durak çeşitliliği, yön bütünlüğü, trip süresi, tripId tekrar kullanımı, stop_order bozulması, plaka format, shape_id kapsama, domain mismatch, transfer tutarsızlığı.

## Faz 2 Kuralları
Yeni eklenen `phase2_rules.py` modülü 18 ek kural çalıştırır: kart trip grubu ↔ GTFS sefer eşleşmemesi, GTFS varyantı (kısa tur / alt hat) eksikliği, dönüş yönünün gidiş olarak işaretlenmesi, sahte kısa gidiş, aynı tripId'ye birden fazla fiziksel araç atanması, aynı kartın simultane çift trip kullanımı, ardışık biniş hızlarının fiziksel sınırı aşması, aynı durakta hızlı tekrar okutma, validatörde yüksek eksik koordinat oranı, validatörde yüksek retap oranı, normal biniş yığılması, validatör işlem hacmi outlier'ı, yön düzeltme oranı yüksekliği, durak düzeltme oranı yüksekliği, donmuş GPS, araç plaka zincirinde sefer boşluğu ve aktarım günü bozukluğu. Ayrıca P2-16 (validatör risk skoru) ve P2-18 (export günü sistemik hata) önceki P2-* bulgularını birleştiren meta-kurallar olarak çalışır.