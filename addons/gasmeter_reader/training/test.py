import sys,cv2,glob,numpy as np
sys.path.insert(0,'../app')
from datetime import datetime,timedelta
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from reader import Config,read_own
from eigen import OwnModel
from data import labels
from dataset import load_sample,read_crops
import main as app
crops=read_crops(Path("."))
cv2.setNumThreads(1)
cfg=Config.load('../rois.yaml'); assert cfg.own_model
z=np.load('T.npz'); lab=dict(zip(z['k'],map(str,z['s']))); us=list(dict.fromkeys(map(str,z['s'])))
rng=np.random.default_rng(5)
its=[]
for f in sorted(glob.glob('2026*.jpg')):
    k=(datetime.strptime(f[:15],'%Y%m%dT%H%M%S')+timedelta(hours=1)).strftime('%d-%H:%M')
    if k in lab: its.append((f,k,lab[k]))
MS={m:OwnModel(f'model_{m}.npz') for m in('f0','f1','f2','f3','f4','oud')}
assert all(n[2].shape[1]==20 for m in MS.values() for n in m.nets)
def job(a):
    (f,k,s),mode,A=a; im,licht=load_sample(Path(f),crops)
    if A is not None: im=cv2.warpAffine(im,A,(1920,1080),borderMode=cv2.BORDER_REPLICATE)
    m=MS['oud' if mode=='oud' else f'f{us.index(s)%5}']
    return k,s,read_own(im,cfg,m,light=licht)
def sc(name,jobs):
    with ThreadPoolExecutor(3) as e: R=list(e.map(job,jobs))
    c={};bad=[]
    for k,s,r in R:
        L=labels(s)
        if r.digits is None: c['onleesbaar']=c.get('onleesbaar',0)+1; continue
        n=len(r.decimals); b=int(r.digits)*1000+int((r.decimals or '0').ljust(3,'0'))
        t=L[3]*10000+L[4]*1000+L[5]*100+(int(L[6]) if L[6] is not None else 5)*10+(L[7] if L[7] is not None else 5)
        tol=2.6 if L[7] is not None else 6; 
        ok= -tol<=t-b<= {3:tol+.5,2:12,1:101,0:1000}[n]
        q=f'{n} dec '+('goed' if ok else 'FOUT'); c[q]=c.get(q,0)+1
        if not ok: bad.append((k,s,r.digits+','+r.decimals))
    print(name,len(R),dict(sorted(c.items())),bad[:10],flush=True)
def W():
    m=cv2.getRotationMatrix2D((1000,560),rng.uniform(-4,4),rng.uniform(.93,1.07)); m[:,2]+=[rng.uniform(-90,90),rng.uniform(-60,60)]; return m
X=sys.argv[1]
if X=='a': sc('ongeziene standen',[(i,'f',None) for i in its])
if X=='b': sc('ongeziene camerastand',[(i,'oud',None) for i in its if i[1]<'24-17:05'])
if X=='c': sc('ongeziene stand, kunstmatig verschoven',[(i,'f',W()) for i in its])
if X=='b':
    m=OwnModel('../models/eigen.npz')
    print('telefoonlicht 23-12',[(lambda r:(r.digits,r.decimals))((lambda b:read_own(b[0],cfg,m,light=b[1]))(load_sample(Path(f),crops))) for f in sorted(glob.glob('20261223T20*.jpg'))])
