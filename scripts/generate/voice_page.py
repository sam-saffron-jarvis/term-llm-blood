"""Rebuild the embedded voice page after editing its local assets."""
from pathlib import Path
import json
s=Path(__file__).resolve().parents[2]/'src/internal/live'
js='\n'.join((s/(name+'.js')).read_text() for name in ['peer','signal','transcript','meter','client'])
assert '</script' not in js.lower()
page=(s/'page.html').read_text().replace('/*SCRIPTS*/',js)
(s/'page.inc').write_text('static const char live_page[] =\n'+'\n'.join(json.dumps(line,ensure_ascii=False) for line in page.splitlines(True))+';\n')
