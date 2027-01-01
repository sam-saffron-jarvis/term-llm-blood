from contextlib import contextmanager
from pathlib import Path
from voice_fixture import Voice
from proxy_fixture import Proxy
@contextmanager
def linked(binary):
    """Synthetic OpenAI peer behind two actual Blood server processes."""
    proxy=Proxy(binary)
    voice=Voice(binary,key=proxy.key)
    proxy.cfg.write_text(proxy.cfg.read_text().replace(f':{proxy.up.server_port}/v1',f':{voice.up.server_port}/v1').replace('"POST =/chat/completions"','"POST =/live/sessions"'))
    with proxy:
        token=proxy.issue('voice')['token']
        cfg=Path(voice.w.env['TERM_LLM_CONFIG'])
        cfg.write_text(cfg.read_text().replace(voice.key,token).replace(voice.endpoint,proxy.url+'/local'))
        with voice:yield voice,proxy
