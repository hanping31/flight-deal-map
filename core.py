"""出國神器 — 核心邏輯：設定、資料庫、城市資料、抓價、便宜判定、macOS 通知。

只用 Python 標準函式庫，不需要 pip install。
"""
import hashlib
import json
import math
import os
import random
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from datetime import time as dtime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "flights.db")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
CITIES_PATH = os.path.join(DATA_DIR, "cities_zh-TW.json")
COUNTRIES_PATH = os.path.join(DATA_DIR, "countries_zh-TW.json")

API_URL = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"
UA = "flight-deal-map/1.0"

DEFAULT_CONFIG = {
    "token": "",                 # Travelpayouts API token；留空則使用模擬資料
    "origin": "TPE",             # 出發城市（IATA 城市代碼）
    "currency": "twd",
    "window_days": 60,           # 搜尋多少天內出發的機票
    "scan_interval_hours": 3,    # 多久掃描一次
    "drop_pct": 25,              # 比過去均價低多少 % 算「特別便宜」
    "baseline_days": 30,         # 均價計算的回溯天數
    "min_history": 3,            # 至少要有幾次歷史紀錄才用均價判定
    "global_max_price": None,    # 任何目的地低於此價即通知（None = 不使用）
    "thresholds": {},            # 個別目的地門檻，例如 {"TYO": 8000}
    "notify_cooldown_days": 3,   # 同一目的地的通知冷卻天數（除非再降 5% 以上）
    "notify": True,
    # 行程規則：確保到當地玩得夠
    "min_nights": 2,             # 在當地至少幾晚（3 天 2 夜 = 2）
    "min_nights_longhaul": 5,    # 長程航線至少幾晚
    "longhaul_hours": 8,         # 單程飛行幾小時以上算長程
    "max_nights": 7,             # 最多幾晚（0 = 不限）
    "latest_arrival": "16:00",   # 去程最晚抵達當地時間（空字串 = 不限）
    "earliest_return": "12:00",  # 回程最早起飛當地時間（空字串 = 不限）
    "combine_oneway": True,      # 也用「去程單程＋回程單程」組合找行程
    # Skyscanner 不販售這些國家的航線（連結會查無結果），所以不列入
    "exclude_countries": ["RU", "BY"],
}

# Travelpayouts 繁中資料裡有些大城市名稱仍是英文，這裡補上
NAME_OVERRIDES = {
    "TYO": "東京", "OSA": "大阪", "NGO": "名古屋", "FUK": "福岡", "OKA": "沖繩",
    "SPK": "札幌", "SEL": "首爾", "PUS": "釜山", "CJU": "濟州", "HKG": "香港",
    "MFM": "澳門", "SGN": "胡志明市", "HAN": "河內", "DAD": "峴港", "MNL": "馬尼拉",
    "CEB": "宿霧", "SIN": "新加坡", "KUL": "吉隆坡", "DPS": "峇里島", "JKT": "雅加達",
    "NYC": "紐約", "LAX": "洛杉磯", "SFO": "舊金山", "SEA": "西雅圖", "YVR": "溫哥華",
    "YTO": "多倫多", "HNL": "檀香山", "SYD": "雪梨", "MEL": "墨爾本", "BNE": "布里斯本",
    "AKL": "奧克蘭", "PAR": "巴黎", "FRA": "法蘭克福", "AMS": "阿姆斯特丹", "ROM": "羅馬",
    "MIL": "米蘭", "VIE": "維也納", "PRG": "布拉格", "MUC": "慕尼黑", "BCN": "巴塞隆納",
    "MAD": "馬德里", "IST": "伊斯坦堡", "DXB": "杜拜", "CNX": "清邁", "HKT": "普吉島",
    "PEN": "檳城", "BKI": "亞庇", "PNH": "金邊", "REP": "暹粒", "KIX": "大阪",
    "SHA": "上海", "BJS": "北京", "CAN": "廣州", "HKD": "函館", "SDJ": "仙台",
    "KMJ": "熊本", "KOJ": "鹿兒島", "TAK": "高松", "OKJ": "岡山", "HIJ": "廣島",
    "GUM": "關島", "ROR": "帛琉", "ZRH": "蘇黎世", "HEL": "赫爾辛基", "DEL": "德里",
    "BOM": "孟買", "KTM": "加德滿都", "CMB": "可倫坡", "MLE": "馬爾地夫", "ULN": "烏蘭巴托",
    "RGN": "仰光", "LON": "倫敦", "BKK": "曼谷", "TPE": "臺北",
}

