import random,sys,json,subprocess
from cases import code
from measure import plain
r=random.Random(20261228)
fragments=['','abc', 'Γειά', 'א', '🍀', '👨‍🔬','１２','e\u0301',' = ','"', '/*', '#','@','\\', '\\x', '0x', '/', '**','%q', '${', '|', '0','-', '65e-','[]',':','>', '$', '<?>', '/*--*/', '[]=', '```', '№', "'", '##','&amp;','fn','💐','¿','\t','<','!','~','//']
def run(binary,lang,data):
 cases=[dict(text='~~~~'+lang+'\n'+s+'\n~~~~',width=4096) for s in data]
 p=subprocess.run([binary],input=json.dumps(cases).encode(),capture_output=True,timeout=20)
 if p.returncode:
  if len(data)>1:
   mid=len(data)//2;return run(binary,lang,data[:mid]) and run(binary,lang,data[mid:])
  print('FAIL',lang,repr(data[0]),p.returncode,p.stderr[:160],flush=True);return False
 output=p.stdout.split(b'\n')[:-1];assert len(output)==len(data)
 for line,x in zip(data,output):
  if plain(json.loads(x)) != line.replace('\t','  ').rstrip(' '):print('DIFF',lang,repr(line),repr(plain(json.loads(x))),flush=True);return False
 return True
for lang in code:
 data=[''.join(r.choices(fragments,k=r.randint(1,17))) for i in range(250)]
 result=run(sys.argv[1],lang,data);print(lang,result,flush=True)
