#!/usr/bin/env python3
"""Build a local static, bilingual product documentation preview. No deploy."""
import argparse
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
for path in EXTRAS:
    PAGES[path] = ("en" if path.endswith("-en.md") else "de", ("Sicherheitsprüfungen" if path == "docs/security-tests.md" else PurePosixPath(path).stem),
                   "", str(PurePosixPath(path).with_suffix(".html")))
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
    assets = set()
    for path in ASSETS:
        obj = root / path
        if obj.is_dir():
            assets.update(p.relative_to(root).as_posix() for p in obj.iterdir()
                          if p.is_file() and p.suffix.lower() in {".png", ".svg", ".webp"})
        else:
            assets.add(path)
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
                # GitHub README uses the official My Home Assistant badge. The static guide uses the local button.
                if attr == "src" and value == "https://my.home-assistant.io/badges/marketplace_repository.svg":
                    name = "docs/brand/install-ha-" + lang + ".svg"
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
                hero=f'''<section class="forge-hero"><div><p class="eyebrow">HOME ASSISTANT · MCP</p>
<h1>{t("Deine Ideen. Dein Zuhause. Deine Schmiede.","Your ideas. Your home. Your forge.")}</h1>
<p>{t("Automationen erstellen, Fehler finden und dein Smart Home weiterentwickeln. Mit der KI deiner Wahl und den Zugriffsrechten, die du bestimmst.","Create automations, diagnose problems and shape your smart home. Use your preferred AI and stay in control of access.")}</p>
<div class="cta"><a class="primary" href="https://my.home-assistant.io/redirect/marketplace_repository/?owner=Bigdeath&amp;repository=ha-mcp-forge&amp;category=integration" target="_blank" rel="noopener noreferrer">{t("In Home Assistant installieren","Install in Home Assistant")}</a><a href="{setup}">{t("Erste Schritte","Get started")}</a></div>
<p class="notice-small">{t("Kostenlos · Open Source · MIT-Lizenz","Free · Open source · MIT license")}</p></div><img src="{art}" alt=""></section>
<section class="forge-grid" aria-label="{t("Verbindungen","Connections")}"><a href="{chatgpt}"><strong>ChatGPT</strong><span>HTTPS · OAuth</span><small>{t("Schritt für Schritt verbinden","Step-by-step setup")}</small></a><a href="{claude}"><strong>Claude</strong><span>HTTPS · OAuth</span><small>{t("Eigener KI-Zugang","Independent connection")}</small></a><a href="{connect}"><strong>{t("Lokale KI","Local AI")}</strong><span>LAN · HTTPS</span><small>{t("Im eigenen Netz verbinden","Connect in your own network")}</small></a></section>
<a class="network-help" href="{network}">{t("Welche Verbindung passt zu meinem Netzwerk?","Which connection works with my network?")} →</a>'''
                # README retains its own GitHub hero; avoid repeating it on
                # the website homepage while retaining the rest of the guide.
                body=hero+re.split(r'<hr\s*/?>', body, maxsplit=1, flags=re.I)[1]
                if de:
                    body=body.replace('<div class="title">\n<p>Note</p>', '<div class="title">\n<p>Zum Projekt</p>', 1)
            nav = "".join(f'<a href="{rel_url(out,PAGES[p][3])}"' + (' aria-current="page"' if p==src else '') +
                          f'>{html.escape(PAGES[p][1])}</a>' for p in NAV[lang])
            alternate = next((p for p,v in PAGES.items() if v[0] != lang and v[1] == other), "docs/README.en.md" if lang=="de" else "README.md")
            home = "index.html" if lang == "de" else "docs/README.en.html"
            page = f'''<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)} | HA MCP Forge</title><link rel="stylesheet" href="{rel_url(out,'docs/site/theme.css')}">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'"></head>
<body><header><a class="brand" href="{rel_url(out,home)}"><img alt="" src="{rel_url(out,'custom_components/ha_mcp_forge/brand/icon@2x.png')}">HA MCP Forge</a>
<a class="language" href="{rel_url(out,PAGES[alternate][3])}">{'English' if lang=='de' else 'Deutsch'}</a></header>
<main class="layout"><nav aria-label="{'Dokumentation' if lang=='de' else 'Documentation'}"><span class="group">{'Dokumentation' if lang=='de' else 'Documentation'}</span>{nav}</nav><article>{body}</article></main>
<footer>HA MCP Forge · {'Dokumentation' if lang=='de' else 'Documentation'}</footer></body></html>'''
            target = dest / out
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(page, encoding="utf-8")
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
