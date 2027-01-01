"""Rebuild the embedded voice page after editing its local assets."""
from pathlib import Path
import json
s=Path(__file__).resolve().parent/'src'
js='\n'.join((s/('voice_'+name+'.js')).read_text() for name in ['peer','signal','transcript','meter','client'])
assert '</script' not in js.lower()
page=(s/'voice_page.html').read_text().replace('/*SCRIPTS*/',js)
(s/'voice_page.inc').write_text('static const char live_page[] =\n'+'\n'.join(json.dumps(line,ensure_ascii=False) for line in page.splitlines(True))+';\n')
