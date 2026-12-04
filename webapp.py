"""
Phone-friendly web app + captive portal.

Runs on port 80 so that, while the printer is in setup-hotspot mode, every
phone's "is there internet?" probe lands here and pops up the Wi-Fi setup
page automatically.
"""

import logging
import re
import socket

from flask import Flask, abort, jsonify, redirect, request, send_file, send_from_directory

import config
import history
import services
from downloader import database_summary, ensure_card_image, image_path
from printer import PRINT_QUEUE
from search import cache_stats, card_count, human_size, momir_pool_sizes, printings_for_name, search_card_candidates
from tokens import describe_token, preset_tokens, search_tokens, token_by_id

log = logging.getLogger(__name__)

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def create_app(svc):
    app = Flask(__name__, static_folder=None)
    app.config["JSON_SORT_KEYS"] = False

    def own_hosts():
        hosts = {
            config.HOTSPOT_ADDRESS,
            f"{config.MDNS_HOSTNAME}.local",
            config.MDNS_HOSTNAME,
            "localhost",
            "127.0.0.1",
            socket.gethostname(),
            f"{socket.gethostname()}.local",
        }
        return {h.lower() for h in hosts}

    # ------------------------------------------------------------------
    # Captive portal
    # ------------------------------------------------------------------
    @app.before_request
    def captive_portal():
        wifi = svc.wifi
        if wifi is None or not wifi.in_hotspot:
            return None
        host = (request.host or "").split(":")[0].lower()
        if host in own_hosts() or host.startswith(config.HOTSPOT_ADDRESS.rsplit(".", 1)[0] + "."):
            return None
        # A phone's connectivity check (or any other site) while the phone is
        # on the setup hotspot: send it to the setup page.
        resp = redirect(f"http://{config.HOTSPOT_ADDRESS}/setup", code=302)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.after_request
    def no_cache_api(resp):
        if request.path.startswith("/api/") and not request.path.startswith("/api/image/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    # ------------------------------------------------------------------
    # Pages
    # ------------------------------------------------------------------
    @app.get("/")
    @app.get("/setup")
    def index():
        resp = send_from_directory(config.STATIC_DIR, "index.html")
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/static/<path:filename>")
    def static_files(filename):
        return send_from_directory(config.STATIC_DIR, filename)

    @app.get("/favicon.ico")
    def favicon():
        return send_from_directory(config.STATIC_DIR, "icon-192.png")

    @app.get("/manifest.webmanifest")
    def manifest():
        resp = send_from_directory(config.STATIC_DIR, "manifest.webmanifest")
        resp.headers["Content-Type"] = "application/manifest+json"
        return resp

    # Answer connectivity probes normally when we are *not* the hotspot
    # (e.g. the device was given a DNS override on the LAN).
    @app.get("/generate_204")
    @app.get("/gen_204")
    def probe_204():
        return "", 204

    # ------------------------------------------------------------------
    # Errors
    # ------------------------------------------------------------------
    @app.errorhandler(services.ActionError)
    def action_error(e):
        return jsonify(ok=False, error=str(e)), 400

    @app.errorhandler(ValueError)
    def value_error(e):
        return jsonify(ok=False, error=str(e)), 400

    def body():
        return request.get_json(silent=True) or {}

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------
    @app.get("/api/status")
    def status():
        stats = cache_stats()
        return jsonify(
            ok=True,
            sync=svc.sync_status(),
            database=database_summary(),
            cache={
                "mode": config.CACHE_MODE,
                "images": stats["image_count"],
                "size": human_size(stats["image_size_bytes"]),
                "cards": card_count(),
            },
            printer=PRINT_QUEUE.status(),
            wifi=svc.wifi.status() if svc.wifi else None,
            max_mv=config.MOMIR_MAX_MV,
            max_copies=config.MAX_COPIES_PER_JOB,
        )

    @app.get("/api/jobs")
    def jobs():
        return jsonify(ok=True, jobs=PRINT_QUEUE.jobs())

    @app.post("/api/sync")
    def sync_now():
        svc.request_sync()
        return jsonify(ok=True)

    # ------------------------------------------------------------------
    # Momir / cards / tokens
    # ------------------------------------------------------------------
    @app.get("/api/momir/pool")
    def momir_pool():
        return jsonify(ok=True, pool=momir_pool_sizes())

    @app.post("/api/momir")
    def momir():
        card, job = services.momir(body().get("mv"))
        return jsonify(ok=True, card=card, job=job.to_dict())

    @app.get("/api/momir/history")
    def momir_history():
        return jsonify(ok=True, **history.game())

    @app.post("/api/momir/new-game")
    def momir_new_game():
        history.new_game()
        return jsonify(ok=True, **history.game())

    @app.get("/api/cards/search")
    def card_search():
        q = request.args.get("q", "").strip()
        if len(q) < 2:
            return jsonify(ok=True, results=[])
        return jsonify(ok=True, results=search_card_candidates(q, limit=20))

    @app.get("/api/cards/printings")
    def card_printings():
        return jsonify(ok=True, results=printings_for_name(request.args.get("name", "")))

    @app.post("/api/cards/print")
    def card_print():
        data = body()
        card, job = services.print_card(data.get("id"), data.get("copies", 1))
        return jsonify(ok=True, card=card, job=job.to_dict())

    @app.get("/api/tokens/search")
    def token_search():
        q = request.args.get("q", "").strip()
        if not q:
            return jsonify(ok=True, results=[])
        results = search_tokens(q, pt=request.args.get("pt"), colors=request.args.get("colors"))
        return jsonify(ok=True, results=[describe_token(t) for t in results])

    @app.get("/api/tokens/quick")
    def token_quick():
        presets = [dict(describe_token(t), label=label) for label, t in preset_tokens()]
        recent = [describe_token(t) for t in (token_by_id(i) for i in history.recent_tokens()) if t]
        return jsonify(ok=True, presets=presets, recent=recent)

    @app.post("/api/tokens/print")
    def token_print():
        data = body()
        token, job = services.print_token(data.get("id"), data.get("copies", 1))
        return jsonify(ok=True, token=describe_token(token), job=job.to_dict())

    @app.get("/api/image/<card_id>")
    def card_image(card_id):
        if not UUID_RE.match(card_id):
            abort(404)
        path = image_path(card_id)
        if path is None and request.args.get("fetch") == "1":
            fetched = ensure_card_image(card_id)
            path = image_path(card_id) if fetched else None
        if path is None:
            abort(404)
        resp = send_file(path, max_age=86400)
        return resp

    # ------------------------------------------------------------------
    # Wi-Fi
    # ------------------------------------------------------------------
    @app.get("/api/wifi")
    def wifi_status():
        return jsonify(ok=True, status=svc.wifi.status(), saved=svc.wifi.saved_networks())

    @app.get("/api/wifi/scan")
    def wifi_scan():
        rescan = request.args.get("rescan", "1") == "1"
        return jsonify(ok=True, networks=svc.wifi.scan(rescan=rescan), in_hotspot=svc.wifi.in_hotspot)

    @app.post("/api/wifi/connect")
    def wifi_connect():
        data = body()
        try:
            svc.wifi.request_connect(data.get("ssid"), data.get("password", ""), bool(data.get("hidden")))
        except RuntimeError as e:
            return jsonify(ok=False, error=str(e)), 409
        return jsonify(ok=True, in_hotspot=svc.wifi.in_hotspot)

    @app.post("/api/wifi/forget")
    def wifi_forget():
        name = body().get("name")
        if not name:
            raise ValueError("Missing network name.")
        svc.wifi.forget(name)
        return jsonify(ok=True)

    @app.post("/api/wifi/print-address")
    def wifi_print_address():
        status = svc.wifi.status()
        if status.get("state") == "hotspot":
            services.PRINT_QUEUE.submit_slip("Wi-Fi setup instructions", services.setup_slip(status))
        else:
            services.PRINT_QUEUE.submit_slip("Printer address", services.address_slip(status))
        return jsonify(ok=True)

    return app


def _port_available(host, port):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((host, port))
        return True
    except OSError:
        return False


def serve(app, host=config.WEB_HOST, port=config.WEB_PORT):
    if not _port_available(host, port):
        # Port 80 needs root or CAP_NET_BIND_SERVICE (the systemd unit grants
        # it). Fall back so a manual `python3 main.py` still works; the
        # captive-portal popup needs port 80, though.
        log.error("Can't listen on port %s; falling back to 8080 (captive portal disabled).", port)
        port = 8080
    try:
        from waitress import serve as waitress_serve
    except ImportError:
        waitress_serve = None

    if waitress_serve:
        log.info("Web app on http://%s:%s (waitress)", host, port)
        waitress_serve(app, host=host, port=port, threads=8, ident="momir")
    else:
        log.info("Web app on http://%s:%s (werkzeug)", host, port)
        app.run(host=host, port=port, threaded=True, use_reloader=False)