_lock = threading.Lock()


# ---------------------------------------------------------------- 設定 ----
def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    return cfg


def save_config(updates):
    cfg = load_config()
    for k, v in updates.items():
        if k in DEFAULT_CONFIG:
            cfg[k] = v
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    return cfg


def is_mock(cfg):
    return not (cfg.get("token") or "").strip()


# -------------------------------------------------------------- 資料庫 ----
def db():
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS scans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT, finished_at TEXT, source TEXT,
            ok INTEGER, message TEXT, count INTEGER);
        CREATE TABLE IF NOT EXISTS quotes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scan_id INTEGER, dest TEXT, price INTEGER,
            depart_date TEXT, return_date TEXT, airline TEXT,
            transfers INTEGER, link TEXT, fetched_at TEXT);
        CREATE INDEX IF NOT EXISTS idx_quotes_dest ON quotes(dest, fetched_at);
        CREATE INDEX IF NOT EXISTS idx_quotes_scan ON quotes(scan_id);
        CREATE TABLE IF NOT EXISTS alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dest TEXT, price INTEGER, baseline INTEGER, reason TEXT,
            depart_date TEXT, return_date TEXT, link TEXT, created_at TEXT);
        """
    )
    cols = {r[1] for r in conn.execute("PRAGMA table_info(quotes)")}
    for col, typ in [("depart_at", "TEXT"), ("arrive_at", "TEXT"), ("return_at", "TEXT"), ("nights", "INTEGER"),
                     ("kind", "TEXT"), ("link_back", "TEXT")]:
        if col not in cols:
            conn.execute(f"ALTER TABLE quotes ADD COLUMN {col} {typ}")
    return conn


# ------------------------------------------------------------ 城市資料 ----
_cities = None
_countries = None


def _download(url, path):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    with open(path, "wb") as f:
        f.write(data)


def cities():
    """{code: {name, country, lat, lon}}"""
    global _cities, _countries
    if _cities is not None:
        return _cities
    os.makedirs(DATA_DIR, exist_ok=True)
    try:
        if not os.path.exists(CITIES_PATH):
            _download("https://api.travelpayouts.com/data/zh-TW/cities.json", CITIES_PATH)
        if not os.path.exists(COUNTRIES_PATH):
            _download("https://api.travelpayouts.com/data/zh-TW/countries.json", COUNTRIES_PATH)
    except Exception as e:  # 沒網路時仍可運作，只是地圖上沒有座標
        print("[cities] 下載城市資料失敗：", e)
    _countries = {}
    if os.path.exists(COUNTRIES_PATH):
        with open(COUNTRIES_PATH, encoding="utf-8") as f:
            for c in json.load(f):
                _countries[c["code"]] = c.get("name") or c.get("name_translations", {}).get("en") or c["code"]
    _cities = {}
    if os.path.exists(CITIES_PATH):
        with open(CITIES_PATH, encoding="utf-8") as f:
            for c in json.load(f):
                co = c.get("coordinates") or {}
                if co.get("lat") is None:
                    continue
                name = NAME_OVERRIDES.get(c["code"]) or c.get("name") or c.get("name_translations", {}).get("en") or c["code"]
                _cities[c["code"]] = {
                    "name": name,
                    "name_en": c.get("name_translations", {}).get("en", ""),
                    "country": _countries.get(c.get("country_code"), c.get("country_code", "")),
                    "country_code": c.get("country_code", ""),
                    "lat": co["lat"], "lon": co["lon"],
                }
    return _cities


def haversine_km(a, b):
    r = 6371
    p1, p2 = math.radians(a["lat"]), math.radians(b["lat"])
    dp = p2 - p1
    dl = math.radians(b["lon"] - a["lon"])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


SKYSCANNER = "https://www.skyscanner.com.tw/transport/flights"


def _minutes(t):
    return t.hour * 60 + t.minute


def _stops_param(transfers):
    if transfers == 0:
        return "!oneStop,!twoPlusStops"   # 只看直飛
    if transfers == 1:
        return "!twoPlusStops"            # 最多轉機一次
    return None


def outbound_window(cfg, dep, arr):
    """把「最晚抵達當地時間」換算成 Skyscanner 能篩的「去程最晚起飛時間」（出發地時間，分鐘）。"""
    dep_min = _minutes(dep)
    if not cfg.get("latest_arrival") or not arr:
        return None
    hh, mm = map(int, cfg["latest_arrival"].split(":"))
    limit = arr.replace(hour=hh, minute=mm, second=0)       # 抵達當天的期限（當地時間）
    latest_dep = (limit - (arr - dep)).astimezone(dep.tzinfo)  # 扣掉飛行時間 → 出發地時間
    if latest_dep.date() != dep.date():
        return None                                         # 跨日的長程航班不限制
    return (0, max(_minutes(latest_dep), dep_min))


def skyscanner_link(cfg, orig, dest, dep, arr=None, ret=None, transfers=None):
    """產生 Skyscanner 搜尋網址，預先帶好機場、日期、直飛與出發時段篩選。

    dep/arr/ret 為含時區的 datetime；ret 為 None 時產生單程網址。
    """
    path = f"{SKYSCANNER}/{orig.lower()}/{dest.lower()}/{dep:%y%m%d}/"
    if ret is not None:
        path += f"{ret:%y%m%d}/"
    q = [("adultsv2", "1"), ("cabinclass", "economy"), ("rtn", "1" if ret is not None else "0")]
    stops = _stops_param(transfers)
    if stops:
        q.append(("stops", stops))
    out = outbound_window(cfg, dep, arr) or (0, 1439)
    windows = [f"{out[0]}-{out[1]}"]
    if ret is not None:
        back_from = 0
        if cfg.get("earliest_return"):
            hh, mm = map(int, cfg["earliest_return"].split(":"))
            back_from = min(hh * 60 + mm, _minutes(ret))
        windows.append(f"{back_from}-1439")
    if windows != ["0-1439"] and windows != ["0-1439", "0-1439"]:
        q.append(("departure-times", ",".join(windows)))
    return path + "?" + "&".join(f"{k}={v}" for k, v in q)


def return_leg_link(cfg, orig, dest, ret, transfers=None):
    """單程組合的回程網址：只篩「回程最早起飛時間」。"""
    path = f"{SKYSCANNER}/{orig.lower()}/{dest.lower()}/{ret:%y%m%d}/"
    q = [("adultsv2", "1"), ("cabinclass", "economy"), ("rtn", "0")]
    stops = _stops_param(transfers)
    if stops:
        q.append(("stops", stops))
    if cfg.get("earliest_return"):
        hh, mm = map(int, cfg["earliest_return"].split(":"))
        q.append(("departure-times", f"{min(hh * 60 + mm, _minutes(ret))}-1439"))
    return path + "?" + "&".join(f"{k}={v}" for k, v in q)


# ---------------------------------------------------------------- 抓價 ----
def _months_in_window(window_days):
    today = date.today()
    end = today + timedelta(days=window_days)
    months, d = [], today.replace(day=1)
    while d <= end:
        months.append(d.strftime("%Y-%m"))
        d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    return months


def _dt(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def check_itinerary(cfg, dep, ret, dur_to_min):
    """依行程規則檢查。dep/ret 為含時區的 datetime（ret 是回程在當地的起飛時間）。

    回傳 (ok, info)，info 含抵達時間、在當地的晚數、是否長程。
    """
    arr = (dep + timedelta(minutes=dur_to_min)).astimezone(ret.tzinfo) if dur_to_min else None
    nights = (ret.date() - (arr or dep).date()).days
    long_haul = bool(dur_to_min) and dur_to_min >= float(cfg["longhaul_hours"]) * 60
    info = {"depart_at": dep.isoformat(), "arrive_at": arr.isoformat() if arr else None,
            "return_at": ret.isoformat(), "nights": nights}
    need = int(cfg["min_nights_longhaul"] if long_haul else cfg["min_nights"])
    if nights < need:
        return False, info
    if int(cfg.get("max_nights") or 0) and nights > int(cfg["max_nights"]):
        return False, info
    if cfg.get("latest_arrival") and arr and arr.strftime("%H:%M") > cfg["latest_arrival"]:
        return False, info
    if cfg.get("earliest_return") and ret.strftime("%H:%M") < cfg["earliest_return"]:
        return False, info
    return True, info


def _api(cfg, **params):
    token = cfg["token"].strip()
    params = {"origin": cfg["origin"], "one_way": "false", "sorting": "price", "limit": 1000,
              "currency": cfg["currency"], **params, "token": token}
    url = API_URL + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "X-Access-Token": token})
    with urllib.request.urlopen(req, timeout=60) as r:
        payload = json.load(r)
    if not payload.get("success", True):
        raise RuntimeError(payload.get("error") or "API 回傳失敗")
    return payload.get("data", [])


def _pick(cfg, rows, best, seen):
    """從 API 結果中挑出每個目的地「符合行程規則」的最便宜行程。"""
    today = date.today().isoformat()
    end = (date.today() + timedelta(days=int(cfg["window_days"]))).isoformat()
    for it in rows:
        dest, price = it.get("destination"), it.get("price")
        if not dest or price is None or dest == cfg["origin"]:
            continue
        if not it.get("departure_at") or not it.get("return_at"):
            continue
        seen.add(dest)
        dep, ret = _dt(it["departure_at"]), _dt(it["return_at"])
        if not (today <= dep.date().isoformat() <= end):
            continue
        if dest in best and best[dest]["price"] <= price:
            continue
        ok, info = check_itinerary(cfg, dep, ret, it.get("duration_to"))
        if not ok:
            continue
        arr = _dt(info["arrive_at"]) if info["arrive_at"] else None
        transfers = max(it.get("transfers") or 0, it.get("return_transfers") or 0)
        best[dest] = {
            "dest": dest, "price": int(round(price)), "kind": "roundtrip",
            "depart_date": dep.date().isoformat(), "return_date": ret.date().isoformat(),
            "airline": it.get("airline") or "", "transfers": it.get("transfers"),
            "link": skyscanner_link(cfg, it.get("origin_airport") or cfg["origin"],
                                    it.get("destination_airport") or dest, dep, arr, ret, transfers),
            **info,
        }


GROUPED_URL = "https://api.travelpayouts.com/aviasales/v3/grouped_prices"


def _grouped(cfg, origin, dest, month):
    """單程票：某月份每個出發日的最便宜航班。遇到限流（HTTP 429）會等待後重試一次。"""
    token = cfg["token"].strip()
    params = {"origin": origin, "destination": dest, "departure_at": month, "group_by": "departure_at",
              "currency": cfg["currency"], "token": token}
    url = GROUPED_URL + "?" + urllib.parse.urlencode(params)
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "X-Access-Token": token})
            with urllib.request.urlopen(req, timeout=60) as r:
                payload = json.load(r)
            data = payload.get("data") or {}
            return list(data.values()) if isinstance(data, dict) else data
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt == 0:
                time.sleep(60)
                continue
            raise
        except urllib.error.URLError:
            if attempt == 0:  # 連線被拒（通常是短時間呼叫太多），等一下再試
                time.sleep(60)
                continue
            raise


def _combine(cfg, dest, outs, backs, best):
    """把去程單程與回程單程配對，找出符合行程規則且最便宜的組合。"""
    today = date.today().isoformat()
    end = (date.today() + timedelta(days=int(cfg["window_days"]))).isoformat()
    for o in outs:
        if not o.get("departure_at") or o.get("price") is None:
            continue
        dep = _dt(o["departure_at"])
        if not (today <= dep.date().isoformat() <= end):
            continue
        for b in backs:
            if not b.get("departure_at") or b.get("price") is None:
                continue
            price = o["price"] + b["price"]
            if dest in best and best[dest]["price"] <= price:
                continue
            ret = _dt(b["departure_at"])
            ok, info = check_itinerary(cfg, dep, ret, o.get("duration_to") or o.get("duration"))
            if not ok:
                continue
            airlines = o.get("airline") or ""
            if b.get("airline") and b.get("airline") != airlines:
                airlines = f"{airlines} / {b['airline']}"
            best[dest] = {
                "dest": dest, "price": int(round(price)), "kind": "combo",
                "depart_date": dep.date().isoformat(), "return_date": ret.date().isoformat(),
                "airline": airlines,
                "transfers": max(o.get("transfers") or 0, b.get("transfers") or 0),
                "link": skyscanner_link(cfg, o.get("origin_airport") or cfg["origin"],
                                        o.get("destination_airport") or dest, dep,
                                        _dt(info["arrive_at"]) if info["arrive_at"] else None,
                                        None, o.get("transfers")),
                "link_back": return_leg_link(cfg, b.get("origin_airport") or dest,
                                             b.get("destination_airport") or cfg["origin"], ret,
                                             b.get("transfers")),
                **info,
            }


def excluded(cfg, dest):
    return cities().get(dest, {}).get("country_code") in set(cfg.get("exclude_countries") or [])


def fetch_travelpayouts(cfg):
    """查詢出發地飛往所有目的地的行程，只保留符合行程規則的最便宜行程。

    1. 來回票：每個月份各查一次「每個目的地最便宜」與「全部結果」。
    2. 單程組合：對每個目的地查詢每日最便宜的去程與回程單程票，配對出符合規則的組合，
       若比來回票便宜（或根本沒有合格來回票）就採用。
    """
    months = _months_in_window(int(cfg["window_days"]))
    best, seen = {}, set()
    for month in months:
        _pick(cfg, _api(cfg, departure_at=month, unique="true"), best, seen)
        _pick(cfg, _api(cfg, departure_at=month), best, seen)
    n_roundtrip = len(best)
    if cfg.get("combine_oneway", True):
        # 回程可能落在搜尋區間之後，多查一個月
        back_months = _months_in_window(int(cfg["window_days"]) + int(cfg.get("max_nights") or 14))
        for month in months:  # 也從單程票資料中發現目的地
            try:
                for it in _api(cfg, departure_at=month, one_way="true"):
                    if it.get("destination") and it["destination"] != cfg["origin"]:
                        seen.add(it["destination"])
            except Exception as e:
                print("[scan] 單程目的地查詢失敗：", e)
        failures = 0
        for dest in sorted(seen):
            if excluded(cfg, dest):
                continue
            outs, backs = [], []
            try:
                for month in months:
                    outs += _grouped(cfg, cfg["origin"], dest, month)
                    time.sleep(0.4)
                if outs:
                    for month in back_months:
                        backs += _grouped(cfg, dest, cfg["origin"], month)
                        time.sleep(0.4)
            except Exception as e:
                failures += 1
                print(f"[scan] {dest} 單程查詢失敗：", e)
                if failures >= 5:
                    # 結果不完整會讓地圖少掉很多目的地、也會拉低均價，所以整次掃描視為失敗，保留上次結果
                    raise RuntimeError("Travelpayouts 暫時拒絕連線（可能是呼叫太頻繁），已保留上次的掃描結果")
                continue
            _combine(cfg, dest, outs, backs, best)
    best = {d: q for d, q in best.items() if not excluded(cfg, d)}
    n_combo = sum(1 for q in best.values() if q.get("kind") == "combo")
    print(f"[scan] 看到 {len(seen)} 個目的地，{len(best)} 個有符合規則的行程"
          f"（來回票可用 {n_roundtrip} 個；最終有 {n_combo} 個採用單程組合）")
    return list(best.values())


MOCK_DESTS = [
    "TYO", "OSA", "NGO", "FUK", "OKA", "SPK", "SEL", "PUS", "CJU", "HKG", "MFM", "BKK",
    "CNX", "HKT", "SGN", "HAN", "DAD", "MNL", "CEB", "SIN", "KUL", "PEN", "BKI", "DPS",
    "JKT", "PNH", "REP", "RGN", "DEL", "BOM", "KTM", "CMB", "MLE", "DXB", "IST", "LON",
    "PAR", "FRA", "AMS", "MUC", "VIE", "PRG", "ROM", "MIL", "MAD", "BCN", "ZRH", "HEL",
    "LAX", "SFO", "SEA", "NYC", "YVR", "YTO", "HNL", "GUM", "ROR", "SYD", "MEL", "BNE",
    "AKL", "ULN", "SHA", "BJS", "CAN", "HKD", "SDJ", "KMJ", "TAK", "HIJ",
]
MOCK_AIRLINES = ["CI", "BR", "JX", "IT", "MM", "TR", "VJ", "CX", "KE", "TG", "SQ", "NH", "JL"]


def fetch_mock(cfg, when=None, rng=None):
    """依距離產生擬真的價格，偶爾出現大降價，用來在沒有 API token 時測試整套流程。"""
    rng = rng or random.Random()
    cs = cities()
    origin = cs.get(cfg["origin"]) or {"lat": 25.03, "lon": 121.56}
    today = (when or datetime.now()).date()
    out = []
    for code in MOCK_DESTS:
        c = cs.get(code)
        if not c:
            continue
        km = haversine_km(origin, c)
        factor = 0.8 + (int(hashlib.md5(code.encode()).hexdigest(), 16) % 40) / 100
        base = (3200 + km * 2.2) * factor
        price = base * rng.uniform(0.9, 1.12)
        if rng.random() < 0.06:
            price = base * rng.uniform(0.5, 0.68)  # 特價！
        hours = km / 750 + 0.6 + (0 if km < 4500 else rng.choice([0, 3, 5]))
        dest_tz = timezone(timedelta(hours=round(c["lon"] / 15)))
        tpe_tz = timezone(timedelta(hours=8))
        for _ in range(20):  # 產生一個符合行程規則的行程
            day = today + timedelta(days=rng.randint(3, int(cfg["window_days"])))
            dep = datetime.combine(day, dtime(rng.choice([1, 7, 8, 10, 13, 16, 23]), rng.choice([0, 25, 50])), tpe_tz)
            arr_local = (dep + timedelta(hours=hours)).astimezone(dest_tz)
            ret_day = arr_local.date() + timedelta(days=rng.randint(2, 7))
            ret = datetime.combine(ret_day, dtime(rng.choice([9, 12, 14, 16, 18, 20]), rng.choice([0, 30])), dest_tz)
            ok, info = check_itinerary(cfg, dep, ret, int(hours * 60))
            if ok:
                break
        if not ok:
            continue
        d1, d2 = dep.date().isoformat(), ret.date().isoformat()
        out.append({
            "dest": code, "price": int(round(price / 10) * 10), "depart_date": d1, "return_date": d2,
            "airline": rng.choice(MOCK_AIRLINES), "transfers": 0 if km < 4500 else rng.choice([0, 1, 1]),
            "link": skyscanner_link(cfg, cfg["origin"], code, dep,
                                    _dt(info["arrive_at"]) if info["arrive_at"] else None, ret, 0 if km < 4500 else None),
            **info,
        })
    return out


# ------------------------------------------------------------ 便宜判定 ----
def evaluate(conn, cfg, dest, price, before_iso, exclude_scan=None):
    """回傳 (baseline, discount_pct, reasons)"""
    since = (datetime.fromisoformat(before_iso) - timedelta(days=int(cfg["baseline_days"]))).isoformat()
    rows = conn.execute(
        "SELECT MIN(price) p FROM quotes WHERE dest=? AND fetched_at>=? AND fetched_at<? "
        "AND scan_id IS NOT ? AND nights IS NOT NULL GROUP BY scan_id",
        (dest, since, before_iso, exclude_scan),
    ).fetchall()
    hist = [r["p"] for r in rows]
    baseline = round(sum(hist) / len(hist)) if len(hist) >= int(cfg["min_history"]) else None
    discount = round((1 - price / baseline) * 100) if baseline else None
    reasons = []
    if baseline and discount >= float(cfg["drop_pct"]):
        reasons.append(f"比近 {cfg['baseline_days']} 天均價 NT${baseline:,} 便宜 {discount}%")
    thr = (cfg.get("thresholds") or {}).get(dest) or cfg.get("global_max_price")
    if thr and price <= int(thr):
        reasons.append(f"低於你設定的門檻 NT${int(thr):,}")
    return baseline, discount, reasons


# ---------------------------------------------------------------- 通知 ----
def notify_mac(title, message, url=None):
    try:
        tn = subprocess.run(["which", "terminal-notifier"], capture_output=True, text=True).stdout.strip()
        if tn:
            cmd = [tn, "-title", title, "-message", message, "-sound", "Glass", "-group", "flight-deals"]
            if url:
                cmd += ["-open", url]
            subprocess.run(cmd, timeout=10)
        else:
            esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
            script = f'display notification "{esc(message)}" with title "{esc(title)}" sound name "Glass"'
            subprocess.run(["osascript", "-e", script], timeout=10)
    except Exception as e:
        print("[notify] 通知失敗：", e)


# ---------------------------------------------------------------- 掃描 ----
def _store_scan(conn, cfg, quotes, source, when):
    ts = when.isoformat(timespec="seconds")
    cur = conn.execute(
        "INSERT INTO scans(started_at, finished_at, source, ok, message, count) VALUES (?,?,?,?,?,?)",
        (ts, ts, source, 1, "", len(quotes)),
    )
    sid = cur.lastrowid
    conn.executemany(
        "INSERT INTO quotes(scan_id,dest,price,depart_date,return_date,airline,transfers,link,fetched_at,"
        "depart_at,arrive_at,return_at,nights,kind,link_back) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(sid, q["dest"], q["price"], q["depart_date"], q["return_date"], q["airline"],
          q["transfers"], q["link"], ts, q.get("depart_at"), q.get("arrive_at"), q.get("return_at"),
          q.get("nights"), q.get("kind", "roundtrip"), q.get("link_back")) for q in quotes],
    )
    return sid, ts


def seed_mock_history(conn, cfg):
    """模擬模式第一次啟動時，先補 30 天的歷史資料，讓均價判定能馬上運作。"""
    if conn.execute("SELECT COUNT(*) FROM scans").fetchone()[0]:
        return
    rng = random.Random(42)
    now = datetime.now()
    for i in range(12, 0, -1):
        when = now - timedelta(days=i * 2.5)
        quotes = [q for q in fetch_mock(cfg, when, rng)]
        for q in quotes:  # 歷史資料不含特價，讓均價穩定
            q["price"] = int(q["price"] * rng.uniform(1.0, 1.08))
        _store_scan(conn, cfg, quotes, "mock-seed", when)
    conn.commit()


def run_scan():
    """執行一次完整掃描：抓價 → 存檔 → 判定 → 通知。回傳摘要。"""
    if not _lock.acquire(blocking=False):
        return {"ok": False, "message": "已有掃描正在進行"}
    try:
        cfg = load_config()
        conn = db()
        mock = is_mock(cfg)
        now = datetime.now()
        try:
            if mock:
                seed_mock_history(conn, cfg)
                quotes = fetch_mock(cfg)
            else:
                quotes = fetch_travelpayouts(cfg)
        except Exception as e:
            ts = now.isoformat(timespec="seconds")
            conn.execute(
                "INSERT INTO scans(started_at, finished_at, source, ok, message, count) VALUES (?,?,?,?,?,?)",
                (ts, ts, "mock" if mock else "travelpayouts", 0, str(e), 0),
            )
            conn.commit()
            print("[scan] 失敗：", e)
            return {"ok": False, "message": str(e)}

        sid, ts = _store_scan(conn, cfg, quotes, "mock" if mock else "travelpayouts", now)
        cs = cities()
        new_alerts = []
        for q in quotes:
            baseline, discount, reasons = evaluate(conn, cfg, q["dest"], q["price"], ts, exclude_scan=sid)
            if not reasons:
                continue
            last = conn.execute(
                "SELECT price, created_at FROM alerts WHERE dest=? ORDER BY id DESC LIMIT 1", (q["dest"],)
            ).fetchone()
            if last:
                age = now - datetime.fromisoformat(last["created_at"])
                if age < timedelta(days=int(cfg["notify_cooldown_days"])) and q["price"] > last["price"] * 0.95:
                    continue
            conn.execute(
                "INSERT INTO alerts(dest,price,baseline,reason,depart_date,return_date,link,created_at)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (q["dest"], q["price"], baseline, "；".join(reasons), q["depart_date"],
                 q["return_date"], q["link"], ts),
            )
            name = cs.get(q["dest"], {}).get("name", q["dest"])
            new_alerts.append((name, q, reasons))
        conn.commit()

        if new_alerts and cfg.get("notify", True):
            if len(new_alerts) == 1:
                name, q, reasons = new_alerts[0]
                notify_mac(f"✈️ {name} 特價 NT${q['price']:,}",
                           f"{q['depart_date']} 出發{'（單程組合）' if q.get('kind') == 'combo' else ''}・{reasons[0]}", q["link"])
            else:
                new_alerts.sort(key=lambda a: a[1]["price"])
                body = "、".join(f"{n} NT${q['price']:,}" for n, q, _ in new_alerts[:4])
                notify_mac(f"✈️ 發現 {len(new_alerts)} 個特價目的地", body, "http://127.0.0.1:8787")
        print(f"[scan] {ts} 取得 {len(quotes)} 個目的地，新特價 {len(new_alerts)} 個")
        return {"ok": True, "count": len(quotes), "new_alerts": len(new_alerts)}
    finally:
        _lock.release()
