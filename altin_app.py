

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























