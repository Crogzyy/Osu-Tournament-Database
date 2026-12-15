"""osu! public API v2 client and conservative legacy match normalization."""
import os, re, time, threading
from email.utils import parsedate_to_datetime
import httpx
from datetime import datetime, timezone
from urllib.parse import urlencode, urlsplit

MODES = ('osu','taiko','fruits','mania')

class InputError(ValueError): pass

class RemoteBlocked(InputError):
    def __init__(self, status, seconds):
        self.seconds = seconds
        super().__init__(f'osu! returned HTTP {status}. Requests paused for at least {seconds} seconds.')

# Shared budget for OAuth, API calls, and image downloads.
_request_lock = threading.Lock()
_next_request = 0.0
_blocked_until = 0.0

def paced_send(send):
    global _next_request, _blocked_until
    with _request_lock:
        now = time.monotonic()
        if now < _blocked_until:
            raise InputError('osu! requests are temporarily paused. Try again later.')
        time.sleep(max(0, _next_request - now))
        _next_request = time.monotonic() + 1.1
        try:
            return send()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (403, 429):
                raise
            header = exc.response.headers.get('Retry-After', '')
            try:
                delay = int(header)
            except ValueError:
                try:
                    delay = int(parsedate_to_datetime(header).timestamp() - time.time()) + 1
                except (ValueError, TypeError, OverflowError):
                    delay = 0
            seconds = max(300 if exc.response.status_code == 429 else 900, delay)
            _blocked_until = time.monotonic() + seconds
            raise RemoteBlocked(exc.response.status_code, seconds) from None

def valid_avatar_url(url):
    if not isinstance(url, str): return False
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == 'https' and parsed.hostname and
                parsed.hostname.endswith('.ppy.sh') and parsed.port in (None, 443) and
                parsed.username is None and parsed.password is None)
    except ValueError:
        return False



def match_id(value):
    m=re.fullmatch(r'(?:https?://osu\.ppy\.sh/(?:community/matches|mp)/)?([1-9][0-9]{0,15})/?',str(value).strip())
    if not m: raise InputError('Enter an osu! multiplayer match ID or osu.ppy.sh match link.')
    return int(m[1])


def request(url, payload=None, token=None):
    headers={'Accept':'application/json','User-Agent':'osu-tournament-db/0.2'}
    if token: headers['Authorization']='Bearer '+token
    try:
        with httpx.Client(timeout=25.0, follow_redirects=False) as client:
            def send():
                response=client.request('POST' if payload is not None else 'GET',url,json=payload,headers=headers)
                response.raise_for_status()
                return response
            response=paced_send(send)
            result=response.json()
            if not isinstance(result,dict): raise ValueError('Invalid response')
            return result
    except httpx.HTTPStatusError as e:
        status=e.response.status_code
        msg={401:'Check your osu! OAuth credentials.',403:'The match is not accessible with public OAuth.',404:'The match was not found.',429:'osu! rate limited the request. Try again later.'}.get(status,f'osu! returned HTTP {status}.')
        raise InputError(msg) from None
    except InputError:
        raise
    except (httpx.RequestError,ValueError):
        raise InputError('Could not read a valid response from osu!.') from None


class Client:
    def __init__(self): self.token=None; self.expiry=0
    def access_token(self):
        if not self.token or time.monotonic()>=self.expiry:
            cid=os.getenv('OSU_CLIENT_ID',''); secret=os.getenv('OSU_CLIENT_SECRET','')
            if not cid.isdecimal() or not secret: raise InputError('Set OSU_CLIENT_ID and OSU_CLIENT_SECRET in .env, then restart.')
            data=request('https://osu.ppy.sh/oauth/token',dict(client_id=int(cid),client_secret=secret,grant_type='client_credentials',scope='public'))
            self.token=data['access_token']; self.expiry=time.monotonic()+max(0,data['expires_in']-60)
        return self.token
    def fetch_avatars(self, ids):
        """Use the official user records, not guessed CDN image URLs."""
        ids = list(dict.fromkeys(ids))
        if not 1 <= len(ids) <= 50 or any(type(i) is not int or i <= 0 for i in ids):
            raise InputError('Request between 1 and 50 valid osu! user IDs.')
        query = urlencode([('ids[]', i) for i in ids])
        data = request('https://osu.ppy.sh/api/v2/users?' + query, token=self.access_token())
        users = data.get('users')
        if not isinstance(users, list):
            raise InputError('Invalid osu! user response.')
        avatars = dict.fromkeys(ids)
        for user in users:
            if not isinstance(user, dict) or type(user.get('id')) is not int or user['id'] not in avatars:
                continue
            url = user.get('avatar_url')
            if valid_avatar_url(url): avatars[user['id']] = url
        return avatars

    def fetch_rank(self, pid, mode):
        if type(pid) is not int or pid <= 0 or mode not in MODES:
            raise InputError('Invalid osu! user ID or game mode.')
        data = request(f'https://osu.ppy.sh/api/v2/users/{pid}/{mode}?key=id', token=self.access_token())
        stats = data.get('statistics')
        if data.get('id') != pid or not isinstance(stats, dict):
            raise InputError('Invalid osu! user statistics response.')
        def rank(value):
            return value if type(value) is int and value > 0 else None
        return {'global_rank':rank(stats.get('global_rank')), 'country_rank':rank(stats.get('country_rank'))}

    def fetch(self, value):
        mid=match_id(value); events={}; users={}; before=None; match=None
        for _ in range(50):
            params={'limit':100}
            if before is not None: params['before']=before
            page=request(f'https://osu.ppy.sh/api/v2/matches/{mid}?'+urlencode(params),token=self.access_token())
            if match is None:
                match=page['match']
                if match['id']!=mid: raise InputError('Unexpected match ID from osu!.')
                if not match.get('end_time'): raise InputError('The lobby is still open. Import after it closes to avoid incomplete records.')
            for u in page['users']: users.setdefault(u['id'],u)
            batch=page['events']
            for e in batch: events.setdefault(e['id'],e)
            if not batch: raise InputError('Incomplete match event history from osu!.')
            oldest=min(e['id'] for e in batch)
            if oldest<=page['first_event_id']: return normalize(match, list(events.values()), users)
            if before is not None and oldest>=before: raise InputError('Match pagination stalled; no partial import was saved.')
            before=oldest
        raise InputError('Match exceeds 50 pages; no partial import was saved.')


