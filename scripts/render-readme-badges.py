#!/usr/bin/env python3
"""Generate and validate the repository's local, factual README badges."""
from pathlib import Path
from html import escape
import argparse

ROOT = Path(__file__).resolve().parents[1]
def render(left, right, color):
    l, r = max(46, 7*len(left)+14), max(46, 7*len(right)+14)
    width = l+r
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="22" viewBox="0 0 {width} 22" role="img" aria-label="{escape(left)}: {escape(right)}">'
            f'<rect width="{width}" height="22" rx="4" fill="#334155"/><path d="M{l} 0H{width-4}Q{width} 0 {width} 4V18Q{width} 22 {width-4} 22H{l}Z" fill="{color}"/>'
            f'<g fill="#fff" font-family="Verdana,Arial,sans-serif" font-size="11" text-anchor="middle"><text x="{l/2}" y="15">{escape(left)}</text><text x="{l+r/2}" y="15">{escape(right)}</text></g></svg>\n')
def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--check",action="store_true")
    args=parser.parse_args()
    version=(ROOT/"VERSION").read_text().strip()
    # Full catalogue count is verified by both real HA protocol fixtures.
    badges={"version":("Release","v"+version,"#9a4f24"),"ha":("Home Assistant","HACS / Marketplace","#096f8a"),"tools":("MCP","28 tools","#9a4f24"),"security":("Access","OAuth","#475569"),"ci":("Tests","Home Assistant","#096f8a"),"license":("License","MIT","#237a57")}
    for name,args_ in badges.items():
        path=ROOT/"docs/brand"/f"badge-{name}.svg"
        content=render(*args_)
        if args.check:
            assert path.is_file() and path.read_text()==content,f"Stale README badge: {path.name}"
        else:path.write_text(content)
if __name__=="__main__":main()
