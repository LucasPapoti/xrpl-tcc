"""Portable Makefile commands. No node or application is started on import."""

import argparse
import json
import os
import re
from pathlib import Path
from shutil import get_terminal_size
import subprocess
import sys
from textwrap import fill

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose", "-f", str(ROOT / "docker" / "compose.yaml")]
VENV_PYTHON = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
APP_ROLES = ("loan_broker", "depositante", "tomador", "emissor_de_credenciais", "verificador")
TEST_ROLES = ("loan_broker", "depositante", "tomador", "emissor_de_credenciais", "verificador")

def make_commands():
    """Use the descriptions beside each Makefile target as the single help source."""
    source = (ROOT / "Makefile").read_text(encoding="utf-8")
    return dict(re.findall(r"^([a-z][a-z0-9-]*):[^\n]*?##[ \t]+([^\r\n]+)", source, re.MULTILINE))

def run(args, capture=False):
    return subprocess.run([str(arg) for arg in args], cwd=ROOT, check=True,
                          capture_output=capture, text=True, encoding="utf-8" if capture else None)


def require_venv():
    if not VENV_PYTHON.is_file():
        raise ValueError("Ambiente Python ausente. Execute make env primeiro.")


def setup_environment():
    if not VENV_PYTHON.is_file():
        run([sys.executable, "-m", "venv", str(ROOT / ".venv")])
    run([VENV_PYTHON, "-m", "pip", "install", "-r", ROOT / "requirements.txt"])
    target = ROOT / ".env"
    if target.exists():
        print(".env existente preservado.")
    else:
        # Exclusive creation: never overwrite seeds/configuration, even in a race.
        with target.open("xb") as stream:
            stream.write((ROOT / ".env.example").read_bytes())
        print(".env criado a partir de .env.example. Contas somente para desenvolvimento local.")
    print(f"Python da aplicação: {VENV_PYTHON}")


def configured_environment():
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    return os.environ


def runtime_files(root, environment):
    """Enumerate exact files only; refuse external paths and protected configuration."""
    root = root.resolve()

    def path(key, default):
        value = Path(environment.get(key) or default)
        return value if value.is_absolute() else root / value

    app_state = path("STATE_FILE_PATH", "data/state.json")
    test_state = path("STATE_TEST_FILE_PATH", "tests/data/state.json")
    protected = {
        (root / name).resolve() for name in (".env", ".env.example", "requirements.txt", "Makefile")
    }
    for key, default in (
        ("LOAN_BROKER_RULES_PATH", "data/rules.json"),
        ("LOAN_BROKER_TEST_RULES_PATH", "tests/data/rules.json"),
        ("VERIFICADOR_POLICY_PATH", "data/verificador/politica.json"),
        ("VERIFICADOR_TEST_POLICY_PATH", "tests/data/verificador/politica.json"),
    ):
        protected.update((path(key, default).resolve(), (root / default).resolve()))
    candidates = [app_state, test_state, app_state.parent / "pending_loan_set.json",
                  app_state.parent / "proposals.jsonl", test_state.parent / "proposals.jsonl", root / "tests/data/pending_loan_set.json",
                  root / "data/emissor_de_credenciais/pending.jsonl",
                  root / "data/http-logfile.jsonl"]
    candidates.append(root / "tests/data/emissor_de_credenciais/pending.jsonl")
    for parent, roles in ((root / "data", APP_ROLES), (root / "tests/data", TEST_ROLES)):
        for role in roles:
            kinds = ("upload", "download")
            for kind in kinds:
                directory = parent / role / kind
                if (directory.is_symlink() or directory.is_junction()
                        or not directory.resolve().is_relative_to((parent / role).resolve())):
                    raise ValueError(f"Limpeza recusada: diretório redirecionado: {directory}")
                candidates.extend(directory.glob("*.json"))
    candidates.extend((root / "ipfs/logs").glob("*.jsonl"))
    candidates.extend((root / "ipfs/downloads").glob("*.json"))
    candidates.extend(root / "data" / role / "logfile.jsonl" for role in APP_ROLES)
    candidates.extend(root / "tests/data" / role / "logfile.jsonl" for role in TEST_ROLES)
    files = set()
    for candidate in candidates:
        resolved = candidate.resolve()
        if (not resolved.is_relative_to(root) or resolved == root or resolved in protected
                or resolved.suffix not in (".json", ".jsonl")
                or candidate.is_symlink() or resolved.is_dir()):
            raise ValueError(f"Limpeza recusada: caminho externo, inválido ou protegido: {candidate}")
        files.add(resolved)
    return sorted(files)