def timestamp(value):
    t=datetime.fromisoformat(value.replace('Z','+00:00'))
    if t.tzinfo is None: raise ValueError('Missing timezone')
    return t.astimezone(timezone.utc).isoformat()


def normalize(match, events, users):
    games=[]; seen=set()
    for event in sorted(events,key=lambda e:e['id']):
        g=event.get('game')
        if not g or g['id'] in seen: continue
        seen.add(g['id'])
        bm=g.get('beatmap') or {}; bs=bm.get('beatmapset') or {}
        name=' — '.join(filter(None,[bs.get('title'),bm.get('version')])) or f"Beatmap {g.get('beatmap_id','unknown')}"
        row=dict(id=g['id'],beatmap_id=g.get('beatmap_id') or bm.get('id'),title=name,reason=None,raw=g)
        try:
            if not g.get('end_time'): raise ValueError('Unfinished map')
            row['ended_at']=timestamp(g['end_time']); row['day']=row['ended_at'][:10]
            mode=g.get('mode')
            if mode is None:
                n=g.get('mode_int'); mode=MODES[n] if type(n) is int and 0<=n<4 else None
            if mode not in MODES: raise ValueError('Unknown game mode')
            row['mode']=mode
            if g.get('scoring_type') not in ('score','scorev2'): raise ValueError('Only Score and ScoreV2 are supported')
            scores=g.get('scores') or []; players=[]
            for s in scores:
                i=s['user_id']; score=s['score']
                if type(i) is not int or i<=0 or type(score) is not int or score<0: raise ValueError('Invalid score data')
                u=users.get(i,{})
                players.append(dict(id=i,name=u.get('username') or f'User {i}',country=u.get('country_code') or '',avatar_url=u.get('avatar_url') if valid_avatar_url(u.get('avatar_url')) else None,score=score,team=(s.get('match') or {}).get('team'),raw=s))
            if len({p['id'] for p in players})!=len(players): raise ValueError('Duplicate player scores')
            if g.get('team_type')=='head-to-head' and len(players)==2:
                sides=[[p] for p in sorted(players,key=lambda p:p['id'])]
            elif g.get('team_type')=='team-vs':
                sides=[[p for p in players if p['team']==t] for t in ('red','blue')]
                if not sides[0] or len(sides[0])!=len(sides[1]) or sum(map(len,sides))!=len(players): raise ValueError('Missing, unequal or invalid team scores')
                if len(sides[0])==1: sides.sort(key=lambda side:side[0]['id'])
            else: raise ValueError('Not a supported 1v1 or team-versus game')
            totals=[sum(p['score'] for p in side) for side in sides]
            if not any(totals): raise ValueError('Both sides have zero score')
            row.update(sides=sides,totals=totals,format='1v1' if len(sides[0])==1 else 'team',winner=None if totals[0]==totals[1] else int(totals[1]>totals[0]))
        except (KeyError, TypeError, ValueError) as e:
            row['reason']=str(e).strip("'") or 'Invalid game data'
        games.append(row)
    return dict(id=match['id'],name=match['name'],start=timestamp(match['start_time']),end=timestamp(match['end_time']),games=games)


def select_games(preview, selected):
    if not isinstance(selected,list) or not selected or any(type(i) is not int for i in selected) or len(set(selected))!=len(selected): raise InputError('Select at least one valid map, without duplicates.')
    eligible={g['id']:g for g in preview['games'] if not g['reason']}
    if not set(selected)<=eligible.keys(): raise InputError('Selection contains an unavailable map.')
    games=[g for g in preview['games'] if g['id'] in selected]
    if len({(g['mode'],g['format']) for g in games})!=1: raise InputError('Select maps of one game mode and format.')
    affiliations={}
    for g in games:
        for idx,side in enumerate(g['sides']):
            for p in side:
                if p['id'] in affiliations and affiliations[p['id']]!=idx: raise InputError('A player switched sides. Exclude unrelated maps or side switches.')
                affiliations[p['id']]=idx
    if games[0]['format']=='1v1' and len(affiliations)!=2: raise InputError('A 1v1 match must contain the same two players on all selected maps.')
    return games
