"""Compare the actual Go/Blood terminal renderers and cmark's HTML on spec.json.

Run with --spec /path/to/spec.json (https://spec.commonmark.org/0.31.2/spec.json),
--go /path/to/oracle (go build a copy of oracle.go.txt within term-llm),
--output path. No live provider required. The compiled product isn't modified.
"""
import argparse, collections, json, os, pathlib, re, shutil, subprocess, tempfile
from pathlib import Path
cli=Path(__file__).resolve().parents[2]
ansi=re.compile(r'\033\[[0-9;:]*m')
def norm(s):return '\n'.join(l.rstrip(' ') for l in ansi.sub('',s).split('\n')).strip('\n')
def driver(src,root,blood):
    out=root/'render';tmp=root/'src';shutil.copytree(src,tmp,dirs_exist_ok=True)
    main=tmp/'cmd/root.blood';t=(cli/'tests/render/driver.blood.txt').read_text()
    if not (tmp/'internal/render/markdown/parse.blood').exists(): t=t.replace(', MdParser','')
    main.write_text(main.read_text().split('pub fn main()')[0]+t)
    subprocess.run([blood,'--db',str(root/'db'),'--frozen','build','--opt','0','-o',str(out)],cwd=tmp,check=True,env=dict(os.environ,BLOOD_DAEMON='0'))
    return out

def run(binary,cases):
    rows=subprocess.check_output([binary],input=json.dumps(cases).encode(),timeout=60).split(b'\n')
    assert len(rows)==len(cases)+1 and rows[-1]==b''
    return [json.loads(row) for row in rows[:-1]]

def compare(spec,src,oracle,out,root):
    tests=json.loads(spec.read_text());cases=[dict(text=x['markdown'],width=80) for x in tests]
    path=src/'vendor/cmark'
    if path.is_dir():
        import ctypes as c
        root.mkdir(exist_ok=True,parents=True); lib=root/'parser.so'
        subprocess.run(['clang','-O2','-DNDEBUG','-shared','-fPIC','-I',str(path),*[str(p) for p in sorted(path.glob('*.c'))],'-o',str(lib)],check=True)
        parse=c.CDLL(str(lib)).cmark_markdown_to_html;parse.argtypes=[c.c_char_p,c.c_size_t,c.c_int];parse.restype=c.c_void_p
        free=c.CDLL(None).free;free.argtypes=[c.c_void_p];free.restype=None
        misses=[]
        for x in tests:
            data=x['markdown'].encode();ptr=parse(data,len(data),(1<<17)|(1<<9));actual=c.string_at(ptr).decode();free(ptr)
            if actual!=x['html']:misses.append(x['example'])
        print('CommonMark reference HTML, exact:',len(tests)-len(misses),'/',len(tests),'misses:',misses[:15]);assert not misses
    exe=driver(src,root,os.environ.get('BLOOD','blood'))
    go=run(oracle,cases);blood=run(exe,cases)
    result=[dict(example=x['example'],section=x['section'],input=x['markdown'],go=norm(g),blood=norm(b)) for x,g,b in zip(tests,go,blood)]
    out.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n');bad=[x for x in result if x['go']!=x['blood']];print('Visible terminal agreement:',len(tests)-len(bad),'/',len(tests),collections.Counter(x['section'] for x in bad))
if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--spec',type=Path,required=True);ap.add_argument('--go',type=Path,required=True);ap.add_argument('--output',type=Path,required=True);ap.add_argument('--src',type=Path,default=cli/'src');ap.add_argument('--scratch',type=Path);args=ap.parse_args()
    with tempfile.TemporaryDirectory() as tmp:compare(args.spec,args.src.resolve(),args.go.resolve(),args.output,(args.scratch or Path(tmp)).resolve())
