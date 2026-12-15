"""Glicko-2, with daily UTC rating periods and a documented team approximation."""
from dataclasses import dataclass
from math import exp, log, pi, sqrt
from datetime import date
from collections import defaultdict

SCALE = 173.7178
TAU = 0.5

@dataclass(frozen=True)
class Rating:
    r: float = 1500.0
    rd: float = 350.0
    sigma: float = 0.06


def idle(r, days):
    return Rating(r.r, min(350., sqrt(r.rd**2 + days * (SCALE*r.sigma)**2)), r.sigma)


def update(r, observations):
    """observations: (opponent Rating, outcome in {0, .5, 1})."""
    if not observations:
        return idle(r, 1)
    mu, phi = (r.r-1500)/SCALE, r.rd/SCALE
    terms = []
    for opponent, outcome in observations:
        g = 1/sqrt(1+3*(opponent.rd/SCALE)**2/pi**2)
        z = g*(mu-(opponent.r-1500)/SCALE)
        e = 1/(1+exp(-max(-35, min(35, z))))
        terms.append((g, e, outcome))
    v = 1/sum(g*g*e*(1-e) for g,e,_ in terms)
    residual = sum(g*(s-e) for g,e,s in terms)
    delta = v*residual
    a = log(r.sigma**2)
    def f(x):
        ex = exp(x)
        return ex*(delta**2-phi**2-v-ex)/(2*(phi**2+v+ex)**2)-(x-a)/TAU**2
    A = a
    if delta**2 > phi**2+v:
        B = log(delta**2-phi**2-v)
    else:
        k = 1
        while f(a-k*TAU) < 0:
            k += 1
        B = a-k*TAU
    fa, fb = f(A), f(B)
    for _ in range(1000):
        if abs(B-A) <= 1e-6:
            break
        C = A+(A-B)*fa/(fb-fa)
        fc = f(C)
        if fc*fb <= 0:
            A, fa = B, fb
        else:
            fa /= 2
        B, fb = C, fc
    else:
        raise ArithmeticError('Glicko-2 volatility did not converge')
    sigma = exp(A/2)
    phi_star = sqrt(phi**2+sigma**2)
    new_phi = 1/sqrt(1/phi_star**2+1/v)
    return Rating(1500+SCALE*(mu+new_phi**2*residual), min(350.,SCALE*new_phi),sigma)


def aggregate(members):
    # RMS RD avoids falsely treating correlated team members as independent.
    return Rating(sum(r.r for r in members)/len(members), sqrt(sum(r.rd**2 for r in members)/len(members)))


def replay(games, as_of=None):
    """Returns independent mode/format ladders; all updates in a day are simultaneous."""
    periods = defaultdict(list)
    for g in games:
        periods[(g['day'], g['mode'], g['format'])].append(g)
    states, last, stats = {}, {}, defaultdict(lambda: dict(wins=0, losses=0, draws=0, maps=0, matches=set()))
    for (day, mode, fmt), maps in sorted(periods.items()):
        maps.sort(key=lambda g: (g['match_id'], g.get('id', 0)))
        d = date.fromisoformat(day)
        ids = {p['id'] for g in maps for side in g['sides'] for p in side}
        keys = {i:(mode,fmt,i) for i in ids}
        pre = {i:idle(states.get(k, Rating()), max(0,(d-last[k]).days-1) if k in last else 0) for i,k in keys.items()}
        observations = defaultdict(list)
        for g in maps:
            a,b = [[p['id'] for p in side] for side in g['sides']]
            outcomes = [0.5,0.5] if g['winner'] is None else [float(g['winner']==0),float(g['winner']==1)]
            for own,other,outcome in [(a,b,outcomes[0]),(b,a,outcomes[1])]:
                opp = aggregate([pre[i] for i in other])
                for i in own:
                    observations[i].append((opp,outcome))
                    s = stats[keys[i]]
                    s['maps'] += 1
                    s['matches'].add(g['match_id'])
                    s['wins' if outcome==1 else 'losses' if outcome==0 else 'draws'] += 1
        for i,k in keys.items():
            states[k] = update(pre[i], observations[i]); last[k]=d
    today = as_of or date.today()
    out=[]
    for (mode,fmt,i), r in states.items():
        k=(mode,fmt,i); r=idle(r,max(0,(today-last[k]).days-1)); s=stats[k]
        out.append(dict(mode=mode,format=fmt,player_id=i,rating=r.r,rd=r.rd,volatility=r.sigma,conservative=r.r-2*r.rd,**{**s,'matches':len(s['matches'])}))
    return sorted(out,key=lambda x:(x['mode'],x['format'],-x['rating'],x['player_id']))
