import cv2,glob,numpy as np
from datetime import datetime,timedelta
from concurrent.futures import ThreadPoolExecutor
import sys; sys.path.insert(0,'../app')
from pathlib import Path
from eigen import window
from dataset import load_sample,read_crops
crops=read_crops(Path("."))
fs=sorted(glob.glob('2026*.jpg'))
with ThreadPoolExecutor(6) as e:o=list(e.map(lambda f:(f,window(*load_sample(Path(f),crops))),fs))
print('mislukt',[f for f,t in o if t is None])
lab=[l.split() for l in open('standen.txt')]
def tr(k):
    b=None
    for t,v in lab:
        if t<=k:b=v
    return b
F=[];T=[];S=[]
for f,t in o:
    if t is None: continue
    k=(datetime.strptime(f[:15],'%Y%m%dT%H%M%S')+timedelta(hours=1)).strftime('%d-%H:%M')
    v=tr(k) or ('26,467' if '24-00'<=k<'24-08:3' else '26,78?' if k<'24-10' and k>'24-09' else '26,857' if k>'24-10' else '26,349')
    F.append(k);T.append(t);S.append(v)
T=np.array(T);np.savez('T.npz',k=F,t=T,s=S)
us=list(dict.fromkeys(S));print(len(us))
cells=[]
for v in us:
    i=[j for j,s in enumerate(S) if s==v]; m=T[i].astype(float).mean(0).astype(np.uint8)
    c=cv2.resize(m[:,390:],None,fx=.95,fy=1.1)
    cv2.putText(c,f'{v} n{len(i)}',(2,14),0,.5,(0,255,255),1);cells.append(c)
while len(cells)%4: cells.append(np.zeros_like(cells[0]))
r=[np.hstack(cells[i:i+4]) for i in range(0,len(cells),4)]
for n in range(0,len(r),9): cv2.imwrite(f'st{n//9}.png',np.vstack(r[n:n+9]))
