"""Pistis HTTP API. Run: python -m src.pistis.web.app.

The interface lives in the pistis-frontend repository and calls this API from the browser:
GET  /poc-pistis/api/context?role=<slug>
POST /poc-pistis/api/<slug>/<operation>   (JSON object with string values)
Browsers are answered only from the origins in PISTIS_CORS_ORIGINS. When PISTIS_API_TOKEN is set,
every API call also requires `Authorization: Bearer <PISTIS_API_TOKEN>`; unset, the API is open.
"""

import argparse
import hmac
import ipaddress
import json
import shutil
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock, Thread
from urllib.parse import parse_qs, urlsplit

from src.pistis.infrastructure.config import settings
from src.pistis.infrastructure.ledger import LedgerError
from src.pistis.infrastructure.peers import PEER_PREFIX, ROLE_HEADER, TOKEN_HEADER
from . import api, peer

HTTP_LOG_FILE = settings.DATA_DIR / "http-logfile.jsonl"
HTTP_LOG_LOCK = Lock()
PREFIX = "/poc-pistis"
API_PREFIX = PREFIX + "/api/"
PEER_LOCK_TIMEOUT = 20
MAX_BODY = 1048576
CORS_HEADERS = "Authorization, Content-Type, X-Pistis-Request"


class PistisHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_request(self, code="-", size="-"):
        # Behind the reverse proxy the client address is the proxy; nginx forwards the real one.
        forwarded = self.headers.get("X-Real-IP") if getattr(self, "headers", None) else None
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "client_ip": forwarded or self.client_address[0],
            "method": getattr(self, "command", ""),
            "path": getattr(self, "path", "").split("?", 1)[0].split("#", 1)[0],
            "protocol": getattr(self, "request_version", ""),
            "status": int(code) if str(code).isdigit() else str(code),
            "size": int(size) if str(size).isdigit() else None,
        }
        with HTTP_LOG_LOCK:
            HTTP_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            with HTTP_LOG_FILE.open("a", encoding="utf-8") as logfile:
                logfile.write(json.dumps(record, ensure_ascii=False) + "\n")
        super().log_request(code, size)

    # --- browser API ---------------------------------------------------------------------------

    def allowed_origin(self):
        """The Origin to echo in CORS headers, or None."""
        origin = self.headers.get("Origin")
        if origin and origin.rstrip("/").lower() in settings.CORS_ORIGINS:
            return origin
        return None

    def api_guard(self):
        """Host, Origin and token checks shared by GET and POST. Returns False after answering."""
        host = self.headers.get("Host", "").lower()
        hosts = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}", *settings.ALLOWED_HOSTS}
        if host not in hosts:
            self.close_connection = True
            self.json_response({"error": "Host não permitido."}, 403)
            return False
        # Requests without Origin (curl, scripts) pass; a browser must come from an accepted origin.
        if self.headers.get("Origin") and not self.allowed_origin():
            self.close_connection = True
            self.json_response({"error": "Origem não permitida."}, 403)
            return False
        if settings.API_TOKEN:
            scheme, _, token = self.headers.get("Authorization", "").partition(" ")
            if scheme.lower() != "bearer" or not hmac.compare_digest(token.strip().encode(), settings.API_TOKEN.encode()):
                self.json_response({"error": "Token ausente ou inválido."}, 401)
                return False
        return True

    def do_OPTIONS(self):
        if getattr(self.server, "peer", False):
            self.json_response({"error": "Método não permitido."}, 405)
            return
        origin = self.allowed_origin()
        if not origin or not urlsplit(self.path).path.startswith(API_PREFIX):
            self.close_connection = True
            self.json_response({"error": "Origem não permitida."}, 403)
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", CORS_HEADERS)
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Vary", "Origin")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if getattr(self.server, "peer", False):
            self.peer_request("GET")
            return
        path = urlsplit(self.path).path
        if path == PREFIX + "/health":
            self.json_response({"status": "ok", "role": settings.ROLE})
            return
        if path != API_PREFIX + "context":
            self.json_response({"error": "Rota não encontrada."}, 404)
            return
        if not self.api_guard():
            return
        if not api.LOCK.acquire(blocking=False):
            self.json_response({"error": "Uma operação está em andamento. Aguarde sua conclusão."}, 409)
            return
        try:
            role = parse_qs(urlsplit(self.path).query).get("role", [None])[0]
            self.json_response(api.public_context(role=role))
        except (ValueError, OSError, KeyError):
            self.json_response({"error": "Confira os arquivos locais de configuração e estado."}, 400)
        finally:
            api.LOCK.release()

    def do_POST(self):
        if getattr(self.server, "peer", False):
            self.peer_request("POST")
            return
        path = urlsplit(self.path).path
        parts = path.removeprefix(API_PREFIX).split("/")
        if not path.startswith(API_PREFIX) or len(parts) != 2:
            self.close_connection = True
            self.json_response({"error": "Operação não encontrada."}, 404)
            return
        if not self.api_guard():
            return
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            self.close_connection = True
            self.json_response({"error": "Use application/json."}, 415)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= MAX_BODY:
                raise ValueError
            values = json.loads(self.rfile.read(size))
            if not isinstance(values, dict) or any(not isinstance(v, str) for v in values.values()):
                raise ValueError
        except (ValueError, UnicodeError):
            self.close_connection = True
            self.json_response({"error": "Parâmetros inválidos."}, 400)
            return
        if not api.LOCK.acquire(blocking=False):
            self.json_response({"error": "Uma operação está em andamento. Aguarde sua conclusão."}, 409)
            return
        try:
            self.json_response({"result": api.execute(*parts, values)})
        except (ValueError, LedgerError) as exc:
            self.json_response({"error": str(exc)}, 400)
        except (OSError, KeyError, StopIteration, TypeError):
            self.json_response({"error": "Não foi possível concluir. Confira a configuração e consulte o ledger antes de repetir."}, 500)
        except Exception:
            self.json_response({"error": "Falha interna. Consulte o ledger antes de repetir a operação."}, 500)
        finally:
            api.LOCK.release()

    # --- peer API between role services ---------------------------------------------------------

    def peer_request(self, method):
        """Peer API: only on the internal peer port, from a private address, with the shared token."""
        path = urlsplit(self.path).path
        route = path.removeprefix(PEER_PREFIX + "/")
        try:
            client = ipaddress.ip_address(self.client_address[0])
            internal = client.is_private or client.is_loopback
        except ValueError:
            internal = False
        token = self.headers.get(TOKEN_HEADER, "")
        if (not internal or not settings.PEER_TOKEN or not path.startswith(PEER_PREFIX + "/")
                or not hmac.compare_digest(token.encode(), settings.PEER_TOKEN.encode())):
            self.close_connection = True
            self.json_response({"error": "Peer não autorizado."}, 403)
            return
        payload = {}
        if method == "POST":
            try:
                if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                    raise ValueError
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= MAX_BODY:
                    raise ValueError
                payload = json.loads(self.rfile.read(size))
                if not isinstance(payload, dict):
                    raise ValueError
            except (ValueError, UnicodeError):
                self.close_connection = True
                self.json_response({"error": "Mensagem inválida."}, 400)
                return
        if not api.LOCK.acquire(timeout=PEER_LOCK_TIMEOUT):
            self.json_response({"error": "O serviço está ocupado com outra operação. Tente novamente."}, 409)
            return
        try:
            self.json_response({"result": peer.execute(method, route, self.headers.get(ROLE_HEADER, ""), payload)})
        except LookupError:
            self.json_response({"error": "Rota peer não encontrada neste serviço."}, 404)
        except PermissionError as exc:
            self.json_response({"error": str(exc)}, 403)
        except (ValueError, LedgerError) as exc:
            self.json_response({"error": str(exc)}, 400)
        except Exception:
            self.json_response({"error": "Falha interna no serviço."}, 500)
        finally:
            api.LOCK.release()

    def json_response(self, value, status=200):
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        origin = None if getattr(self.server, "peer", False) else self.allowed_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.wfile.write(body)


