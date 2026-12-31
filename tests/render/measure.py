import re, json,subprocess,sys,collections
from pathlib import Path
from cases import scenes,code,fence
ansi=re.compile(r'\033\[([0-9;:]*)m')
def style(text):
 fg=bg=None;attr=set();i=0;rows=[[]]
 def emit(s):
  for c in s:
   if c=='\n':rows.append([])
   else:rows[-1].append((c,fg,bg,tuple(sorted(attr))))
 for m in ansi.finditer(text):
  emit(text[i:m.start()]);i=m.end();codes=[int(k or '0') for k in m[1].split(';')];j=0
  while j<len(codes):
   k=codes[j];j+=1
   if k==0:fg=bg=None;attr.clear()
   elif k in [38,48]:
    size=4 if codes[j]==2 else 2;col=tuple(codes[j+1:j+size]);j+=size
    if k==38:fg=col
    else:bg=col
   elif k==39:fg=None
   elif k==49:bg=None
   else:attr.add(k)
 emit(text[i:]);return rows
def render(b,tests):
 return [json.loads(line) for line in subprocess.check_output([b],input=json.dumps(tests).encode(),timeout=40).split(b'\n')[:-1]]
def plain(s):return '\n'.join(line.rstrip(' ') for line in ansi.sub('',s).split('\n')).strip('\n')
if __name__=='__main__':
 keys=list(scenes)+list(code);test=[dict(text=s[0],width=s[1]) for s in scenes.values()]+[dict(text=fence(n),width=80) for n in code];go=render('./go-render',test);b=render(sys.argv[1],test)
 for j,(key,g,x) in enumerate(zip(keys,go,b)):
  if plain(g)!=plain(x):print('TEXT',key,repr(plain(x))[:350],repr(plain(g))[:350]);continue
  rows=style(x);gr=style(g);diff=collections.Counter();count=0
  for row,ref in zip(rows,gr):
   for ch,cc in zip(row,ref):
    if cc[0].isspace():continue
    count+=1
    if ch!=cc:diff[(ch[1:],cc[1:])]+=1
  print('doc' if j<len(scenes) else 'src',key,count-sum(diff.values()),count,*diff.most_common(1))
  if j>=len(scenes) and diff:
   Path(key+'.colors').write_text('\n'.join(str((a,b)) for r,s in zip(rows,gr) for a,b in zip(r,s) if a!=b and not a[0].isspace()))
