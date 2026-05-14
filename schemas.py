"""
schemas.py — GTFS Dosya & Kolon Şema Tanımları

Tüm dosya yapıları, zorunlu/opsiyonel kolonlar,
veri tipleri ve geçerli enum değerleri burada tanımlanır.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, Callable


# ──────────────────────────────────────────────────────────────
# Veri Tipi Tanımları
# ──────────────────────────────────────────────────────────────

class FieldType(Enum):
    TEXT         = "text"
    ID           = "id"
    INTEGER      = "integer"
    NON_NEG_INT  = "non_negative_integer"
    POSITIVE_INT = "positive_integer"
    FLOAT        = "float"
    LATITUDE     = "latitude"
    LONGITUDE    = "longitude"
    COLOR        = "color"       # 6-haneli HEX
    DATE         = "date"        # YYYYMMDD
    TIME         = "time"        # HH:MM:SS (24+ saat geçerli)
    URL          = "url"
    EMAIL        = "email"
    TIMEZONE     = "timezone"
    LANGUAGE     = "language"
    CURRENCY     = "currency"
    ENUM         = "enum"
    BOOL         = "bool"        # 0 veya 1


@dataclass
class FieldDef:
    name: str
    type: FieldType
    required: bool = True
    enum_values: Optional[set] = None        # FieldType.ENUM için
    description: str = ""
    validator: Optional[Callable] = None     # özel doğrulama fonksiyonu


# ──────────────────────────────────────────────────────────────
# Enum Değerleri
# ──────────────────────────────────────────────────────────────

ROUTE_TYPES = {0, 1, 2, 3, 4, 5, 6, 7, 11, 12}
ROUTE_TYPE_NAMES = {
    0: "Tramvay / Hafif Raylı",
    1: "Metro / Yeraltı",
    2: "Tren",
    3: "Otobüs",
    4: "Feribot",
    5: "Teleferik",
    6: "Gondol / Asma Teleferik",
    7: "Füniküler",
    11: "Troleybüs",
    12: "Monoray",
}

LOCATION_TYPES     = {"", "0", "1", "2", "3", "4"}
EXCEPTION_TYPES    = {"1", "2"}
PICKUP_DROP_OFF    = {"", "0", "1", "2", "3"}
WHEELCHAIR         = {"", "0", "1", "2"}
DIRECTION_IDS      = {"", "0", "1"}
TRANSFER_TYPES     = {"0", "1", "2", "3"}
PAYMENT_METHODS    = {"0", "1"}
BOOL_VALUES        = {"0", "1"}
EXACT_TIMES_VALUES = {"", "0", "1"}
BIKES_ALLOWED      = {"", "0", "1", "2"}
TIMEPOINT_VALUES   = {"", "0", "1"}


# ──────────────────────────────────────────────────────────────
# Dosya Şemaları
# ──────────────────────────────────────────────────────────────

AGENCY_FIELDS = [
    FieldDef("agency_id",       FieldType.ID,       required=False, description="Ajans kimliği (birden fazla ajans varsa zorunlu)"),
    FieldDef("agency_name",     FieldType.TEXT,     required=True,  description="Ajans adı"),
    FieldDef("agency_url",      FieldType.URL,      required=True,  description="Ajans web adresi"),
    FieldDef("agency_timezone", FieldType.TIMEZONE, required=True,  description="Ajans zaman dilimi"),
    FieldDef("agency_lang",     FieldType.LANGUAGE, required=False, description="Birincil dil"),
    FieldDef("agency_phone",    FieldType.TEXT,     required=False, description="İletişim telefonu"),
    FieldDef("agency_fare_url", FieldType.URL,      required=False, description="Bilet satın alma URL'si"),
    FieldDef("agency_email",    FieldType.EMAIL,    required=False, description="İletişim e-postası"),
]

STOPS_FIELDS = [
    FieldDef("stop_id",             FieldType.ID,        required=True,  description="Durak kimliği"),
    FieldDef("stop_code",           FieldType.TEXT,      required=False, description="Yolcuya görünen kısa kod"),
    FieldDef("stop_name",           FieldType.TEXT,      required=True,  description="Durak adı"),
    FieldDef("stop_desc",           FieldType.TEXT,      required=False, description="Durak açıklaması"),
    FieldDef("stop_lat",            FieldType.LATITUDE,  required=True,  description="Enlem [-90, 90]"),
    FieldDef("stop_lon",            FieldType.LONGITUDE, required=True,  description="Boylam [-180, 180]"),
    FieldDef("zone_id",             FieldType.ID,        required=False, description="Tarife bölgesi"),
    FieldDef("stop_url",            FieldType.URL,       required=False, description="Durağa özel URL"),
    FieldDef("location_type",       FieldType.ENUM,      required=False, enum_values=LOCATION_TYPES, description="Konum türü (0=Durak,1=İstasyon,2=Giriş...)"),
    FieldDef("parent_station",      FieldType.ID,        required=False, description="Bağlı istasyon stop_id"),
    FieldDef("stop_timezone",       FieldType.TIMEZONE,  required=False, description="Durağa özgü zaman dilimi"),
    FieldDef("wheelchair_boarding", FieldType.ENUM,      required=False, enum_values=WHEELCHAIR, description="Tekerlekli sandalye erişimi (0=Bilinmiyor,1=Var,2=Yok)"),
    FieldDef("level_id",            FieldType.ID,        required=False, description="Kat kimliği"),
    FieldDef("platform_code",       FieldType.TEXT,      required=False, description="Platform kodu"),
]

ROUTES_FIELDS = [
    FieldDef("route_id",         FieldType.ID,       required=True,  description="Hat kimliği"),
    FieldDef("agency_id",        FieldType.ID,       required=False, description="İşletici ajans (birden fazla ajans varsa zorunlu)"),
    FieldDef("route_short_name", FieldType.TEXT,     required=False, description="Kısa hat adı (örn. 34T)"),
    FieldDef("route_long_name",  FieldType.TEXT,     required=False, description="Uzun hat adı"),
    FieldDef("route_desc",       FieldType.TEXT,     required=False, description="Hat açıklaması"),
    FieldDef("route_type",       FieldType.ENUM,     required=True,  enum_values={str(k) for k in ROUTE_TYPES}, description="Hat türü"),
    FieldDef("route_url",        FieldType.URL,      required=False, description="Hat bilgi URL'si"),
    FieldDef("route_color",      FieldType.COLOR,    required=False, description="Hat rengi (HEX, örn. FF0000)"),
    FieldDef("route_text_color", FieldType.COLOR,    required=False, description="Hat yazı rengi (HEX)"),
    FieldDef("route_sort_order", FieldType.NON_NEG_INT, required=False, description="Görüntüleme sırası"),
]

TRIPS_FIELDS = [
    FieldDef("route_id",              FieldType.ID,   required=True,  description="Bağlı hat kimliği"),
    FieldDef("service_id",            FieldType.ID,   required=True,  description="Hizmet takvimi kimliği"),
    FieldDef("trip_id",               FieldType.ID,   required=True,  description="Sefer kimliği"),
    FieldDef("trip_headsign",         FieldType.TEXT, required=False, description="Hedef tabelası"),
    FieldDef("trip_short_name",       FieldType.TEXT, required=False, description="Kısa sefer adı"),
    FieldDef("direction_id",          FieldType.ENUM, required=False, enum_values=DIRECTION_IDS, description="Yön (0=İleri,1=Geri)"),
    FieldDef("block_id",              FieldType.ID,   required=False, description="Blok kimliği"),
    FieldDef("shape_id",              FieldType.ID,   required=False, description="Güzergah çizimi"),
    FieldDef("wheelchair_accessible", FieldType.ENUM, required=False, enum_values=WHEELCHAIR, description="Tekerlekli sandalye erişimi"),
    FieldDef("bikes_allowed",         FieldType.ENUM, required=False, enum_values=BIKES_ALLOWED, description="Bisiklet izni"),
]

STOP_TIMES_FIELDS = [
    FieldDef("trip_id",              FieldType.ID,          required=True,  description="Sefer kimliği"),
    FieldDef("arrival_time",         FieldType.TIME,        required=True,  description="Varış saati (HH:MM:SS)"),
    FieldDef("departure_time",       FieldType.TIME,        required=True,  description="Kalkış saati (HH:MM:SS)"),
    FieldDef("stop_id",              FieldType.ID,          required=True,  description="Durak kimliği"),
    FieldDef("stop_sequence",        FieldType.NON_NEG_INT, required=True,  description="Güzergah sırası"),
    FieldDef("stop_headsign",        FieldType.TEXT,        required=False, description="Bu duraktaki hedef tabela"),
    FieldDef("pickup_type",          FieldType.ENUM,        required=False, enum_values=PICKUP_DROP_OFF, description="Biniş tipi"),
    FieldDef("drop_off_type",        FieldType.ENUM,        required=False, enum_values=PICKUP_DROP_OFF, description="İniş tipi"),
    FieldDef("shape_dist_traveled",  FieldType.FLOAT,       required=False, description="Kat edilen mesafe"),
    FieldDef("timepoint",            FieldType.ENUM,        required=False, enum_values=TIMEPOINT_VALUES, description="Zaman hassasiyeti (0=Yaklaşık,1=Kesin)"),
]

CALENDAR_FIELDS = [
    FieldDef("service_id", FieldType.ID,   required=True, description="Hizmet kimliği"),
    FieldDef("monday",     FieldType.BOOL, required=True, description="Pazartesi aktif mi"),
    FieldDef("tuesday",    FieldType.BOOL, required=True, description="Salı aktif mi"),
    FieldDef("wednesday",  FieldType.BOOL, required=True, description="Çarşamba aktif mi"),
    FieldDef("thursday",   FieldType.BOOL, required=True, description="Perşembe aktif mi"),
    FieldDef("friday",     FieldType.BOOL, required=True, description="Cuma aktif mi"),
    FieldDef("saturday",   FieldType.BOOL, required=True, description="Cumartesi aktif mi"),
    FieldDef("sunday",     FieldType.BOOL, required=True, description="Pazar aktif mi"),
    FieldDef("start_date", FieldType.DATE, required=True, description="Hizmet başlangıç tarihi"),
    FieldDef("end_date",   FieldType.DATE, required=True, description="Hizmet bitiş tarihi"),
]

CALENDAR_DATES_FIELDS = [
    FieldDef("service_id",     FieldType.ID,   required=True, description="Hizmet kimliği"),
    FieldDef("date",           FieldType.DATE, required=True, description="İstisna tarihi"),
    FieldDef("exception_type", FieldType.ENUM, required=True, enum_values=EXCEPTION_TYPES, description="1=Ekle, 2=Kaldır"),
]

SHAPES_FIELDS = [
    FieldDef("shape_id",             FieldType.ID,          required=True,  description="Güzergah kimliği"),
    FieldDef("shape_pt_lat",         FieldType.LATITUDE,    required=True,  description="Nokta enlemi"),
    FieldDef("shape_pt_lon",         FieldType.LONGITUDE,   required=True,  description="Nokta boylamı"),
    FieldDef("shape_pt_sequence",    FieldType.NON_NEG_INT, required=True,  description="Sıra numarası"),
    FieldDef("shape_dist_traveled",  FieldType.FLOAT,       required=False, description="Kat edilen mesafe"),
]

FREQUENCIES_FIELDS = [
    FieldDef("trip_id",      FieldType.ID,          required=True,  description="Sefer kimliği"),
    FieldDef("start_time",   FieldType.TIME,        required=True,  description="Başlangıç saati"),
    FieldDef("end_time",     FieldType.TIME,        required=True,  description="Bitiş saati"),
    FieldDef("headway_secs", FieldType.POSITIVE_INT,required=True,  description="Sefer aralığı (saniye)"),
    FieldDef("exact_times",  FieldType.ENUM,        required=False, enum_values=EXACT_TIMES_VALUES, description="0=Sıklık bazlı, 1=Zaman bazlı"),
]

TRANSFERS_FIELDS = [
    FieldDef("from_stop_id",       FieldType.ID,          required=True,  description="Kaynak durak"),
    FieldDef("to_stop_id",         FieldType.ID,          required=True,  description="Hedef durak"),
    FieldDef("transfer_type",      FieldType.ENUM,        required=True,  enum_values=TRANSFER_TYPES, description="Transfer türü (0-3)"),
    FieldDef("min_transfer_time",  FieldType.NON_NEG_INT, required=False, description="Minimum transfer süresi (saniye)"),
]

FARE_ATTRIBUTES_FIELDS = [
    FieldDef("fare_id",          FieldType.ID,          required=True,  description="Tarife kimliği"),
    FieldDef("price",            FieldType.FLOAT,       required=True,  description="Tarife ücreti"),
    FieldDef("currency_type",    FieldType.CURRENCY,    required=True,  description="Para birimi (ISO 4217)"),
    FieldDef("payment_method",   FieldType.ENUM,        required=True,  enum_values=PAYMENT_METHODS, description="0=Araçta, 1=Önceden"),
    FieldDef("transfers",        FieldType.ENUM,        required=True,  enum_values={"", "0", "1", "2"}, description="İzin verilen aktarma sayısı"),
    FieldDef("agency_id",        FieldType.ID,          required=False, description="Ajans kimliği"),
    FieldDef("transfer_duration",FieldType.NON_NEG_INT, required=False, description="Transfer geçerlilik süresi (saniye)"),
]

FEED_INFO_FIELDS = [
    FieldDef("feed_publisher_name", FieldType.TEXT, required=True,  description="Yayıncı adı"),
    FieldDef("feed_publisher_url",  FieldType.URL,  required=True,  description="Yayıncı URL'si"),
    FieldDef("feed_lang",           FieldType.LANGUAGE, required=True, description="Feed dili"),
    FieldDef("feed_start_date",     FieldType.DATE, required=False, description="Feed geçerlilik başlangıcı"),
    FieldDef("feed_end_date",       FieldType.DATE, required=False, description="Feed geçerlilik sonu"),
    FieldDef("feed_version",        FieldType.TEXT, required=False, description="Feed sürüm etiketi"),
]


# ──────────────────────────────────────────────────────────────
# Ana Şema Kaydı
# ──────────────────────────────────────────────────────────────

@dataclass
class FileSchema:
    name: str
    fields: list[FieldDef]
    required: bool = True          # feed'de bulunması zorunlu mu
    description: str = ""

    @property
    def required_fields(self) -> list[FieldDef]:
        return [f for f in self.fields if f.required]

    @property
    def optional_fields(self) -> list[FieldDef]:
        return [f for f in self.fields if not f.required]

    def get_field(self, name: str) -> Optional[FieldDef]:
        return next((f for f in self.fields if f.name == name), None)


GTFS_SCHEMA: dict[str, FileSchema] = {
    "agency.txt":         FileSchema("agency.txt",         AGENCY_FIELDS,         required=True,  description="Toplu taşıma işleticileri"),
    "stops.txt":          FileSchema("stops.txt",           STOPS_FIELDS,          required=True,  description="Duraklar ve istasyonlar"),
    "routes.txt":         FileSchema("routes.txt",          ROUTES_FIELDS,         required=True,  description="Güzergah/hat tanımları"),
    "trips.txt":          FileSchema("trips.txt",           TRIPS_FIELDS,          required=True,  description="Sefer tanımları"),
    "stop_times.txt":     FileSchema("stop_times.txt",      STOP_TIMES_FIELDS,     required=True,  description="Sefer durak saatleri"),
    "calendar.txt":       FileSchema("calendar.txt",        CALENDAR_FIELDS,       required=False, description="Haftalık hizmet takvimi"),
    "calendar_dates.txt": FileSchema("calendar_dates.txt",  CALENDAR_DATES_FIELDS, required=False, description="Takvim istisnaları"),
    "shapes.txt":         FileSchema("shapes.txt",          SHAPES_FIELDS,         required=False, description="Güzergah geometrisi"),
    "frequencies.txt":    FileSchema("frequencies.txt",     FREQUENCIES_FIELDS,    required=False, description="Sıklık bazlı seferler"),
    "transfers.txt":      FileSchema("transfers.txt",       TRANSFERS_FIELDS,      required=False, description="Transfer noktaları"),
    "fare_attributes.txt":FileSchema("fare_attributes.txt", FARE_ATTRIBUTES_FIELDS,required=False, description="Tarife özellikleri"),
    "feed_info.txt":      FileSchema("feed_info.txt",       FEED_INFO_FIELDS,      required=False, description="Feed meta bilgisi"),
}
