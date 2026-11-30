"""Pistis web interface. Run: python -m src.pistis.web.app."""

import argparse
import json
from datetime import datetime, timezone
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from string import Template
from threading import Lock
from urllib.parse import parse_qs, urlsplit

from src.pistis.infrastructure.config import settings
from src.pistis.infrastructure.ledger import LedgerError
from . import api
from .routes import PAGES
from .routes.documentation import render_readme
from .routes.flow import DIAGRAMS
from .routes.forms import did_step, step

WEB_DIR = Path(__file__).resolve().parent
HTTP_LOG_FILE = WEB_DIR / "logfile.jsonl"
HTTP_LOG_LOCK = Lock()
DIAGRAMS_DIR = settings.PROJECT_DIR / "docs" / "diagrams"
PREFIX = "/poc-pistis"
NAVIGATION = [
    ("", "Visão geral"),
    ("loan-broker", "Loan Broker"),
    ("depositante", "Depositante"),
    ("tomador", "Tomador"),
    ("emissor-de-credenciais", "Emissor de Credenciais"),
    ("documentation", "Documentação"),
]


def template(name, **values):
    return Template((WEB_DIR / "templates" / name).read_text(encoding="utf-8")).substitute(values)


def render_fields(fields, index, widget=""):
    inputs = []
    for field_index, spec in enumerate(fields):
        label, value = spec["label"], spec["value"]
        field_id = f"field-{index}-{field_index}"
        attrs = (f'id="{field_id}" name="{escape(spec["name"], quote=True)}" '
                 f'data-source="{escape(spec["source"], quote=True)}"')
        hint = spec.get("hint", "")
        if hint:
            attrs += f' aria-describedby="{field_id}-hint"'
        request_select = widget == "credential-request" and spec["name"] in ("issuer", "credential_type")
        issuer_picker = widget == "issuer-picker" and spec["name"] == "issuer"
        if spec["name"] in ("issuer", "credential_type") and not request_select and not issuer_picker:
            attrs += f' list="{field_id}-options"'
        if spec["readonly"]:
            attrs += " readonly"
        if request_select:
            control = f'<select {attrs} required><option value="">Carregando opções…</option></select>'
        elif spec["options"]:
            control = f'<select {attrs}>' + "".join(
                f'<option value="{escape(key, quote=True)}">{escape(option)}</option>' for key, option in spec["options"]
            ) + '</select>'
        else:
            input_type = escape(spec.get("input_type", "text"), quote=True)
            if input_type == "file":
                attrs += ' accept="application/json,.json"'
            if input_type == "number":
                attrs += ' min="0" step="1"'
            if spec.get("placeholder"):
                attrs += f' placeholder="{escape(spec["placeholder"], quote=True)}"'
            control = f'<input type="{input_type}" {attrs} value="{escape(value, quote=True)}" autocomplete="off">'
        if issuer_picker:
            control = ('<select data-issuer-suggestions aria-label="Selecionar emissor sugerido">'
                       '<option value="">Selecionar emissor sugerido…</option></select>' + control
                       + '<small class="field-hint">Selecione uma sugestão acima ou digite o endereço no campo.</small>')
        if spec["name"] in ("issuer", "credential_type") and not request_select and not issuer_picker:
            control += f'<datalist id="{field_id}-options"></datalist>'
        hint_html = f'<small class="field-hint" id="{field_id}-hint">{escape(hint)}</small>' if hint else ''
        inputs.append(f'<label for="{field_id}">{escape(label)}{hint_html}{control}</label>')
    return inputs


