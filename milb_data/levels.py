import gzip,json,collections
import numpy as np
S='/tmp/claude-0/-home-user-email-digest/1db04bd4-3750-5af5-a8ba-ef2553b528b7/scratchpad/milb/data/'
LV=['A','A+','AA','AAA']
def load(g): return [json.loads(l) for l in gzip.open(S+f'season_{g}.jsonl.gz','rt')]
H=load('hitting'); P=load('pitching')
def n(st,k): 
    try: return float(st.get(k) or 0)
    except: return 0.0
# ---- (a) run environment by level (hitters' lines, all seasons)
print('== run environment by level, 2021-2026 (per 100 plate appearances)')
env={}
for lv in LV:
    t=collections.Counter()
    for r in H:
        if r['level']!=lv: continue
        for k in ('plateAppearances','atBats','runs','hits','doubles','triples','homeRuns','baseOnBalls','hitByPitch','strikeOuts','stolenBases','caughtStealing','totalBases','sacFlies','gamesPlayed'): t[k]+=n(r['stat'],k)
    pa=t['plateAppearances']; env[lv]=t
    print(f"  {lv:3} PA {pa:9.0f}  R {100*t['runs']/pa:5.2f}  HR {100*t['homeRuns']/pa:4.2f}  BB {100*t['baseOnBalls']/pa:5.2f}  K {100*t['strikeOuts']/pa:5.2f}  SB {100*t['stolenBases']/pa:4.2f}  AVG {t['hits']/t['atBats']:.3f}  SLG {t['totalBases']/t['atBats']:.3f}")
# by season
print('== runs per 100 PA by season'); 
for lv in LV:
    row=[]
    for y in range(2021,2027):
        r_=sum(n(r['stat'],'runs') for r in H if r['level']==lv and r['season']==y); pa=sum(n(r['stat'],'plateAppearances') for r in H if r['level']==lv and r['season']==y)
        row.append(f"{100*r_/pa:.1f}")
    print('  ',lv,row)
# ---- (b) run value of each event: regression on team-seasons
teams=collections.defaultdict(collections.Counter)
for r in H:
    for k in ('runs','hits','doubles','triples','homeRuns','baseOnBalls','hitByPitch','strikeOuts','stolenBases','caughtStealing','atBats','plateAppearances'): teams[(r['season'],r['level'],r['team'])][k]+=n(r['stat'],k)
def design(t):
    s1=t['hits']-t['doubles']-t['triples']-t['homeRuns']; outs=t['atBats']-t['hits']
    return [s1,t['doubles'],t['triples'],t['homeRuns'],t['baseOnBalls']+t['hitByPitch'],t['stolenBases'],t['caughtStealing'],outs]
names=['1B','2B','3B','HR','BB+HBP','SB','CS','out']
print('== run value of each event (least squares on team-seasons)')
for lv in LV+['ALL']:
    rows=[(design(t),t['runs']) for (y,l,tm),t in teams.items() if (lv=='ALL' or l==lv) and t['plateAppearances']>2500]
    X=np.array([r[0] for r in rows]); yv=np.array([r[1] for r in rows])
    w,res,_,_=np.linalg.lstsq(X,yv,rcond=None); pred=X@w
    print(f"  {lv:3} n={len(rows):3} "+' '.join(f"{a} {b:+.2f}" for a,b in zip(names,w))+f"  rmse {np.sqrt(((pred-yv)**2).mean()):.1f} runs/team-season")
W=dict(zip(names,[0.47,0.77,1.04,1.40,0.33,0.20,-0.42,-0.10]))
# ---- (c) how hard is each level: the same hitter, same season, two adjacent levels
def rc(st):
    s1=n(st,'hits')-n(st,'doubles')-n(st,'triples')-n(st,'homeRuns')
    return W['1B']*s1+W['2B']*n(st,'doubles')+W['3B']*n(st,'triples')+W['HR']*n(st,'homeRuns')+W['BB+HBP']*(n(st,'baseOnBalls')+n(st,'hitByPitch'))+W['SB']*n(st,'stolenBases')+W['CS']*n(st,'caughtStealing')+W['out']*(n(st,'atBats')-n(st,'hits'))
