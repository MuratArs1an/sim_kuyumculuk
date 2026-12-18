

from flask import Flask, jsonify, render_template
import os
import time
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from threading import Lock
import requests

app = Flask(
    __name__,
    template_folder=os.path.join(os.path.dirname(__file__), "templates"),
    static_folder=os.path.join(os.path.dirname(__file__), "static"),
)

PRICE_URL = (
    "https://prdprc.saglamoglu.app/api/v1/prices/currentmarketproductprices"
)
CACHE_SECONDS = 60
ERROR_RETRY_SECONDS = 15
TURKEY_TZ = timezone(timedelta(hours=3))
CUSTOMER_GROUP = 5

# Kaynak urun kodlari. 50'nin eski Ata oldugunu yayindan once teyit edin.
PRODUCTS = {
    "has": 1,
    "ons": 2,
    "ceyrek": 36,
    "yarim": 38,
    "teklik": 40,
    "ata": 50,
}

_CACHE = {"data": None, "ts": 0, "expires": 0, "retry": 0}
_LOCK = Lock()


def number(value):
    n = Decimal(str(value))
    if not n.is_finite() or n <= 0:
        raise ValueError("Gecersiz fiyat")
    return n


def source_timestamp(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    # Ornek API verileri Istanbul yerel saatinde, saat dilimi eki olmadan geliyor.
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=TURKEY_TZ)
    return parsed.timestamp()


def fetch_prices():
    response = requests.get(
        PRICE_URL,
        headers={"Accept": "application/json"},
        timeout=(4, 8),
    )
    response.raise_for_status()
    return response.json()


def calculate_prices(payload, now):
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("Gecersiz API yaniti")
    if "status" in payload and payload["status"] != 200:
        raise ValueError("Kaynak basarisiz yanit verdi")

    required_ids = set(PRODUCTS.values())
    selected = {}
    for item in payload["data"]:
        if not isinstance(item, dict):
            continue
        code = item.get("marketProductId")
        if item.get("customerGroupId") != CUSTOMER_GROUP or code not in required_ids:
            continue
        if code in selected:
            raise ValueError(f"Tekrar eden urun ID: {code}")

        if any(item.get(key) is not True for key in (
            "isVisible", "buyTradeStatus", "sellTradeStatus"
        )):
            raise ValueError(f"Urun isleme kapali veya gorunmez: {code}")

        # Gonderilen ornekte ve web tablosunda kucuk deger Alis sutununda.
        buy = number(item["customerBuysAt"])
        sell = number(item["customerSellsAt"])
        if sell < buy:
            raise ValueError(f"Alis satis yonu gecersiz: {code}")

        timestamp = source_timestamp(item["updatedAt"])
        if timestamp > now + 5 or now >= timestamp + CACHE_SECONDS:
            raise ValueError(f"Kaynak fiyat tarihi gecersiz veya eski: {code}")

        selected[code] = (buy, sell, timestamp)

    if set(selected) != required_ids:
        raise ValueError("Eksik urun fiyatlari")

    # En eski gecerli urunun zamani tum tablonun son kullanma siniridir.
    updated_at = min(value[2] for value in selected.values())
    expires_at = updated_at + CACHE_SECONDS
    data = []

    def add_item(name, buy, sell):
        if buy <= 0 or sell <= 0 or sell < buy:
            raise ValueError(f"Gecersiz hesaplanan fiyat: {name}")
        data.append({"urun": name, "alis": f"{buy:,.2f}", "satis": f"{sell:,.2f}"})

    has_buy, has_sell, _ = selected[PRODUCTS["has"]]
    ons_buy, ons_sell, _ = selected[PRODUCTS["ons"]]
    add_item("Ons ( $ )", ons_buy, ons_sell)
    add_item("Has Altın", has_buy, has_sell)
    add_item(
        "Gram Altın (24 Ayar)",
        has_buy * Decimal("0.995"),
        has_sell * Decimal("1.004") + 20,
    )

    # Sarrafiye fiyatlari iscilik dahil TL olarak hazir geliyor.
    # Katsayilari yeniden uygulamiyoruz.
    for key, name, buy_offset, sell_offset in (
        ("ceyrek", "E. Çeyrek", 0, 25),
        ("yarim", "E. Yarım", 0, 75),
        ("teklik", "E. Teklik", 0, 100),
        ("ata", "E. Ata Lira", -50, 100),
    ):
        buy, sell, _ = selected[PRODUCTS[key]]
        add_item(name, buy + buy_offset, sell + sell_offset)

    add_item(
        "22 Ayar Hurda Bilezik",
        has_buy * Decimal("0.912") - 3,
        has_sell * Decimal("0.912"),
    )
    return data, updated_at, expires_at


def gold_response(data, timestamp, expires):
    response = jsonify(data)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Prices-Updated-At"] = datetime.fromtimestamp(
        timestamp, tz=timezone.utc
    ).isoformat()
    response.headers["X-Prices-Expires-At"] = datetime.fromtimestamp(
        expires, tz=timezone.utc
    ).isoformat()
    return response


def error_response():
    response = jsonify({"error": "Fiyatlar geçici olarak güncellenemiyor."})
    response.headers["Cache-Control"] = "no-store"
    response.headers["Retry-After"] = str(ERROR_RETRY_SECONDS)
    return response, 503


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/contact")
def contact():
    return render_template("contact.html")


@app.route("/routes")
def routes():
    return jsonify(sorted([r.rule for r in app.url_map.iter_rules()])), 200


@app.route("/api/gold")
def gold_prices():
    with _LOCK:
        now = time.time()
        if _CACHE["data"] is not None and now < _CACHE["expires"]:
            return gold_response(_CACHE["data"], _CACHE["ts"], _CACHE["expires"])

        # Guncelligini kaybeden fiyatlar yeniden kullanilmaz.
        _CACHE.update({"data": None, "ts": 0, "expires": 0})
        if now < _CACHE["retry"]:
            return error_response()

        try:
            payload = fetch_prices()
            data, updated_at, expires_at = calculate_prices(payload, time.time())
            if time.time() >= expires_at:
                raise ValueError("Fiyat gecerlilik suresi doldu")
            _CACHE.update({
                "data": data, "ts": updated_at,
                "expires": expires_at, "retry": 0
            })
            return gold_response(data, updated_at, expires_at)
        except Exception as e:
            print("Saglamoglu API error:", repr(e), flush=True)
            _CACHE.update({
                "data": None, "ts": 0, "expires": 0,
                "retry": time.time() + ERROR_RETRY_SECONDS
            })
            return error_response()

test_urls = {
    "OZANKUR HAS": "https://ozankur.com/mainpagedataredis.php",
    "OZANKUR SARRAFIYE": "https://ozankur.com/onlinesarrafiyetlpagedataredis.php"
}

for name, url in test_urls.items():
    try:
        r = requests.get(url, timeout=7)

        print(name, "STATUS:", r.status_code, flush=True)
        print(name, "LAST-MODIFIED:",
              r.headers.get("Last-Modified"), flush=True)

    except Exception as e:
        print(name, "ERROR:", str(e), flush=True)

