def start_peer_server():
    """Second listener for the peer API; the compose file never publishes this port."""
    server = ThreadingHTTPServer((settings.BIND_HOST, settings.PEER_PORT), PistisHandler)
    server.peer = True
    Thread(target=server.serve_forever, daemon=True).start()
    print(f"API entre serviços em {settings.BIND_HOST}:{settings.PEER_PORT}{PEER_PREFIX}/ (papel {settings.ROLE})", flush=True)
    return server


def ensure_rules_file():
    """The Loan Broker service keeps rules.json in its volume, seeded from the versioned default."""
    default = settings.PROJECT_DIR / "data" / "rules.json"
    if not settings.RULES_FILE.exists() and default.exists():
        settings.RULES_FILE.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(default, settings.RULES_FILE)


def main():
    parser = argparse.ArgumentParser(description="API HTTP Pistis.")
    parser.add_argument("--port", type=int, default=settings.API_PORT)
    args = parser.parse_args()
    peer_server = None
    if settings.ROLE:
        if settings.ROLE == "loan_broker":
            ensure_rules_file()
        peer_server = start_peer_server()
    with ThreadingHTTPServer((settings.BIND_HOST, args.port), PistisHandler) as server:
        print(f"API disponível em http://{settings.BIND_HOST}:{server.server_port}{API_PREFIX}", flush=True)
        print("Origens CORS aceitas: " + (", ".join(settings.CORS_ORIGINS) or "nenhuma"), flush=True)
        print("Token de API: " + ("exigido" if settings.API_TOKEN else "não exigido (API aberta)"), flush=True)
        print("Ctrl+C para encerrar.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if peer_server:
                peer_server.shutdown()


if __name__ == "__main__":
    main()
