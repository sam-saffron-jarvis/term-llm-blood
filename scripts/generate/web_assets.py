"""Embed the pinned term-llm frontend (make frontend first); no Go runtime."""
import sys,json,gzip,hashlib
from pathlib import Path as P
base=P(sys.argv[1])/'internal/serveui/static'; out=P(__file__).resolve().parents[2]/'src/internal/serveui'; dist=base/'dist'; man=json.loads(gzip.decompress((dist/'asset-manifest.json.gz').read_bytes())); main=man['src/main.tsx']; html=(base/'index.html').read_text().replace('dist/app.js','dist/'+main['file']).replace('dist/app.css','dist/'+main['css'][0]);icons=list(dist.rglob('icons-*.svg*'))
if icons:html=html.replace('dist/icons.svg','dist/'+str(icons[0].relative_to(dist)).removesuffix('.gz'))
else:html='\n'.join(x for x in html.splitlines() if 'dist/icons.svg' not in x)
html=html.replace('<head>','<head>\n  <base href="@BASE@/">').replace('<title>Chat</title>','<title>@TITLE@</title>').replace('</head>','@SCRIPT@</head>')
with (out/'assets.inc').open('w') as f:
 print('static const char web_index[] = '+json.dumps(html,ensure_ascii=False)+';\nstatic const struct {const char *route,*mime,*data; size_t size;} web_assets[]={',file=f)
 for p in sorted([base/name for name in ('icon-512.png','badge-96.png','manifest.webmanifest')]+list(dist.rglob('*'))):
  if not p.is_file() or p.name.startswith(('proxy.','hub.','asset-manifest')):continue
  assert not p.is_symlink();route='/'+str(p.relative_to(base)).removesuffix('.gz');ext=route.split('.')[-1];mime={'js':'text/javascript; charset=utf-8','css':'text/css; charset=utf-8','svg':'image/svg+xml','woff2':'font/woff2','png':'image/png','webmanifest':'application/manifest+json','wasm':'application/wasm','json':'application/json'}[ext];data=p.read_bytes();data=gzip.decompress(data) if p.suffix=='.gz' else data
  print('{'+json.dumps(route)+','+json.dumps(mime)+',',file=f)
  for off in range(0,len(data),512):print('"'+''.join(chr(n) if 32<=n<=126 and n not in (34,63,92) else '\\%03o'%n for n in data[off:off+512])+'"',file=f)
  print(',%d},'%len(data),file=f)
 print('};',file=f)
