"""Loopback-only dashboard server with an explicit SQLite refresh endpoint."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
REPORT_DIR = ROOT / "outputs" / "gallery_bi_v2"
REPORT_HTML = REPORT_DIR / "gallery_comparison_report.html"
REPORT_DATA = REPORT_DIR / "report_data.json"
REFRESH_LOCK = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    server_version = "GalleryBI/1.0"

    def send_bytes(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, status: int, data: dict) -> None:
        self.send_bytes(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path in ("/", "/index.html"):
            if not REPORT_HTML.exists():
                self.send_json(503, {"error": "گزارش هنوز ساخته نشده است."})
            else:
                self.send_bytes(200, REPORT_HTML.read_bytes(), "text/html; charset=utf-8")
        elif path == "/health":
            self.send_json(200, {"ok": True, "report_exists": REPORT_HTML.exists()})
        else:
            self.send_json(404, {"error": "یافت نشد."})

    def do_POST(self) -> None:
        if urlsplit(self.path).path != "/api/refresh":
            self.send_json(404, {"error": "یافت نشد."})
            return
        origin = self.headers.get("Origin")
        expected = f"http://127.0.0.1:{self.server.server_port}"
        if self.headers.get("X-Gallery-BI") != "refresh" or (origin and origin != expected):
            self.send_json(403, {"error": "درخواست به‌روزرسانی مجاز نیست."})
            return
        if not REFRESH_LOCK.acquire(blocking=False):
            self.send_json(409, {"error": "یک به‌روزرسانی دیگر در حال اجراست."})
            return
        try:
            before = json.loads(REPORT_DATA.read_text(encoding="utf-8")) if REPORT_DATA.exists() else {}
            result = subprocess.run([sys.executable, str(SCRIPT_DIR / "build_gallery_bi_report.py")],
                                    cwd=ROOT, capture_output=True, text=True, timeout=120)
            if result.returncode:
                self.send_json(500, {"error": (result.stderr or result.stdout or "خطا در ساخت گزارش")[-1200:]})
                return
            audit = subprocess.run([sys.executable, str(ROOT / "scripts" / "persist_weight_evidence.py")],
                                   cwd=ROOT, capture_output=True, text=True, timeout=120)
            if audit.returncode:
                self.send_json(500, {"error": (audit.stderr or audit.stdout or "خطا در ثبت ممیزی وزن")[-1200:]})
                return
            after = json.loads(REPORT_DATA.read_text(encoding="utf-8"))
            before.pop("generated_at_tehran", None)
            comparison = {key: value for key, value in after.items() if key != "generated_at_tehran"}
            self.send_json(200, {"ok": True, "changed": before != comparison, "data": after})
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            self.send_json(500, {"error": str(error)})
        finally:
            REFRESH_LOCK.release()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if not REPORT_HTML.exists():
        subprocess.run([sys.executable, str(SCRIPT_DIR / "build_gallery_bi_report.py")], cwd=ROOT, check=True)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Gallery BI: http://127.0.0.1:{args.port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
