"""出國神器 — 常駐服務：定時掃描機票 + 提供世界地圖網頁 (http://127.0.0.1:8787)。

執行：python3 server.py
"""
import json
import os
import threading
import time
from datetime import datetime, timedelta
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import core

HOST, PORT = "127.0.0.1", 8787
STATIC_DIR = os.path.join(core.BASE_DIR, "static")
state = {"next_scan_at": None, "scanning": False}


def scheduler():
    while True:
        cfg = core.load_config()
        conn = core.db()
        last = conn.execute("SELECT started_at FROM scans WHERE source!='mock-seed' ORDER BY id DESC LIMIT 1").fetchone()
        conn.close()
        interval = timedelta(hours=float(cfg["scan_interval_hours"]))
        due = datetime.fromisoformat(last["started_at"]) + interval if last else datetime.now()
        state["next_scan_at"] = due.isoformat(timespec="seconds")
        if datetime.now() >= due:
            trigger_scan()
        time.sleep(30)


def trigger_scan():
    state["scanning"] = True
    try:
        return core.run_scan()
    finally:
        state["scanning"] = False


def build_state():
    cfg = core.load_config()
    conn = core.db()
    cs = core.cities()
    last = conn.execute("SELECT * FROM scans WHERE source!='mock-seed' ORDER BY id DESC LIMIT 1").fetchone()
    last_ok = conn.execute("SELECT * FROM scans WHERE ok=1 ORDER BY id DESC LIMIT 1").fetchone()
    dests = []
    if last_ok:
        rows = conn.execute("SELECT * FROM quotes WHERE scan_id=?", (last_ok["id"],)).fetchall()
        for r in rows:
            if core.excluded(cfg, r["dest"]):
                continue
            baseline, discount, reasons = core.evaluate(conn, cfg, r["dest"], r["price"], r["fetched_at"], r["scan_id"])
            c = cs.get(r["dest"], {})
            dests.append({
                "code": r["dest"], "name": c.get("name", r["dest"]), "name_en": c.get("name_en", ""),
                "country": c.get("country", ""), "lat": c.get("lat"), "lon": c.get("lon"),
                "price": r["price"], "baseline": baseline, "discount": discount,
                "is_deal": bool(reasons), "reasons": reasons,
                "depart_date": r["depart_date"], "return_date": r["return_date"],
                "airline": r["airline"], "transfers": r["transfers"], "link": r["link"],
                "depart_at": r["depart_at"], "arrive_at": r["arrive_at"], "return_at": r["return_at"],
                "nights": r["nights"], "kind": r["kind"] or "roundtrip", "link_back": r["link_back"],
            })
    dests.sort(key=lambda d: d["price"])
    alerts = [dict(a) for a in conn.execute("SELECT * FROM alerts ORDER BY id DESC LIMIT 50").fetchall()
              if not core.excluded(cfg, a["dest"])]
    for a in alerts:
        a["name"] = cs.get(a["dest"], {}).get("name", a["dest"])
    conn.close()
    origin = cs.get(cfg["origin"], {"lat": 25.03, "lon": 121.56, "name": cfg["origin"]})
    public_cfg = {k: v for k, v in cfg.items() if k != "token"}
    public_cfg["token_set"] = not core.is_mock(cfg)
    return {
        "mock": core.is_mock(cfg),
        "config": public_cfg,
        "origin": {"code": cfg["origin"], **origin},
        "last_scan": dict(last) if last else None,
        "data_time": last_ok["started_at"] if last_ok else None,
        "next_scan_at": (datetime.fromisoformat(last["started_at"]) + timedelta(hours=float(cfg["scan_interval_hours"])))
        .isoformat(timespec="seconds") if last else state["next_scan_at"],
        "scanning": state["scanning"],
        "destinations": dests,
        "alerts": alerts,
    }


def history(dest):
    conn = core.db()
    rows = conn.execute(
        "SELECT fetched_at t, MIN(price) p FROM quotes WHERE dest=? AND fetched_at>=? AND nights IS NOT NULL "
        "GROUP BY scan_id ORDER BY fetched_at",
        (dest, (datetime.now() - timedelta(days=60)).isoformat()),
    ).fetchall()
    conn.close()
    return [{"t": r["t"], "p": r["p"]} for r in rows]


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=STATIC_DIR, **kw)

    def log_message(self, *a):
        pass

    def end_headers(self):
        # 網頁檔案每次都重新驗證，避免瀏覽器用到舊版程式
        if not self.path.startswith("/api/"):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/api/state":
            return self._json(build_state())
        if u.path == "/api/history":
            return self._json(history(parse_qs(u.query).get("dest", [""])[0]))
        return super().do_GET()

    def do_POST(self):
        u = urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if u.path == "/api/scan":
            if state["scanning"]:
                return self._json({"ok": False, "message": "掃描進行中"})
            threading.Thread(target=trigger_scan, daemon=True).start()
            return self._json({"ok": True})
        if u.path == "/api/config":
            if "token" in body and body["token"] is None:
                body.pop("token")
            core.save_config(body)
            return self._json({"ok": True})
        if u.path == "/api/test-notify":
            core.notify_mac("✈️ 出國神器", "通知測試成功！發現特價時會這樣提醒你。")
            return self._json({"ok": True})
        self._json({"error": "not found"}, 404)


def main():
    core.cities()  # 預先載入（首次會下載城市資料）
    threading.Thread(target=scheduler, daemon=True).start()
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"出國神器已啟動：http://{HOST}:{PORT}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
