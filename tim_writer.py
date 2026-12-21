#!/usr/bin/env python3
"""TIM Writer - paikallisen OpenCode-ympäristön käynnistin."""

from __future__ import annotations

import hashlib
import os
import secrets
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

SCRIPT_VERSION = "0.1.0"
UPDATE_BRANCH = "tim-writer-dev"  # Julkaisussa vaihdetaan arvoksi "master".
GITHUB_REPOSITORY = "TIM-JYU/tim-writer"
UPDATE_FILE = "tim_writer.py"

OPENCODE_VERSION = "2.6.6"
OPENCODE_IMAGE = f"ghcr.io/anomalyco/opencode:{OPENCODE_VERSION}"
OPENCODE_PORT = 4096
CONTAINER_NAME = "tim-writer"

AGENT_INSTRUCTIONS = """# TIM Writer -ohjeet

Olet TIM-sisällöntuottaja. Käyttäjä ei välttämättä tunne TIMin merkintätapoja.

## Ennen muutoksia
- Selvitä käyttäjän tavoite ja tutki kyseinen TIM-dokumentti.
- Käytä mukana toimitettavia TIM-ohjeita ja esimerkkejä.
- Älä keksi TIM-makroja, tehtäväsyntaksia tai asetuksia. Kerro, jos et voi varmistaa syntaksia.
- Tee vain pyydetyt muutokset. Älä kirjoita koko dokumenttia uudelleen ilman pyyntöä.

## TIM-lohkot ja tunnisteet
- Säilytä kaikkien olemassa olevien lohkojen id-tunnisteet täsmälleen ennallaan.
- Uusiin lohkoihin ei lisätä id-tunnistetta. TIM luo tunnisteen, kun dokumentti käsitellään TIMissä.
- Säilytä dokumentin #-erottelurivit ja niiden rakenne.
- Älä keksi tai kopioi tunnisteita uusiin lohkoihin.

## Synkronointi ja turvallisuus
- Älä suorita tim_sync.py-skriptiä.
- Älä tee TIM-palvelimeen verkkokirjoituksia tai julkaise sisältöä.
- Älä käsittele API-avaimia tai PIN-koodeja. Käyttäjä hoitaa synkronoinnin itse.
- Älä poista dokumentteja tai liitetiedostoja ilman nimenomaista pyyntöä.
- Kerro lopuksi, mitä tiedostoja muutit ja mitä jäi epävarmaksi.
"""

OPENCODE_CONFIG = """{
  "$schema": "https://opencode.ai/config.json",
  "instructions": ["/tim-writer-docs/**/*.md"],
  "permission": {
    "edit": "allow",
    "bash": "ask",
    "external_directory": "deny"
  }
}
"""


def app_dir() -> Path:
    return Path(__file__).resolve().parent


def run_command(args: list[str], *, cwd: Path | None = None,
                check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=cwd, text=True, encoding="utf-8",
                          errors="replace", capture_output=True, check=check)


def ensure_docker() -> bool:
    if shutil.which("docker") is None:
        print("Docker-komentoa ei löydy. Asenna Docker Desktop tai Docker Engine.")
        return False
    try:
        result = run_command(["docker", "info"], check=False)
    except OSError as exc:
        print(f"Dockerin käynnistäminen epäonnistui: {exc}")
        return False
    if result.returncode:
        print("Docker ei näytä olevan käynnissä. Käynnistä Docker ja yritä uudelleen.")
        if result.stderr.strip():
            print(result.stderr.strip())
        return False
    if run_command(["docker", "compose", "version"], check=False).returncode:
        print("Docker Compose v2 ei ole käytettävissä.")
        return False
    return True


def choose_workspace() -> Path | None:
    saved = app_dir() / "data" / "workspace.txt"
    if saved.exists():
        candidate = Path(saved.read_text(encoding="utf-8").strip())
        if candidate.is_dir():
            answer = input(f"Työhakemisto on {candidate}. Käytetäänkö sitä? [K/e] ").strip().lower()
            if answer not in {"e", "ei", "n", "no"}:
                return candidate
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        selected = filedialog.askdirectory(title="Valitse TIM-ZIPistä purettu työhakemisto")
        root.destroy()
        if selected:
            return Path(selected).resolve()
    except Exception:
        pass
    typed = input("Anna TIM-työhakemiston polku: ").strip().strip('"')
    if typed:
        path = Path(typed).expanduser().resolve()
        if path.is_dir():
            return path
        print("Hakemistoa ei löydy.")
    return None


