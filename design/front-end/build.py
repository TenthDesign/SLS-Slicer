import json
from settings import G
from tune import TUNE
sc=json.load(open('/tmp/w/scene2.json')); copy=open('copy.js').read()
LO,PK='/_blob/ece3760d34a79de2cf2df5656cb21f60','/_blob/ab1ab3bc96f94bf508779ba4efe228df'
b=sc['box']; P=lambda i:f'{b[i][0]} {b[i][1]}'
floor=f'M{P(0)}L{P(1)}L{P(2)}L{P(3)}Z'
box=f'M{P(3)}L{P(7)}M{P(0)}L{P(4)}L{P(7)}L{P(6)}L{P(2)}M{P(1)}L{P(5)}L{P(4)}M{P(5)}L{P(6)}'
data=[{'t':t,'s':[dict(n=a,v=v,u=u,w=w,lo=lo,hi=hi) for a,v,u,ba,now,w,lo,hi in s]} for t,s in G.items()]
N=max(len(l['s']) for l in sc['layers'])
paths=''.join('<path d="{{l%d.d}}" fill="{{l%d.c}}" stroke="#6B6980" stroke-width=".3" fill-rule="evenodd"></path><path d="{{l%d.d}}" fill="url(#hatch)" fill-rule="evenodd"></path>'%(i,i,i) for i in range(N))
html=open('page.html').read()
for k,v in dict(FLOOR=floor,BOX=box,PK=PK,LO=LO,PATHS=paths,G=json.dumps(data,ensure_ascii=False),LAYERS=json.dumps(sc['layers']),PARTS=json.dumps(sc['parts']),COPY=copy,TUNE=json.dumps(TUNE,ensure_ascii=False),NT=str(len(TUNE)),N=str(N),HP=str(sc['packed']),HL=str(sc['loose'])).items():
    html=html.replace('@'+k+'@',v)
open('project/Main.dc.html','w').write(html); print(len(html),N)
