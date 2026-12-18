

from flask import Flask, jsonify, render_template
import os
import time
from datetime import datetime, timezone
from decimal import Decimal
from threading import Lock
import requests

app = Flask(
    __name__,
    template_folder=os.path.join(os.path.dirname(__file__), "templates"),
    static_folder=os.path.join(os.path.dirname(__file__), "static"),
)

MAIN_URL = "https://ozankur.com/mainpagedataredis.php"
SARRAFIYE_URL = "https://ozankur.com/onlinesarrafiyetlpagedataredis.php"

CACHE_SECONDS = 60
ERROR_RETRY_SECONDS = 15

_CACHE = {"data": None, "ts": 0, "expires": 0, "retry": 0}
_LOCK = Lock()


def number(value):
    # Ozan Kur sayilari 6088.1, 9964 gibi ondalik/duz sayilar seklinde geliyor.
    if isinstance(value, bool):
        raise ValueError("Gecersiz fiyat")
    n = Decimal(str(value).strip().replace(",", "."))
    if not n.is_finite() or n <= 0:
        raise ValueError("Gecersiz fiyat")
    return n


def fetch_data(url):
    response = requests.get(
        url,
        headers={"Accept": "application/json", "Cache-Control": "no-cache"},
        timeout=(4, 7),
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        raise ValueError("Gecersiz Ozan Kur yaniti")
    return payload["data"]


def quote(item):
    buy = number(item["alis"])
    sell = number(item["satis"])
    if sell < buy:
        raise ValueError("Alis ve satis fiyatlari gecersiz")
    return buy, sell


def calculate_prices(main, sarrafiye):
    has_buy, has_sell = quote(main["ALTIN"])
    ons_buy, ons_sell = quote(main["ONS"])

    data = []

    def add_item(name, buy, sell):
        if buy <= 0 or sell <= 0 or sell < buy:
            raise ValueError(f"Gecersiz hesaplanan fiyat: {name}")
        data.append({
            "urun": name,
            "alis": f"{buy:,.2f}",
            "satis": f"{sell:,.2f}",
        })

    add_item("Ons ( $ )", ons_buy, ons_sell)
    add_item("Has Altın", has_buy, has_sell)

    add_item(
        "Gram Altın (24 Ayar)",
        has_buy * Decimal("0.995"),
        has_sell * Decimal("1.004") + 20,
    )

    # Bu veri kaynagi iscilik dahil TL fiyatlarini hazir veriyor.
    # Has ile tekrar carpmiyoruz.
    for key, name, buy_offset, sell_offset in (
        ("stl2", "E. Çeyrek", 0, 25),
        ("stl4", "E. Yarım", 0, 50),
        ("stl6", "E. Teklik", 0, 100),
        ("stl10", "E. Ata Lira", -50, 100),
    ):
        item = sarrafiye[key]
        if str(item.get("code", "")).strip() != name:
            raise ValueError(f"Beklenmeyen urun: {key}")
        buy, sell = quote(item)
        add_item(name, buy + buy_offset, sell + sell_offset)

    add_item(
        "22 Ayar Hurda Bilezik",
        has_buy * Decimal("0.912") - 3,
        has_sell * Decimal("0.912"),
    )

    return data


def gold_response(data, timestamp, expires):
    response = jsonify(data)
    response.headers["Cache-Control"] = "no-store"
    # Kaynak gercek fiyat zamanini vermiyor.
    # Bu deger son basarili veri ALMA zamanidir.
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

        # Basarisiz veya zamani dolmus eski fiyatlar gosterilmez.
        _CACHE.update({"data": None, "ts": 0, "expires": 0})
        if now < _CACHE["retry"]:
            return error_response()

        try:
            started = time.time()
            main = fetch_data(MAIN_URL)
            sarrafiye = fetch_data(SARRAFIYE_URL)
            data = calculate_prices(main, sarrafiye)
            received = time.time()

            # Iki istegin toplam gecikmesini de 60 saniyelik sureye dahil et.
            expires = started + CACHE_SECONDS
            if received >= expires:
                raise ValueError("Veri alma suresi gecerlilik suresini asti")

            _CACHE.update({
                "data": data,
                "ts": received,
                "expires": expires,
                "retry": 0,
            })
            return gold_response(data, received, expires)

        except Exception as e:
            print("Ozan Kur API error:", repr(e), flush=True)
            _CACHE.update({
                "data": None, "ts": 0, "expires": 0,
                "retry": time.time() + ERROR_RETRY_SECONDS,
            })
            return error_response()