byp=collections.defaultdict(dict)
for r in H:
    k=(r['player_id'],r['season']); d=byp[k].setdefault(r['level'],collections.Counter())
    d['pa']+=n(r['stat'],'plateAppearances'); d['rc']+=rc(r['stat']); d['hr']+=n(r['stat'],'homeRuns'); d['k']+=n(r['stat'],'strikeOuts'); d['bb']+=n(r['stat'],'baseOnBalls')
print('== same hitter, same season, lower vs higher level (min 100 PA at each)')
chain={}
for lo,hi in zip(LV,LV[1:]):
    num=den=0; nplayers=0; hr=[0,0,0,0]; kk=[0,0]
    for k,d in byp.items():
        if lo in d and hi in d and d[lo]['pa']>=100 and d[hi]['pa']>=100:
            w=min(d[lo]['pa'],d[hi]['pa']); nplayers+=1
            num+=w*d[hi]['rc']/d[hi]['pa']; den+=w*d[lo]['rc']/d[lo]['pa']
            hr[0]+=w*d[hi]['hr']/d[hi]['pa']; hr[1]+=w*d[lo]['hr']/d[lo]['pa']; kk[0]+=w*d[hi]['k']/d[hi]['pa']; kk[1]+=w*d[lo]['k']/d[lo]['pa']
    chain[(lo,hi)]=num/den
    print(f"  {lo:3}→{hi:3} {nplayers:4} hitters: runs created per PA at {hi} = {num/den:.3f} × {lo};  HR rate ×{hr[0]/hr[1]:.3f};  K rate ×{kk[0]/kk[1]:.3f}")
# pitchers: runs allowed per batter faced
bp=collections.defaultdict(dict)
for r in P:
    k=(r['player_id'],r['season']); d=bp[k].setdefault(r['level'],collections.Counter())
    st=r['stat']; d['bf']+=n(st,'battersFaced'); d['ra']+=rc(st) if n(st,'atBats') else 0; d['r']+=n(st,'runs'); d['k']+=n(st,'strikeOuts')
print('== same pitcher, same season (min 100 batters faced at each)')
pchain={}
for lo,hi in zip(LV,LV[1:]):
    num=den=0; npl=0; kk=[0,0]; rr=[0,0]
    for k,d in bp.items():
        if lo in d and hi in d and d[lo]['bf']>=100 and d[hi]['bf']>=100:
            w=min(d[lo]['bf'],d[hi]['bf']); npl+=1
            num+=w*d[hi]['ra']/d[hi]['bf']; den+=w*d[lo]['ra']/d[lo]['bf']; kk[0]+=w*d[hi]['k']/d[hi]['bf']; kk[1]+=w*d[lo]['k']/d[lo]['bf']; rr[0]+=w*d[hi]['r']/d[hi]['bf']; rr[1]+=w*d[lo]['r']/d[lo]['bf']
    pchain[(lo,hi)]=num/den
    print(f"  {lo:3}→{hi:3} {npl:4} pitchers: offense allowed per batter at {hi} = {num/den:.3f} × {lo};  actual runs ×{rr[0]/rr[1]:.3f};  K rate ×{kk[0]/kk[1]:.3f}")
# level weights relative to AAA = 1.00: production at a lower level is discounted by how much it shrinks on the way up
hw={'AAA':1.0}; pw={'AAA':1.0}
for lo,hi in reversed(list(zip(LV,LV[1:]))):
    hw[lo]=hw[hi]*chain[(lo,hi)]; pw[lo]=pw[hi]/pchain[(lo,hi)]
print('== hitter weight (AAA=1):',{k:round(hw[k],3) for k in LV}); print('== pitcher: offense allowed inflates going up by',{k:round(1/pw[k],3) for k in LV})
json.dump({'hit':hw,'pit':pw,'W':W},open(S+'../lab/levels.json','w'))