def render_page(slug):
    page = PAGES[slug]
    navigation = "".join(
        f'<a href="{PREFIX}/{path}"' + (' aria-current="page"' if path == slug else '')
        + f'>{label}</a>' for path, label in NAVIGATION
    )
    scripts = ""
    if slug == "flow":
        diagrams = []
        for index, (title, filename) in enumerate(DIAGRAMS, 1):
            source = (DIAGRAMS_DIR / filename).read_text(encoding="utf-8")
            diagrams.append(
                f'<section class="panel flow-part" aria-labelledby="flow-part-{index}" '
                'tabindex="0" aria-haspopup="dialog" aria-controls="flow-dialog" title="Abrir diagrama da etapa">'
                f'<span class="eyebrow">ETAPA / 0{index}</span>'
                f'<h2 id="flow-part-{index}">{escape(title)}</h2>'
                '<div class="flow-tools" aria-label="Zoom do diagrama">'
                '<button class="button" type="button" data-zoom="out" aria-label="Reduzir diagrama">−</button>'
                '<button class="button" type="button" data-zoom="reset" aria-label="Restaurar zoom">100%</button>'
                '<button class="button" type="button" data-zoom="in" aria-label="Ampliar diagrama">+</button>'
                '</div>'
                '<p class="flow-status" role="status">Carregando diagrama…</p>'
                '<div class="flow-viewport" tabindex="0" aria-label="Diagrama com rolagem">'
                f'<div class="flow-canvas"><pre class="mermaid">{escape(source)}</pre></div>'
                '</div></section>'
            )
        content = template(page["template"], diagrams="".join(diagrams))
        scripts = (f'<script src="{PREFIX}/static/vendor/mermaid.min.js" defer></script>'
                   f'<script src="{PREFIX}/static/flow.js" defer></script>')
    elif slug == "documentation":
        content = template(page["template"], readme=render_readme())
    elif not slug:
        cards = "".join(
            f'<a class="role-card" href="{PREFIX}/{path}">'
            f'<span class="role-number">PAPEL / 0{index}</span>'
            f'<h2>{escape(PAGES[path]["title"])}</h2>'
            f'<p>{escape(PAGES[path]["description"])}</p>'
            '<span class="enter">Explorar área &rarr;</span></a>'
            for index, (path, _) in enumerate((item for item in NAVIGATION if "steps" in PAGES[item[0]]), 1)
        )
        content = template(page["template"], cards=cards)
    else:
        tabs, forms = [], []
        steps = [did_step(slug), *page["steps"], step("Logs", "Registros das operações deste papel na interface.", [],
                 ("consult_logs", "Atualizar logs"), widget="logs")]
        for index, operation in enumerate(steps):
            title, description, fields = operation["title"], operation["description"], operation["fields"]
            tabs.append(
                f'<button type="button" role="tab" id="tab-{index}" '
                f'aria-controls="panel-{index}" aria-selected="{str(index == 0).lower()}" '
                f'tabindex="{0 if index == 0 else -1}">{escape(title)}</button>'
            )
            inputs = render_fields(fields, index, operation.get("widget", ""))
            widget = operation.get("widget", "")
            extra = '<div data-policy-editor></div>' if widget == "policy" else ''
            if widget == "logs":
                extra = '<pre data-log-content aria-live="polite">Selecione Atualizar logs.</pre>'
            button_type, action_attribute = ("button", "data-did-start") if widget == "did" else ("submit", "data-operation")
            forms.append(
                f'<section class="operation" role="tabpanel" id="panel-{index}" '
                f'aria-labelledby="tab-{index}"' + (' hidden' if index else '') + '>'
                f'<h3>{escape(title)}</h3><p>{escape(description)}</p>'
                f'<form data-role="{escape(slug, quote=True)}" data-widget="{widget}">{extra}<div class="fields">'
                + ''.join(inputs) + '</div><div class="form-footer">'
                + ''.join(f'<button type="{button_type}" class="button primary" {action_attribute}="{escape(name, quote=True)}">{escape(label)}</button>'
                          for name, label in operation["buttons"])
                + ('<button type="button" class="button" data-expand-logs>Expandir logs</button>'
                   if widget == "logs" else '')
                + '</div></form></section>'
            )
            for name, spec in operation.get("dialogs", {}).items():
                modal_fields = ''.join(render_fields(spec["fields"], "did-" + name,
                                                     "issuer-picker" if name == "consult_issuer" else ""))
                forms.append(
                    f'<template data-did-operation="{escape(name, quote=True)}" '
                    f'data-did-title="{escape(spec["title"], quote=True)}" '
                    f'data-did-description="{escape(spec["description"], quote=True)}">'
                    f'<form data-role="{escape(slug, quote=True)}" data-did-modal>'
                    f'<div class="fields">{modal_fields}</div><div class="form-footer">'
                    f'<button type="submit" class="button primary" data-operation="{escape(name, quote=True)}">'
                    'Confirmar</button></div></form></template>'
                )
        role_content = template(
            "role.html", title=escape(page["title"]), description=escape(page["description"]),
            account=escape(page["account"]), tabs="".join(tabs), forms="".join(forms),
        )
        content = template(page["template"], role_content=role_content)
    return template("base.html", title=escape(page["title"]), navigation=navigation, content=content,
                    scripts=scripts, main_class="flow-main" if slug == "flow" else "")


class PistisHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_request(self, code="-", size="-"):
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "client_ip": self.client_address[0],
            "method": getattr(self, "command", ""),
            "path": getattr(self, "path", "").split("?", 1)[0].split("#", 1)[0],
            "protocol": getattr(self, "request_version", ""),
            "status": int(code) if str(code).isdigit() else str(code),
            "size": int(size) if str(size).isdigit() else None,
        }
        with HTTP_LOG_LOCK:
            with HTTP_LOG_FILE.open("a", encoding="utf-8") as logfile:
                logfile.write(json.dumps(record, ensure_ascii=False) + "\n")
        super().log_request(code, size)

    def log_message(self, format, *args):
        super().log_message(format, *args)

    def local_request(self):
        host = self.headers.get("Host", "")
        hosts = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        if host not in hosts:
            return False
        origin = self.headers.get("Origin")
        return not origin or origin == "http://" + host

    def do_GET(self):
        if not self.local_request():
            self.send_error(403)
            return
        path = urlsplit(self.path).path
        if path == PREFIX + "/api/context":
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
            return
        if path in ("/", PREFIX):
            self.send_response(302)
            self.send_header("Location", PREFIX + "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        assets = {
            f"{PREFIX}/static/did.css": ("did.css", "text/css; charset=utf-8"),
            f"{PREFIX}/static/style.css": ("style.css", "text/css; charset=utf-8"),
            f"{PREFIX}/static/theme.css": ("theme.css", "text/css; charset=utf-8"),
            f"{PREFIX}/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
            f"{PREFIX}/static/theme.js": ("theme.js", "text/javascript; charset=utf-8"),
            f"{PREFIX}/static/flow.js": ("flow.js", "text/javascript; charset=utf-8"),
            f"{PREFIX}/static/vendor/mermaid.min.js": ("vendor/mermaid.min.js", "text/javascript; charset=utf-8"),
        }
        if path in assets:
            name, mime = assets[path]
            self.respond((WEB_DIR / "static" / name).read_bytes(), mime)
            return
        diagrams = {f"{PREFIX}/diagrams/{filename}": filename for _, filename in DIAGRAMS}
        if path in diagrams:
            self.respond((DIAGRAMS_DIR / diagrams[path]).read_bytes(), "text/plain; charset=utf-8")
            return
        if path.startswith(PREFIX + "/"):
            slug = path[len(PREFIX) + 1:].rstrip("/")
            if slug in PAGES:
                self.respond(render_page(slug).encode("utf-8"), "text/html; charset=utf-8")
                return
        self.send_error(404, "Page not found")

    def do_POST(self):
        if not self.local_request() or self.headers.get("X-Pistis-Request") != "1":
            self.close_connection = True
            self.json_response({"error": "Origem não permitida."}, 403)
            return
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            self.close_connection = True
            self.json_response({"error": "Use application/json."}, 415)
            return
        path = urlsplit(self.path).path
        parts = path.removeprefix(PREFIX + "/api/").split("/")
        if not path.startswith(PREFIX + "/api/") or len(parts) != 2:
            self.close_connection = True
            self.json_response({"error": "Operação não encontrada."}, 404)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 1048576:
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

    def json_response(self, value, status=200):
        self.respond(json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", status)

    def respond(self, body, mime, status=200):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        policy = "default-src 'self'; connect-src 'self'; object-src 'none'; form-action 'self'; frame-ancestors 'none'"
        # Mermaid styles its generated SVG inline; permit this only on the read-only flow page.
        if urlsplit(self.path).path.rstrip("/") == PREFIX + "/flow":
            policy += "; style-src 'self' 'unsafe-inline'"
        if urlsplit(self.path).path.rstrip("/") == PREFIX + "/documentation":
            policy += "; img-src 'self' https://img.shields.io"
        self.send_header("Content-Security-Policy", policy)
        self.end_headers()
        self.wfile.write(body)


def main():
    parser = argparse.ArgumentParser(description="Interface web Pistis.")
    parser.add_argument("--port", type=int, default=settings.GUI_PORT)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), PistisHandler) as server:
        print(f"Interface disponível em http://127.0.0.1:{server.server_port}{PREFIX}/", flush=True)
        print("Ctrl+C para encerrar.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
