import gzip,json,collections,math,statistics as st
from datetime import date,timedelta
S=__import__('os').environ.get('MILB_DATA', 'milb_data') + '/'  # a checkout of the milb-data branch
HW={'A':.78,'A+':.87,'AA':.96,'AAA':1.0}; PW={'A':1.53,'A+':1.34,'AA':1.19,'AAA':1.0}; KW={'A':.75,'A+':.83,'AA':.91,'AAA':1.0}
def n(s,k):
    try: return float(s.get(k) or 0)
    except: return 0.0
def monday(d): 
    x=date.fromisoformat(d); return (x-timedelta(days=x.weekday())).isoformat()
# hitters: net bases per week
hit=collections.defaultdict(lambda: collections.defaultdict(float)); wkn=collections.Counter()
for l in gzip.open(S+'weekly_hitting.jsonl.gz','rt'):
    r=json.loads(l); s=r['stat']
    if r['pos']=='P' and n(s,'plateAppearances')<3: continue
    hit[r['player_id']][(r['season'],r['week'])]+=HW[r['level']]*(n(s,'totalBases')+n(s,'baseOnBalls')+n(s,'hitByPitch')+n(s,'stolenBases')-n(s,'caughtStealing')); wkn[(r['season'],r['week'])]+=1
# pitchers: one line per appearance-day
apps=collections.defaultdict(list); dow=collections.Counter(); tot=collections.Counter()
for l in gzip.open(S+'daily_pitching.jsonl.gz','rt'):
    r=json.loads(l); s=r['stat']; outs=n(s,'outs')
    if outs==0 and n(s,'battersFaced')==0: continue
    allowed=n(s,'totalBases')+n(s,'baseOnBalls')+n(s,'hitBatsmen')
    a=dict(day=r['day'],wk=monday(r['day']),season=r['season'],lv=r['level'],gs=n(s,'gamesStarted')>=1,outs=outs,k=n(s,'strikeOuts'),allowed=allowed,er=n(s,'earnedRuns'),h=n(s,'hits'),bb=n(s,'baseOnBalls')+n(s,'hitBatsmen'))
    apps[r['player_id']].append(a)
    if a['gs']: dow[date.fromisoformat(r['day']).strftime('%a')]+=1; tot['outs']+=outs; tot['allowed']+=allowed; tot['k']+=a['k']; tot['n']+=1; tot['er']+=a['er']
b0=tot['allowed']/tot['outs']
print(f"starts in the data: {tot['n']:.0f}; average start {tot['outs']/tot['n']/3:.1f} innings, {tot['k']/tot['n']:.1f} K, {tot['allowed']/tot['n']:.1f} bases allowed, {tot['er']/tot['n']:.1f} earned runs; bases allowed per out {b0:.2f}")
print('starts by weekday:',{d:f"{100*dow[d]/tot['n']:.0f}%" for d in ['Mon','Tue','Wed','Thu','Fri','Sat','Sun']})
def pts_bases(a): return 0.25*(a['outs']*b0*1.1 + a['k']*0.5*KW[a['lv']] - a['allowed']*PW[a['lv']])
def pts_stat(a): return 0.25*(a['outs']*1.0 + a['k']*1.0*KW[a['lv']] - (a['h']+a['bb'])*1.0*PW[a['lv']] - a['er']*2.0*PW[a['lv']])
VAR={'bases prevented':pts_bases,'outs + K - baserunners - 2x earned runs':pts_stat}
weeks26=sorted(w for (y,w),c in wkn.items() if y==2026 and c>1400)
T=12
STARTS=int(__import__('os').environ.get('STARTS', 5))   # starts a team may use each week (Zach: five)
def corr(x,y):
    mx,my=st.mean(x),st.mean(y); return sum((a-mx)*(b-my) for a,b in zip(x,y))/math.sqrt(sum((a-mx)**2 for a in x)*sum((b-my)**2 for b in y))