def purge_image_id(image, config):
    result = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", image],
                            cwd=ROOT, capture_output=True, text=True)
    if result.returncode:
        # Distinguish an absent image from an unavailable daemon before any deletion.
        run(["docker", "info"], capture=True)
        return None
    image_id = result.stdout.strip()
    containers = run(["docker", "ps", "-aq", "--filter", "ancestor=" + image_id], capture=True).stdout.split()
    expected = {service.get("container_name") for service in config["services"].values()}
    for container in containers:
        name = run(["docker", "inspect", "--format", "{{.Name}}", container], capture=True).stdout.strip().lstrip("/")
        if name not in expected:
            raise ValueError(f"A imagem também é usada pelo container {name}. Purge cancelado; nenhum dado foi removido.")
    return image_id


def reset_environment(purge):
    environment = configured_environment()
    files = runtime_files(ROOT, environment)
    config = json.loads(run([*COMPOSE, "config", "--format", "json"], capture=True).stdout)
    # Check the daemon and shared image before presenting a destructive plan.
    run(["docker", "info"], capture=True)
    images = list(dict.fromkeys(service["image"] for service in config["services"].values()))
    image_ids = {image: purge_image_id(image, config) for image in images} if purge else {}
    print("ATENÇÃO: esta operação apaga o ledger e os dados do experimento.")
    print("A interface deve estar encerrada antes de continuar.")
    print("Containers e redes do projeto:", config["name"])
    print("Volumes:", ", ".join(v.get("name", key) for key, v in config.get("volumes", {}).items() if not v.get("external")))
    print("Arquivos locais (somente se existentes):")
    for filename in files:
        print(" -", filename.relative_to(ROOT))
    print("Preservados: .env, rules.json, .venv e código-fonte.")
    if purge:
        for image, image_id in image_ids.items():
            print("Imagem a remover:", image if image_id else f"{image} (já ausente)")
        print("Outras tags ou consumidores podem impedir a remoção; não será usado --force.")
    else:
        print("Imagem Docker preservada.")
    confirmation = "PURGE" if purge else "RESET"
    try:
        answer = input(f"Digite {confirmation} para confirmar: ")
    except EOFError:
        answer = ""
    if answer != confirmation:
        print("Cancelado. Nenhum dado foi removido.")
        return
    run([*COMPOSE, "down", "--volumes"])
    for filename in files:
        filename.unlink(missing_ok=True)
    print("Containers, volumes e arquivos locais do experimento removidos.")
    for image, image_id in image_ids.items():
        if image_id:
            run(["docker", "image", "rm", image])


def main():
    commands = make_commands()
    parser = argparse.ArgumentParser(description="Comandos do ambiente Pistis.")
    parser.add_argument("command", choices=commands, default="help", nargs="?")
    parser.add_argument("--port", type=int, help="Sobrescreve PISTIS_API_PORT somente em run.")
    args = parser.parse_args()
    if args.port is not None and args.command != "run":
        parser.error("--port é utilizado somente pelo comando run.")
    if args.command == "help":
        width = max(30, get_terminal_size((100, 24)).columns - 1)
        for name, description in commands.items():
            prefix = f"make {name:<8} "
            print(fill(prefix + description, width=width, subsequent_indent=" " * len(prefix),
                       break_long_words=False, break_on_hyphens=False))
            print()
        return
    if args.command in ("run", "fund", "reset", "purge"):
        require_venv()
        if Path(sys.prefix).resolve() != (ROOT / ".venv").resolve():
            run([VENV_PYTHON, Path(__file__).resolve(), *sys.argv[1:]])
            return
    if args.command == "env":
        setup_environment()
    elif args.command == "run":
        run([VENV_PYTHON, "-m", "src.pistis.web.app", *(["--port", str(args.port)] if args.port else [])])
    elif args.command == "fund":
        print("Funding: cada execução transfere novamente 10.000 XRP para cada conta.", flush=True)
        for role in ("loan_broker", "emissor_de_credenciais", "verificador", "depositante", "tomador"):
            run([VENV_PYTHON, "-m", f"tests.{role}.fund_account"])
    elif args.command in ("reset", "purge"):
        reset_environment(args.command == "purge")
    else:
        commands = {"up": ["up", "-d", "--no-build", "--wait", "--wait-timeout", "180"],
                    "stop": ["stop"], "down": ["down"], "pull": ["pull"], "status": ["ps", "--all"]}
        run([*COMPOSE, *commands[args.command]])


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        sys.exit(1)
