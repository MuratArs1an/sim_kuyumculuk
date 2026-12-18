

from flask import Flask, jsonify, render_template
import requests
import time
import os
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from threading import Lock

app = Flask(
    __name__,
    template_folder=os.path.join(os.path.dirname(__file__), "templates"),
    static_folder=os.path.join(os.path.dirname(__file__), "static"),
)

ALTINKAYNAK_URL = "https://static.altinkaynak.com/public/Gold"

HAREM_URL = (
    "https://canlipiyasalar.haremaltin.com/tmp/iscilik.json?dil_kodu=tr"
)

CACHE_SECONDS = 60
TURKEY_TZ = timezone(timedelta(hours=3))

_CACHE = {"ts": 0, "expires": 0, "data": None}
_LOCK = Lock()


# Altinkaynak sayi formati:
# 6.079 -> 6079
# 3.671,43 -> 3671.43
def tr_number(value):
    number = Decimal(
        str(value).strip().replace(".", "").replace(",", ".")
    )

    if not number.is_finite() or number <= 0:
        raise ValueError("Gecersiz fiyat")

    return number


# Harem katsayi formati:
# 1.6300 -> 1.63
def coefficient(value):
    number = Decimal(str(value).strip())

    if not number.is_finite() or number <= 0:
        raise ValueError("Gecersiz katsayi")

    return number


def fetch_json(url):
    response = requests.get(
        url,
        headers={
            "Accept": "application/json"
        },
        timeout=7
    )

    response.raise_for_status()
    return response.json()


def source_timestamp(item):
    dt = datetime.strptime(
        item["GuncellenmeZamani"],
        "%d.%m.%Y %H:%M:%S"
    ).replace(tzinfo=TURKEY_TZ)

    return dt.timestamp()


def gold_response(data, timestamp, expires):
    response = jsonify(data)

    response.headers["Cache-Control"] = "no-store"

    response.headers["X-Prices-Updated-At"] = (
        datetime.fromtimestamp(
            timestamp, tz=timezone.utc
        ).isoformat()
    )

    response.headers["X-Prices-Expires-At"] = (
        datetime.fromtimestamp(
            expires, tz=timezone.utc
        ).isoformat()
    )

    return response


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/contact")
def contact():
    return render_template("contact.html")


@app.route("/routes")
def routes():
    return jsonify(
        sorted([r.rule for r in app.url_map.iter_rules()])
    ), 200


@app.route("/api/gold")
def gold_prices():

    with _LOCK:

        now = time.time()

        if (
            _CACHE["data"] is not None
            and now < _CACHE["expires"]
        ):
            return gold_response(
                _CACHE["data"],
                _CACHE["ts"],
                _CACHE["expires"]
            )

        # Eski fiyatlari temizle
        _CACHE.update({"ts": 0, "expires": 0, "data": None})

        try:

            # ALTINKAYNAK
            altin_json = fetch_json(ALTINKAYNAK_URL)

            altin_data = {
                item["Kod"]: item
                for item in altin_json
            }

            has = altin_data["HH_T"]
            ons = altin_data["XAUUSD"]

            gram_alis = tr_number(has["Alis"])
            gram_satis = tr_number(has["Satis"])

            ons_alis = tr_number(ons["Alis"])
            ons_satis = tr_number(ons["Satis"])

            # HAREM
            harem_json = fetch_json(HAREM_URL)
            sar_data = harem_json["has"]

            # Kaynak fiyatlarinin yasini kontrol et
            timestamps = [
                source_timestamp(has),
                source_timestamp(ons)
            ]

            now = time.time()
            updated_at = min(timestamps)
            expires_at = updated_at + CACHE_SECONDS

            if any(ts > now + 5 for ts in timestamps):
                raise ValueError("Gecersiz kaynak zamani")

            if now >= expires_at:
                raise ValueError("Kaynak fiyatlari guncel degil")

            data = []

            def add_item(name, alis, satis):

                if alis <= 0 or satis <= 0:
                    raise ValueError("Gecersiz fiyat")

                data.append({
                    "urun": name,
                    "alis": f"{alis:,.2f}",
                    "satis": f"{satis:,.2f}"
                })

            # ONS
            add_item(
                "Ons ( $ )",
                ons_alis,
                ons_satis
            )

            # HAS ALTIN
            add_item(
                "Has Altın",
                gram_alis,
                gram_satis
            )

            # GRAM ALTIN
            add_item(
                "Gram Altın (24 Ayar)",
                gram_alis * Decimal("0.995"),
                gram_satis * Decimal("1.004") + 20
            )

            # SARRAFIYE
            def sar_item(
                key,
                name,
                satis_ek=0,
                alis_ek=0
            ):

                alis_katsayi = coefficient(
                    sar_data[key + "_alis"]
                )

                satis_katsayi = coefficient(
                    sar_data[key + "_satis"]
                )

                add_item(
                    name,
                    alis_katsayi * gram_alis + alis_ek,
                    satis_katsayi * gram_satis + satis_ek
                )

            sar_item(
                "CEYREK_ESKI",
                "E. Çeyrek",
                satis_ek=25
            )

            sar_item(
                "YARIM_ESKI",
                "E. Yarım",
                satis_ek=50
            )

            sar_item(
                "TEK_ESKI",
                "E. Teklik",
                satis_ek=100
            )

            sar_item(
                "ATA_ESKI",
                "E. Ata Lira",
                satis_ek=100,
                alis_ek=-50
            )

            # 22 AYAR HURDA
            add_item(
                "22 Ayar Hurda Bilezik",
                gram_alis * Decimal("0.912") - 3,
                gram_satis * Decimal("0.912")
            )

            _CACHE.update({
                "ts": updated_at,
                "expires": expires_at,
                "data": data
            })

            return gold_response(
                data,
                updated_at,
                expires_at
            )

        except Exception as e:

            print("Gold API error:", repr(e))

            _CACHE.update({
                "ts": 0,
                "expires": 0,
                "data": None
            })

            response = jsonify({
                "error": "Fiyatlar geçici olarak güncellenemiyor."
            })

            response.headers["Cache-Control"] = "no-store"

            return response, 503

try:
    test = requests.get(
        "https://prdprc.saglamoglu.app/api/v1/prices/currentmarketproductprices",
        timeout=10
    )
    print("SAGLAMOGLU TEST:", test.status_code, flush=True)

except Exception as e:
    print("SAGLAMOGLU TEST ERROR:", str(e), flush=True)






























