"""Refresh the checked-in QuickJS wrapper embedded in the native build."""
import json
from pathlib import Path

source = Path(__file__).resolve().parents[2] / 'src/internal/codemode/prelude.js'
body = json.dumps(source.read_text(encoding='utf-8'), ensure_ascii=False)
source.with_suffix('.h').write_text(
    '// Generated from prelude.js by scripts/generate/codemode_prelude.py\n'
    f'static const char cm_prelude[] = {body};\n', encoding='utf-8'
)