def write_if_missing(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(content, encoding="utf-8", newline="\n")


def prepare_files(workspace: Path) -> None:
    root = app_dir()
    for name in ("data", "config", "docs"):
        (root / name).mkdir(exist_ok=True)
    (root / "data" / "workspace.txt").write_text(str(workspace), encoding="utf-8")
    write_if_missing(root / "config" / "AGENTS.md", AGENT_INSTRUCTIONS)
    write_if_missing(root / "config" / "opencode.json", OPENCODE_CONFIG)
    write_if_missing(root / "docs" / "README.md",
                     "# TIM Writerin ohjeet\n\nTähän hakemistoon lisätään TIM-sisällön kirjoitusohjeet ja esimerkit.\n")

    password_file = root / "data" / "server-password.txt"
    if not password_file.exists():
        password_file.write_text(secrets.token_urlsafe(24), encoding="utf-8")
    password = password_file.read_text(encoding="utf-8").strip()
    workspace_value = workspace.as_posix().replace('"', '\\"')
    (root / ".env").write_text(
        f'TIM_WORKSPACE="{workspace_value}"\nOPENCODE_PASSWORD="{password}"\n',
        encoding="utf-8", newline="\n")

    compose_text = f'''services:
  opencode:
    image: {OPENCODE_IMAGE}
    container_name: {CONTAINER_NAME}
    command: ["serve", "--hostname", "0.0.0.0", "--port", "{OPENCODE_PORT}"]
    environment:
      OPENCODE_PASSWORD: __DOLLAR__{{OPENCODE_PASSWORD}}
    ports:
      - "127.0.0.1:{OPENCODE_PORT}:{OPENCODE_PORT}"
    working_dir: /workspace
    volumes:
      - type: bind
        source: __DOLLAR__{{TIM_WORKSPACE}}
        target: /workspace
        bind:
          create_host_path: false
      - type: bind
        source: ./config
        target: /root/.config/opencode
      - type: bind
        source: ./docs
        target: /tim-writer-docs
        read_only: true
      - opencode-data:/root/.local/share/opencode
    restart: unless-stopped

volumes:
  opencode-data:
'''
    (root / "compose.yaml").write_text(compose_text.replace("__DOLLAR__", "$"),
                                       encoding="utf-8", newline="\n")


def compose(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return run_command(["docker", "compose", "-f", str(app_dir() / "compose.yaml"), *args],
                       cwd=app_dir(), check=check)


def start() -> None:
    if not ensure_docker():
        return
    workspace = choose_workspace()
    if workspace is None:
        print("Käynnistys peruutettiin.")
        return
    prepare_files(workspace)
    print("Käynnistetään OpenCodea. Ensimmäisellä kerralla Docker lataa kuvan...")
    result = compose("up", "-d", "--pull", "always", check=False)
    if result.returncode:
        print(result.stderr.strip() or result.stdout.strip())
        return
    password = (app_dir() / "data" / "server-password.txt").read_text(encoding="utf-8").strip()
    print(f"\nTIM Writer käynnistetty: http://localhost:{OPENCODE_PORT}")
    print("Palvelimen tunnus: opencode")
    print(f"Palvelimen salasana: {password}")
    print("Salasana säilyy tiedostossa data/server-password.txt.")
    import webbrowser
    time.sleep(2)
    webbrowser.open(f"http://localhost:{OPENCODE_PORT}")


def stop() -> None:
    if not ensure_docker():
        return
    result = compose("stop", check=False)
    print(result.stdout.strip() or result.stderr.strip() or "TIM Writer pysäytetty.")


def status() -> None:
    if not ensure_docker():
        return
    result = compose("ps", check=False)
    print(result.stdout.strip() or result.stderr.strip() or "Ei käynnissä olevia kontteja.")


def check_for_update() -> None:
    """Hakee päivityksen valitusta haarasta; yksityinen repo vaatii GITHUB_TOKENin."""
    current = Path(__file__).resolve()
    url = (f"https://raw.githubusercontent.com/{GITHUB_REPOSITORY}/"
           f"{UPDATE_BRANCH}/{UPDATE_FILE}")
    request = urllib.request.Request(url, headers={"User-Agent": "TIM-Writer-Updater"})
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            remote = response.read()
    except (urllib.error.URLError, TimeoutError):
        return  # Päivityspalvelun virhe ei estä nykyisen version käyttöä.

    if hashlib.sha256(remote).digest() == hashlib.sha256(current.read_bytes()).digest():
        return
    new_file = current.with_name(current.name + ".new")
    old_file = current.with_name(current.name + ".old")
    try:
        source = remote.decode("utf-8")
        compile(source, str(new_file), "exec")
        new_file.write_bytes(remote)
        print(f"Uusi versio löytyi haarasta {UPDATE_BRANCH}.")
        answer = input("Päivitetäänkö nyt? [k/E] ").strip().lower()
        if answer not in {"k", "kyllä", "y", "yes"}:
            print(f"Päivitys on tallessa tiedostossa {new_file.name}.")
            return
        shutil.copy2(current, old_file)
        os.replace(new_file, current)
        print("Päivitys asennettu. Käynnistä TIM Writer uudelleen.")
        raise SystemExit(0)
    except (UnicodeError, SyntaxError, OSError) as exc:
        print(f"Päivitystä ei voitu asentaa: {exc}")
        if new_file.exists():
            new_file.unlink()


def main() -> None:
    check_for_update()
    while True:
        print("\nTIM Writer")
        print("1  Käynnistä / avaa TIM-työhakemisto")
        print("2  Pysäytä")
        print("3  Tila")
        print("4  Tarkista päivitys uudelleen")
        print("0  Lopeta")
        choice = input("Valinta: ").strip()
        if choice == "1":
            start()
        elif choice == "2":
            stop()
        elif choice == "3":
            status()
        elif choice == "4":
            check_for_update()
        elif choice == "0":
            break
        else:
            print("Tuntematon valinta.")


if __name__ == "__main__":
    main()
