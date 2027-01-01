#!/usr/bin/env python3
"""Build a local static, bilingual product documentation preview. No deploy."""
import argparse
import json
import html
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
PAGES = {
    "README.md": ("de", "Übersicht", "Home", "index.html"),
    "docs/README.en.md": ("en", "Home", "Übersicht", "docs/README.en.html"),
    "docs/forge-user-guide-de.md": ("de", "Installation & Bedienung", "Setup & usage", "docs/forge-user-guide-de.html"),
    "docs/forge-user-guide-en.md": ("en", "Setup & usage", "Installation & Bedienung", "docs/forge-user-guide-en.html"),
    "docs/remote-access-de.md": ("de", "Fernzugriff", "Remote access", "docs/remote-access-de.html"),
    "docs/remote-access-en.md": ("en", "Remote access", "Fernzugriff", "docs/remote-access-en.html"),
    "docs/clients/chatgpt.md": ("de", "ChatGPT", "ChatGPT", "docs/clients/chatgpt.html"),
    "docs/clients/chatgpt-en.md": ("en", "ChatGPT", "ChatGPT", "docs/clients/chatgpt-en.html"),
    "docs/clients/claude.md": ("de", "Claude", "Claude", "docs/clients/claude.html"),
    "docs/clients/claude-en.md": ("en", "Claude", "Claude", "docs/clients/claude-en.html"),
    "docs/connections-de.md": ("de", "Verbindungen", "Connections", "docs/connections-de.html"),
    "docs/connections-en.md": ("en", "Connections", "Verbindungen", "docs/connections-en.html"),
    "SECURITY.md": ("de", "Sicherheit", "Security", "SECURITY.html"),
    "docs/security-en.md": ("en", "Security", "Sicherheit", "docs/security-en.html"),
    "docs/api.md": ("de", "Schnittstellen", "Interface reference", "docs/api.html"),
    "docs/api-en.md": ("en", "Interface reference", "Schnittstellen", "docs/api-en.html"),
    "docs/host-extension.md": ("de", "Optionale Funktionen", "Optional features", "docs/host-extension.html"),
    "docs/host-extension-en.md": ("en", "Optional features", "Optionale Funktionen", "docs/host-extension-en.html"),
}
EXTRAS = ("docs/clients/index.md", "docs/clients/index-en.md", "docs/platform-acceptance.md",
          "docs/installation.md", "docs/betrieb.md", "docs/security-tests.md", "CHANGELOG.md", "CONTRIBUTING.md")
BASE = "https://bigdeath.github.io/ha-mcp-forge/"
def absolute(out):
    return BASE + ("" if out == "index.html" else out)

