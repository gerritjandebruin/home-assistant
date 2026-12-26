import sys,numpy as np,warnings,json;warnings.filterwarnings('ignore')
from sklearn.neural_network import MLPClassifier
from data import *
mode=sys.argv[1]; N=int(sys.argv[2]) if len(sys.argv)>2 else 45000
K,P,S=load(); us=list(dict.fromkeys(S)); rng=np.random.default_rng(1)
posA=[k<'24-17:05' for k in K]
if mode.startswith('f'):  te=lambda j,i:us.index(S[j])%5==int(mode[1])
elif mode=='nieuw':       te=lambda j,i:not posA[j]            # train oude camerastand
elif mode=='oud':         te=lambda j,i:posA[j]                # train nieuwe camerastand
elif mode=='dig5':        te=lambda j,i:i in(3,4)              # rol 4/5 nooit gezien
elif mode=='all':         te=lambda j,i:False
G={}
for j,s in enumerate(S):
    for i,v in enumerate(labels(s)):
        if v is None or te(j,i): continue
        G.setdefault((i,int(round(v*2))%20),{}).setdefault(s,[]).append((j,i,v))
keys=list(G); w=np.array([ (2 if k[0]>=5 else 1)*min(len(G[k]),4)**.5 for k in keys],float); 
# evenveel van elk cijfer
cnt={}
for k,a in zip(keys,w): cnt[k[1]]=cnt.get(k[1],0)+a
w=np.array([a/cnt[k[1]]**.6 for k,a in zip(keys,w)]); w/=w.sum()
X=np.empty((N,560),np.float32); y=np.empty(N,int)
for n,ki in enumerate(rng.choice(len(keys),N,p=w)):
    g=G[keys[ki]]; st=list(g); L=g[st[rng.integers(len(st))]]; j,i,v=L[rng.integers(len(L))]
    c=cell(P[j],i,rng.normal(0,4.5),rng.normal(0,2),rng.uniform(.88,1.14),rng.uniform(.95,1.05),rng.normal(0,.09))
    a=c*rng.uniform(.8,1.2)+rng.normal(0,14)*np.linspace(-1,1,20)[None]+rng.normal(0,10)*np.linspace(-1,1,30)[:,None]+rng.normal(0,2.5,c.shape)
    X[n]=feat(a.astype(np.float32)); y[n]=int(np.floor(v*2+rng.random()))%20
ms=[MLPClassifier((160,),alpha=2e-3,max_iter=14,batch_size=256,random_state=s,learning_rate_init=1e-3).fit(X,y) for s in range(2)]
if True:
    np.savez(f'model_{mode}.npz',**{f'{n}{k}':a.astype(np.float32) for k,m in enumerate(ms) for n,a in(('w0_',m.coefs_[0]),('b0_',m.intercepts_[0]),('w1_',m.coefs_[1]),('b1_',m.intercepts_[1]))})
if mode=='all': sys.exit()
out=[]
for j,s in enumerate(S):
    for i,v in enumerate(labels(s)):
        if not te(j,i) : continue
        F=np.array([feat(cell(P[j],i,dx,dy)) for dx in(-5,0,5) for dy in(-2,2)])
        p=np.mean([m.predict_proba(F).mean(0) for m in ms],0); full=np.zeros(20); full[ms[0].classes_]=p
        ang=np.angle((full*np.exp(2j*np.pi*np.arange(20)/20)).sum())/2/np.pi*10%10
        k=int(full.argmax()); near=[(k+d)%20 for d in(-1,0,1)]; conf=full[near].sum()
        val=(k/2+(full[near]*np.array([-.5,0,.5])).sum()/conf)%10
        out.append((K[j],S[j],i,v,round(float(val),2),round(float(conf),2),full.round(3).tolist()))
json.dump(out,open(f'o_{mode}.json','w'))
R={}
for k,s,i,v,val,c,_ in out:
    if v is None or i<3 and mode!='oud': continue
    d=abs((val-v+5)%10-5); r=R.setdefault(NAMES[i],{}).setdefault(s,[0,0,0]); r[2 if c<.8 else 0 if d<=.6 else 1]+=1
for i,r in R.items(): print(mode,i,'standen',len(r),'beelden goed/fout/onzeker',np.sum(list(r.values()),0).tolist(),'fout bij',[ (s) for s,x in r.items() if x[1]][:8])
