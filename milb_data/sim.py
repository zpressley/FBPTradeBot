import gzip,json,collections,random,math,statistics as st
S='/tmp/claude-0/-home-user-email-digest/1db04bd4-3750-5af5-a8ba-ef2553b528b7/scratchpad/milb/data/'
W={'1B':.47,'2B':.77,'3B':1.04,'HR':1.40,'BB':.33,'SB':.20,'CS':-.42,'out':-.10}
HW={'A':.78,'A+':.87,'AA':.96,'AAA':1.0}          # provisional: half the measured gap (see notes)
PW={'A':1.53,'A+':1.34,'AA':1.19,'AAA':1.0}
def n(s,k):
    try: return float(s.get(k) or 0)
    except: return 0.0
def rc(s,hbp='hitByPitch'):
    s1=n(s,'hits')-n(s,'doubles')-n(s,'triples')-n(s,'homeRuns')
    return W['1B']*s1+W['2B']*n(s,'doubles')+W['3B']*n(s,'triples')+W['HR']*n(s,'homeRuns')+W['BB']*(n(s,'baseOnBalls')+n(s,hbp))+W['SB']*n(s,'stolenBases')+W['CS']*n(s,'caughtStealing')+W['out']*(n(s,'atBats')-n(s,'hits'))
hit=collections.defaultdict(lambda: collections.defaultdict(float)); pit=collections.defaultdict(lambda: collections.defaultdict(lambda:[0.0,0.0]))
wkn=collections.Counter()
for l in gzip.open(S+'weekly_hitting.jsonl.gz','rt'):
    r=json.loads(l)
    if r['pos']=='P' and n(r['stat'],'plateAppearances')<3: continue
    hit[r['player_id']][(r['season'],r['week'])]+=HW[r['level']]*rc(r['stat']); wkn[(r['season'],r['week'])]+=1
for l in gzip.open(S+'weekly_pitching.jsonl.gz','rt'):
    r=json.loads(l); c=pit[r['player_id']][(r['season'],r['week'])]; c[0]+=n(r['stat'],'outs'); c[1]+=PW[r['level']]*rc(r['stat'],'hitBatsmen')
weeks26=sorted(w for (y,w),c in wkn.items() if y==2026 and c>1400); weeks25=[w for (y,w),c in wkn.items() if y==2025 and c>1400]
# league baseline: level-adjusted offense allowed per out
tot_o=sum(c[0] for p in pit.values() for c in p.values()); tot_a=sum(c[1] for p in pit.values() for c in p.values()); base=tot_a/tot_o
def pit_pts(c): return base*1.15*c[0]-c[1]      # runs saved against a slightly-below-average pitcher
# draft on 2025, play 2026
hv=sorted(((sum(v for (y,w),v in d.items() if y==2025),p) for p,d in hit.items()),reverse=True)
pv=sorted(((sum(pit_pts(c) for (y,w),c in d.items() if y==2025),p) for p,d in pit.items()),reverse=True)
T=12; NH,NP=14,12
teams=[{'h':[], 'p':[]} for _ in range(T)]
for rnd in range(NH):
    order=range(T) if rnd%2==0 else reversed(range(T))
    for t in order: teams[t]['h'].append(hv[rnd*T+ (t if rnd%2==0 else T-1-t)][1])
for rnd in range(NP):
    for t in range(T): teams[t]['p'].append(pv[rnd*T+(t if rnd%2==0 else T-1-t)][1])
H={}; P={}
for t in range(T):
    for w in weeks26:
        H[(t,w)]=sum(hit[p].get((2026,w),0) for p in teams[t]['h']); P[(t,w)]=sum(pit_pts(pit[p].get((2026,w),[0,0])) for p in teams[t]['p'])
mh,sh=st.mean(H.values()),st.pstdev(H.values()); mp,sp=st.mean(P.values()),st.pstdev(P.values())
print(f"weeks played: {len(weeks26)}; team-week hitting points mean {mh:.1f} sd {sh:.1f}; pitching points mean {mp:.1f} sd {sp:.1f}")
print('roster carry-over: hitters active per team-week', round(st.mean(sum(1 for p in teams[t]['h'] if (2026,w) in hit[p]) for t in range(T) for w in weeks26),1),'of',NH,'| pitchers',round(st.mean(sum(1 for p in teams[t]['p'] if (2026,w) in pit[p]) for t in range(T) for w in weeks26),1),'of',NP)
A=1.6; LG=4.5
cross=[];net=[];wins=collections.Counter();games=collections.Counter(); hit_decides=0; n_g=0
for w in weeks26:
    for a in range(T):
        for b in range(a+1,T):
            zha,zhb=(H[(a,w)]-mh)/sh,(H[(b,w)]-mh)/sh; zpa,zpb=(P[(a,w)]-mp)/sp,(P[(b,w)]-mp)/sp
            ra=max(0,LG+A*zha-A*zpb); rb=max(0,LG+A*zhb-A*zpa); cross.append((round(ra),round(rb)))
            dh,dp=A*(zha-zhb),A*(zpa-zpb); na=max(0,dh)+max(0,dp); nb=max(0,-dh)+max(0,-dp); net.append((round(na),round(nb)))
            tot=dh+dp; n_g+=1; games[a]+=1; games[b]+=1
            wins[a if tot>0 else b]+=1
            hit_decides+= (abs(dh)>abs(dp))
def describe(name,sc):
    tot=[a+b for a,b in sc]; each=[x for s in sc for x in s]
    print(f"== {name}: average score {st.mean(each):.2f} per team, {st.mean(tot):.1f} combined; ties {100*sum(a==b for a,b in sc)/len(sc):.0f}%; shutouts {100*sum(min(a,b)==0 for a,b in sc)/len(sc):.0f}%; one-run games {100*sum(abs(a-b)==1 for a,b in sc)/len(sc):.0f}%; 10+ runs by a team {100*sum(max(a,b)>=10 for a,b in sc)/len(sc):.0f}%")
    c=collections.Counter(tuple(sorted(s,reverse=True)) for s in sc); print('   most common scores:', ', '.join(f"{a}-{b} ({100*k/len(sc):.0f}%)" for (a,b),k in c.most_common(8)))
describe('A: your offense against their pitching',cross); describe('B: net points (hitting margin + pitching margin)',net)
print(f"side that mattered more: hitting in {100*hit_decides/n_g:.0f}% of games, pitching in {100-100*hit_decides/n_g:.0f}%")
# how repeatable is each side week to week (odd vs even weeks, per team)
def corr(x,y):
    mx,my=st.mean(x),st.mean(y); return sum((a-mx)*(b-my) for a,b in zip(x,y))/math.sqrt(sum((a-mx)**2 for a in x)*sum((b-my)**2 for b in y))
odd=weeks26[::2]; even=weeks26[1::2]
print('repeatability (same team, odd weeks vs even weeks): hitting', round(corr([st.mean(H[(t,w)] for w in odd) for t in range(T)],[st.mean(H[(t,w)] for w in even) for t in range(T)]),2),'| pitching', round(corr([st.mean(P[(t,w)] for w in odd) for t in range(T)],[st.mean(P[(t,w)] for w in even) for t in range(T)]),2))
print('season win pct by team (best to worst):',' '.join(f"{wins[t]/games[t]:.3f}" for t in sorted(range(T),key=lambda t:-wins[t])))