# hitting teams: draft 20 on 2025, play the best 9 who have a line that week
hv=sorted(((sum(v for (y,w),v in d.items() if y==2025),p) for p,d in hit.items()),reverse=True)
NH=20; hteams=[[hv[r*T+(t if r%2==0 else T-1-t)][1] for r in range(NH)] for t in range(T)]
H={(t,w):sum(sorted((hit[p][(2026,w)] for p in hteams[t] if (2026,w) in hit[p]),reverse=True)[:9]) for t in range(T) for w in weeks26}
filled=st.mean(min(9,sum(1 for p in hteams[t] if (2026,w) in hit[p])) for t in range(T) for w in weeks26)
mh,sh=st.mean(H.values()),st.pstdev(H.values())
print(f"hitting: best 9 of {NH} drafted; lineup spots filled {filled:.1f} of 9; team-week net bases mean {mh:.0f} (that is {mh/4:.0f} 'runs' before scaling), sd {sh:.0f}")
odd,even=weeks26[::2],weeks26[1::2]
print('hitting repeatability (odd vs even weeks):',round(corr([st.mean(H[(t,w)] for w in odd) for t in range(T)],[st.mean(H[(t,w)] for w in even) for t in range(T)]),2))
for name,f in VAR.items():
    sp_val=[]; rp_val=[]
    for p,al in apps.items():
        s25=[f(a) for a in al if a['season']==2025 and a['gs']]; r25=[f(a) for a in al if a['season']==2025 and not a['gs']]
        if len(s25)>=10: sp_val.append((st.mean(s25)*min(len(s25),24),p))
        if len(r25)>=20: rp_val.append((sum(r25),p))
    sp_val.sort(reverse=True); rp_val.sort(reverse=True)
    NS,NR=10,3
    steams=[[sp_val[r*T+(t if r%2==0 else T-1-t)][1] for r in range(NS)] for t in range(T)]
    rteams=[[rp_val[r*T+(t if r%2==0 else T-1-t)][1] for r in range(NR)] for t in range(T)]
    P={}; used=[]; startpts=[]; rpshare=[]
    for t in range(T):
        for w in weeks26:
            starts=[]
            for p in steams[t]:                                  # manager's order: best pitcher first
                for a in sorted((a for a in apps[p] if a['season']==2026 and a['wk']==w and a['gs']),key=lambda a:a['day']):
                    if len(starts)<STARTS: starts.append(f(a))
            rp=0.0; nrp=0
            for p in [q for q in rteams[t] if any(a['season']==2026 and a['wk']==w for a in apps[q])][:2]:
                for a in (a for a in apps[p] if a['season']==2026 and a['wk']==w):
                    if a['outs']>=9 or a['gs']:
                        if len(starts)<STARTS: starts.append(f(a))
                    else: rp+=f(a); nrp+=1
            P[(t,w)]=sum(starts)+rp; used.append(len(starts)); startpts+=starts; rpshare.append(rp)
    mp,sp=st.mean(P.values()),st.pstdev(P.values())
    rep=corr([st.mean(P[(t,w)] for w in odd) for t in range(T)],[st.mean(P[(t,w)] for w in even) for t in range(T)])
    q=sorted(startpts)
    print(f"\n== pitching scored as: {name}")
    print(f"   starts used per team-week {st.mean(used):.1f} of {STARTS} (all of them in {100*sum(u==STARTS for u in used)/len(used):.0f}% of weeks); points per start: average {st.mean(startpts):+.2f}, worst 10% below {q[len(q)//10]:+.2f}, best 10% above {q[-len(q)//10]:+.2f}, negative {100*sum(x<0 for x in startpts)/len(startpts):.0f}%")
    print(f"   team-week pitching points mean {mp:+.1f} sd {sp:.1f}; relievers add {st.mean(rpshare):+.2f} a week; repeatability (odd vs even weeks) {rep:.2f}")
    A=1.6; LG=4.5; sc=[]; hd=0
    for w in weeks26:
        for a in range(T):
            for b in range(a+1,T):
                zha,zhb=(H[(a,w)]-mh)/sh,(H[(b,w)]-mh)/sh; zpa,zpb=(P[(a,w)]-mp)/sp,(P[(b,w)]-mp)/sp
                q4=lambda x: round(max(0,x)*4)/4
                sc.append((q4(LG+A*zha-A*zpb),q4(LG+A*zhb-A*zpa))); hd+=abs(zha-zhb)>abs(zpa-zpb)
    each=[x for s in sc for x in s]
    flip=sum(1 for (a,b) in sc if abs(a-b)<=abs(A*(q[len(q)//10]-st.mean(startpts))/sp))/len(sc)
    print(f"   scores in quarter runs: average {st.mean(each):.2f}; ties {100*sum(a==b for a,b in sc)/len(sc):.1f}%; decided by under one run {100*sum(0<abs(a-b)<1 for a,b in sc)/len(sc):.0f}%; shutouts {100*sum(min(a,b)==0 for a,b in sc)/len(sc):.0f}%; hitting mattered more in {100*hd/len(sc):.0f}% of games")
    print(f"   one bad start (a bottom-10% outing instead of an average one) moves the score by {abs(A*(q[len(q)//10]-st.mean(startpts))/sp):.2f} runs, enough to flip {100*flip:.0f}% of games")