PAGES.update({
    "docs/clients/index.md": ("de", "KI-Assistenten", "AI assistants", "docs/clients/index.html"),
    "docs/clients/index-en.md": ("en", "AI assistants", "KI-Assistenten", "docs/clients/index-en.html"),
    "docs/platform-acceptance.md": ("de", "Kompatibilität", "Compatibility", "docs/platform-acceptance.html"),
    "docs/site/compatibility-en.md": ("en", "Compatibility", "Kompatibilität", "docs/site/compatibility-en.html"),
    "CHANGELOG.md": ("de", "Versionshinweise", "Release notes", "CHANGELOG.html"),
    "docs/site/changes-en.md": ("en", "Release notes", "Versionshinweise", "docs/site/changes-en.html"),
    "docs/security-tests.md": ("de", "Sicherheitsprüfungen", "", "docs/security-tests.html"),
    "CONTRIBUTING.md": ("de", "Mitwirken", "", "CONTRIBUTING.html"),
    "docs/installation.md": ("de", "Installation", "", "docs/installation.html"),
    "docs/betrieb.md": ("de", "Verwaltung", "", "docs/betrieb.html"),
})
EXTRAS += ("docs/site/compatibility-en.md", "docs/site/changes-en.md")
DESCRIPTIONS = {
    ('Übersicht', 'de'): 'Verbinde Home Assistant mit deiner KI. Erstelle Automationen, finde Fehler und bestimme für jeden Zugang, was die KI lesen oder ändern darf.',
    ('Home', 'en'): 'Connect Home Assistant to your AI assistant. Create automations, diagnose problems and choose what each assistant can read or change.',
    ('Installation & Bedienung', 'de'): 'Installiere HA MCP Forge über Marketplace oder HACS, richte deinen ersten KI-Zugang ein und prüfe die Berechtigungen.',
    ('Setup & usage', 'en'): 'Install HA MCP Forge with Marketplace or HACS, connect your first AI assistant and review its permissions.',
    ('Fernzugriff', 'de'): 'Wähle die passende HTTPS-Adresse und richte einen Fernzugriff ein, der die Home-Assistant-Oberfläche privat lässt.',
    ('Remote access', 'en'): 'Choose an HTTPS address and set up remote access to HA MCP Forge while keeping the Home Assistant interface private.',
    ('ChatGPT', 'de'): 'Verbinde ChatGPT über HTTPS mit HA MCP Forge und wähle in den erweiterten OAuth-Einstellungen die dynamische Clientregistrierung.',
    ('ChatGPT', 'en'): 'Connect ChatGPT to HA MCP Forge over HTTPS and choose Dynamic Client Registration in the advanced OAuth settings.',
    ('Claude', 'de'): 'Prüfe die Voraussetzungen für Claude und richte die Verbindung über HTTPS und OAuth ein. Der vollständige Ablauf ist noch nicht bestätigt.',
    ('Claude', 'en'): 'Check the requirements for Claude and set up HTTPS and OAuth. A full sign-in with Claude has yet to be verified.',
    ('Verbindungen', 'de'): 'Finde die passende Adresse für eine KI auf demselben Gerät, im Heimnetz oder über das Internet.',
    ('Connections', 'en'): 'Choose the right address for an assistant running on the same device, on your local network or over the internet.',
    ('Sicherheit', 'de'): 'Lege fest, welche Daten deine KI lesen und welche Änderungen sie ausführen darf. Erfahre, wie du Zugänge sperrst.',
    ('Security', 'en'): 'Choose which data an assistant can read and what it can change. Learn how to disable access and protect your credentials.',
    ('Schnittstellen', 'de'): 'Technische Referenz zu MCP, Anmeldung, Werkzeugen und Antworten von HA MCP Forge.',
    ('Interface reference', 'en'): 'Technical reference for MCP connections, authentication, tools and responses in HA MCP Forge.',
    ('Optionale Funktionen', 'de'): 'Richte Dashboard-Aufnahmen unter Home Assistant OS oder Container ein und finde verfügbare Zigbee2MQTT-Protokolle.',
    ('Optional features', 'en'): 'Set up dashboard captures on Home Assistant OS or Container and find available Zigbee2MQTT logs.',
    ('KI-Assistenten', 'de'): 'Wähle deinen KI-Assistenten und folge der passenden Anleitung für die Verbindung mit Home Assistant.',
    ('AI assistants', 'en'): 'Choose your AI assistant and follow the connection guide for your Home Assistant installation.',
    ('Kompatibilität', 'de'): 'Welche Home-Assistant-Versionen und Geräte wurden geprüft? Hier findest du den Stand für Marketplace, HACS, Container und Home Assistant OS.',
    ('Compatibility', 'en'): 'Check which versions and devices have been tested with Marketplace, HACS, Home Assistant OS and Container.',
    ('Versionshinweise', 'de'): 'Lies nach, welche Funktionen HA MCP Forge für die Verwaltung von Home Assistant und die Anbindung deiner KI bietet.',
    ('Release notes', 'en'): 'Learn which Home Assistant management features and AI connections are available in the public release of HA MCP Forge.',
    ('Sicherheitsprüfungen', 'de'): 'Technische Übersicht der Prüfungen für Anmeldung, Zugriffsrechte, Daten und Dashboard-Aufnahmen.',
    ('Mitwirken', 'de'): 'Melde Fehler und Verbesserungsvorschläge, ohne private Daten oder Zugangsdaten offenzulegen.',
    ('Installation', 'de'): 'Starte die Installation von HA MCP Forge über Marketplace oder HACS und füge die Integration in Home Assistant hinzu.',
    ('Verwaltung', 'de'): 'Verwalte Zugänge und Einstellungen von HA MCP Forge und finde Hilfe bei Verbindungsproblemen.',
}
NAV = {lang: [p for p,v in PAGES.items() if v[0] == lang and p not in EXTRAS] for lang in ("de", "en")}
ASSETS = ["docs/brand", "custom_components/ha_mcp_forge/brand/icon@2x.png", "api/forge-mascot.webp"]
def rel_url(src, dst):
    return os.path.relpath(dst, str(PurePosixPath(src).parent)).replace(os.sep, "/")

