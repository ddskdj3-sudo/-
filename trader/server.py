"""상시 실행 모드: 60초마다 tick, 대시보드 제공. 외부 패키지 불필요."""
import hmac, json, os, threading, time, uuid
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from . import config as C

TOKEN = os.environ.get("CONTROL_TOKEN", "")


def serve(hub, host, port, every=60):
    if host not in ("127.0.0.1", "localhost") and not TOKEN:
        raise SystemExit("외부에 공개하려면 CONTROL_TOKEN 환경변수를 설정하세요(긴급 정지 버튼 보호).")
    lock, wake = threading.Lock(), threading.Event()
    cache = {"b": b"{}", "m": b"[]", "l": b"{}"}

    def refresh():
        cache["b"] = json.dumps({**hub.export("server"), "need_token": bool(TOKEN)}, ensure_ascii=False).encode()
        cache["m"] = json.dumps(hub.meetings(), ensure_ascii=False).encode()
        cache["l"] = json.dumps(hub.learn(), ensure_ascii=False).encode()

    def loop():
        while True:
            try:
                with lock:
                    hub.run("server")
                    refresh()
            except Exception as e:  # 오류는 DB에 기록됨. 다음 주기에 자동 재시도
                print(time.strftime("%Y-%m-%d %H:%M:%S"), "오류:", repr(e), flush=True)
            wake.wait(every)
            wake.clear()

    class H(SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, code, b):
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            if self.path.split("?")[0] == "/data.json":
                return self._json(200, cache["b"])
            if self.path.split("?")[0] == "/meetings.json":
                return self._json(200, cache["m"])
            if self.path.split("?")[0] == "/learn.json":
                return self._json(200, cache["l"])
            super().do_GET()

        def do_POST(self):
            # 다른 웹사이트가 버튼을 대신 누르는 것을 막는다
            if self.path != "/api/control" or self.headers.get("X-Paper-Trader") != "1":
                return self._json(403, b"{}")
            if TOKEN and not hmac.compare_digest(self.headers.get("X-Token", "").encode(), TOKEN.encode()):
                return self._json(401, b'{"error":"token"}')
            try:
                body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 1000)))
                act = body["action"]
                with lock:
                    if act in ("resume", "unlock", "close") and body.get("confirm") != "확인":     # 위험을 늘리거나 되돌릴 수 없는 명령은 한 번 더 확인
                        return self._json(409, b'{"error":"confirm"}')
                    hub.control(act, uuid.uuid4().hex, "GitHub 화면" if act == "unlock" else "대시보드")
                    try:
                        hub.run("server")
                    finally:
                        refresh()
            except (ValueError, KeyError, TypeError):
                return self._json(400, b"{}")
            except Exception as e:
                print("정지 처리 중 오류(정지 상태는 저장됨):", repr(e), flush=True)
            self._json(200, cache["b"])

    refresh()
    threading.Thread(target=loop, daemon=True).start()
    print(f"가상매매 엔진 실행 중 · http://{host}:{port}", flush=True)
    ThreadingHTTPServer((host, port), partial(H, directory=os.path.join(C.ROOT, "web"))).serve_forever()
