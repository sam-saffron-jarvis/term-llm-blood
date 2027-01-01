"""Refresh the checked-in QuickJS wrapper embedded in the native build."""
import json
from pathlib import Path

source = Path(__file__).resolve().parents[2] / 'src/internal/codemode/prelude.js'
overview = source.with_name('swarm_help.blood').read_text(encoding='utf-8').split('r##"', 1)[1].split('"##', 1)[0]
factory = source.with_name('swarm_help.js').read_text(encoding='utf-8').strip()
wrapper = source.read_text(encoding='utf-8')
marker = '/* generated swarm help */'
assert wrapper.count(marker) == 1
wrapper = wrapper.replace(marker, 'const swarmHelpOverview = ' + json.dumps(overview, ensure_ascii=False)
                          + ';\n  const swarmHelpFactory = ' + factory + ';')
body = json.dumps(wrapper, ensure_ascii=False)
source.with_suffix('.h').write_text(
    '// Generated from prelude.js by scripts/generate/codemode_prelude.py\n'
    f'static const char cm_prelude[] = {body};\n', encoding='utf-8'
)