def build(dest, root=ROOT):
    root, dest = root.resolve(), dest.absolute()
    if dest.exists() or dest.is_symlink() or not dest.parent.is_dir():
        raise ValueError("Output must be a new directory in an existing parent")
    if not shutil.which("pandoc"):
        raise RuntimeError("pandoc required to render documentation; not a runtime dependency")
    version = (root / "VERSION").read_text().strip()
    minimum = json.loads((root / "hacs.json").read_text())["homeassistant"]
    assets = set()
    for path in ASSETS:
        obj = root / path
        if obj.is_dir():
            assets.update(p.relative_to(root).as_posix() for p in obj.iterdir()
                          if p.is_file() and p.suffix.lower() in {".png", ".svg", ".webp"})
        else:
            assets.add(path)
    # Obsolete custom install buttons must not appear in the published site.
    assets.difference_update({"docs/brand/install-ha-de.svg", "docs/brand/install-ha-en.svg"})
    assets.add("docs/site/theme.css")
    dest.mkdir()
    try:
        for name in assets:
            source = root / name
            if source.is_symlink() or not source.is_file() or not source.resolve().is_relative_to(root):
                raise ValueError("Unsafe documentation asset: " + name)
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        for src, (lang, title, other, out) in PAGES.items():
            source = root / src
            if source.is_symlink() or not source.is_file():
                raise ValueError("Unsafe documentation page: " + src)
            body = subprocess.check_output(["pandoc", "-f", "gfm", "-t", "html5", str(source)], text=True)
            # Strictly static content. No remote images, inline JS or executable HTML.
            if re.search(r"<\s*(script|iframe|object|embed|form)\b|\son[a-z]+\s*=", body, re.I):
                raise ValueError("Executable content in documentation: " + src)
            def rewrite(match):
                attr, value = match.groups()
                value = html.unescape(value)
                parts = urlsplit(value)
                # Mirror the official, byte-identical My Home Assistant badge; avoid external image requests.
                if attr == "src" and value == "https://my.home-assistant.io/badges/marketplace_repository.svg":
                    name = "docs/brand/marketplace_repository.svg"
                    return attr + '=\"' + rel_url(out, name) + '\"'
                if parts.scheme or parts.netloc:
                    if attr == "src" or parts.scheme not in {"https", "http", "mailto"}:
                        raise ValueError("Unsupported external asset or link: " + src)
                    return attr + '="' + html.escape(value, quote=True) + '"'
                if not parts.path:
                    return match.group(0)
                path = (source.parent / parts.path).resolve()
                if not path.is_relative_to(root):
                    raise ValueError("Link outside approved source: " + src)
                name = path.relative_to(root).as_posix()
                if lang == "en":
                    name = {"docs/platform-acceptance.md": "docs/site/compatibility-en.md",
                            "CHANGELOG.md": "docs/site/changes-en.md"}.get(name, name)
                if name in PAGES:
                    name = PAGES[name][3]
                elif name not in assets:
                    raise ValueError("Link outside document set: " + src + " -> " + name)
                url = urlunsplit(("", "", rel_url(out, name), parts.query, parts.fragment))
                return attr + '="' + html.escape(url, quote=True) + '"'
            body = re.sub(r'(href|src)="([^"]+)"', rewrite, body)
            if src in ("README.md","docs/README.en.md"):
                # Distinct product homepage; source guide remains the same
                # bilingual README as the GitHub entry point.
                de=lang=="de"
                t=lambda a,b:a if de else b
                setup=rel_url(out,PAGES[t("docs/forge-user-guide-de.md","docs/forge-user-guide-en.md")][3])
                network=rel_url(out,PAGES[t("docs/remote-access-de.md","docs/remote-access-en.md")][3])
                security=rel_url(out,PAGES[t("SECURITY.md","docs/security-en.md")][3])
                chatgpt=rel_url(out,PAGES[t("docs/clients/chatgpt.md","docs/clients/chatgpt-en.md")][3])
                claude=rel_url(out,PAGES[t("docs/clients/claude.md","docs/clients/claude-en.md")][3])
                connect=rel_url(out,PAGES[t("docs/connections-de.md","docs/connections-en.md")][3])
                art=rel_url(out,"api/forge-mascot.webp")
                official_badge=rel_url(out,"docs/brand/marketplace_repository.svg")
                hero=f'''<section class="forge-hero"><div><p class="eyebrow">HA MCP Forge · {version}</p>
<h1>{t("Home Assistant mit KI verwalten","Manage Home Assistant with AI")}</h1>
<p>{t("Nutze gespeichertes Wissen, finde Fehler auch in verbundenen Diensten und bestimme für jeden KI-Zugang, was er lesen oder ändern darf.","Use saved knowledge, investigate connected services and choose what each AI connection can read or change.")}</p>
<div class="cta"><a class="official-badge" href="https://my.home-assistant.io/redirect/marketplace_repository/?owner=Bigdeath&amp;repository=ha-mcp-forge&amp;category=integration" target="_blank" rel="noopener noreferrer"><img src="{official_badge}" alt="{t("HA MCP Forge in Home Assistant installieren","Install HA MCP Forge in Home Assistant")}" width="285"></a><a href="{setup}">{t("Erste Schritte","Get started")}</a><a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=Bigdeath&amp;repository=ha-mcp-forge&amp;category=integration">{t("Über HACS","Use HACS")}</a></div>
<p class="notice-small">{t("Ab Home Assistant","Requires Home Assistant")} {minimum}{t(" mit Administratorrechten"," or later and administrator access")}</p>
<p class="notice-small">{t("Kostenlos · Open Source · MIT-Lizenz","Free · Open source · MIT license")}</p></div><img src="{art}" alt=""></section>
<section class="forge-grid" aria-label="{t("Verbindungen","Connections")}"><a href="{chatgpt}"><strong>ChatGPT</strong><span>HTTPS · OAuth</span><small>{t("Schritt für Schritt verbinden","Step-by-step setup")}</small></a><a href="{claude}"><strong>Claude</strong><span>HTTPS · OAuth</span><small>{t("Eigener KI-Zugang","Independent connection")}</small></a><a href="{connect}"><strong>{t("Lokale KI","Local AI")}</strong><span>LAN · HTTPS</span><small>{t("Im eigenen Netz verbinden","Connect in your own network")}</small></a></section>
<a class="network-help" href="{network}">{t("Welche Verbindung passt zu meinem Netzwerk?","Which connection works with my network?")} →</a>'''
                # README retains its own GitHub hero; avoid repeating it on
                # the website homepage while retaining the rest of the guide.
                # Put the decision-relevant benefits above connection choices.
                hero_main, connection_grid = hero.split('<section class="forge-grid"', 1)
                first_heading = body.index("<h2 ")
                project_note = body.rfind('<div class="note">', 0, first_heading)
                body = body[project_note if project_note >= 0 else first_heading:]
                if de:
                    body = body.replace('<p>Note</p>', '<p>Hinweis</p>', 1)
                marker = body.index("</p>", body.index('class="forge-instance"')) + len("</p>")
                body = hero_main + body[:marker] + '<section class="forge-grid"' + connection_grid + body[marker:]
            nav = "".join(f'<a href="{rel_url(out,PAGES[p][3])}"' + (' aria-current="page"' if p==src else '') +
                          f'>{html.escape(PAGES[p][1])}</a>' for p in NAV[lang])
            alternate = next((v[3] for v in PAGES.values() if v[0] != lang and v[1] == other), None)
            links = ""
            if alternate:
                english, german = (out, alternate) if lang == "en" else (alternate, out)
                links = "".join(f'<link rel="alternate" hreflang="{code}" href="{absolute(path)}">' for code,path in (("de",german),("en",english),("x-default",german)))
            else:
                alternate = {"docs/security-tests.md": out+"#english", "CONTRIBUTING.md": out+"#contributing"}.get(src,"docs/forge-user-guide-en.html")
            heading = title
            if src in ("README.md","docs/README.en.md"):
                heading = "Home Assistant mit KI verwalten" if lang == "de" else "Manage Home Assistant with AI"
            desc = html.escape(DESCRIPTIONS[title, lang])
            home = "index.html" if lang == "de" else "docs/README.en.html"
            more = ("docs/installation.md", "docs/betrieb.md", "CONTRIBUTING.md") if lang=="de" else ("docs/site/compatibility-en.md", "docs/site/changes-en.md")
            footer = " · ".join(f'<a href="{rel_url(out,PAGES[key][3])}">{PAGES[key][1]}</a>' for key in more)
            page = f'''<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(heading)} | HA MCP Forge ({lang.upper()})</title>
<meta name="description" content="{desc}">
<link rel="canonical" href="{absolute(out)}">{links}
<link rel="icon" href="{rel_url(out,'custom_components/ha_mcp_forge/brand/icon@2x.png')}"><link rel="stylesheet" href="{rel_url(out,'docs/site/theme.css')}">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'"></head>
<body><header><a class="brand" href="{rel_url(out,home)}"><img alt="" src="{rel_url(out,'custom_components/ha_mcp_forge/brand/icon@2x.png')}">HA MCP Forge</a>
<a class="language" href="{rel_url(out,alternate)}">{'English' if lang=='de' else 'Deutsch'}</a></header>
<main class="layout"><nav aria-label="{'Dokumentation' if lang=='de' else 'Documentation'}"><span class="group">{'Dokumentation' if lang=='de' else 'Documentation'}</span>{nav}</nav><article>{body}</article></main>
<footer>HA MCP Forge · {footer}</footer></body></html>'''
            target = dest / out
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(page, encoding="utf-8")
        urls = "".join(f"<url><loc>{absolute(v[3])}</loc></url>\n" for v in PAGES.values())
        (dest / "sitemap.xml").write_text('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'+urls+'</urlset>', encoding="utf-8")
        (dest / "robots.txt").write_text(f"User-agent: *\nAllow: /ha-mcp-forge/\nSitemap: {BASE}sitemap.xml\n", encoding="utf-8")
        (dest / ".nojekyll").touch()
    except Exception:
        shutil.rmtree(dest)
        raise
    print(f"PASS: {len(PAGES)} static documentation pages in {dest}")

if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    p.add_argument("--source", type=Path, default=ROOT)
    args=p.parse_args()
    build(args.output, args.source)
