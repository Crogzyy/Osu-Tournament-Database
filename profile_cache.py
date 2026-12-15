"""Persistent, explicitly synchronized local player images. No network on reads."""
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
import httpx
from osu import InputError, RemoteBlocked, paced_send, valid_avatar_url

MAX_IMAGE = 4 * 1024 * 1024
BATCH_SIZE = 25

def flag_url(code):
    points = '-'.join(format(0x1f1e6 + ord(c) - 65, 'x') for c in code)
    return f'https://osu.ppy.sh/assets/images/flags/{points}.svg'

def download_image(url, kind):
    if not valid_avatar_url(url):
        raise InputError('Invalid osu! image URL.')
    def send():
        with httpx.Client(timeout=15, follow_redirects=False) as client:
            with client.stream('GET', url, headers={'User-Agent':'osu-tournament-db/0.2','Accept':'image/*'}) as response:
                response.raise_for_status()
                mime = response.headers.get('content-type','').split(';')[0].lower().strip()
                allowed = {'image/png','image/jpeg','image/webp','image/gif','image/avif'}
                if kind == 'flag': allowed.add('image/svg+xml')
                if mime not in allowed: raise InputError('Unexpected image type from osu!.')
                data = bytearray()
                for chunk in response.iter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX_IMAGE: raise InputError('Image exceeds the local cache size limit.')
                if not data: raise InputError('Empty image from osu!.')
                return mime, bytes(data)
    try:
        return paced_send(send)
    except httpx.HTTPStatusError as e:
        raise InputError(f'Image unavailable (HTTP {e.response.status_code}).') from None
    except httpx.RequestError:
        raise InputError('Could not download osu! image.') from None

class ProfileCache:
    def __init__(self, db_path):
        self.path = Path(db_path).with_suffix('.profiles.sqlite3')
        with closing(self.connect()) as c, c:
            c.executescript('''CREATE TABLE IF NOT EXISTS images (
                kind TEXT NOT NULL, key TEXT NOT NULL, mime TEXT NOT NULL,
                data BLOB NOT NULL, fetched_at REAL NOT NULL, PRIMARY KEY(kind,key));
                CREATE TABLE IF NOT EXISTS urls (id INTEGER PRIMARY KEY, url TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS ranks (id INTEGER NOT NULL, mode TEXT NOT NULL,
                global_rank INTEGER, country_rank INTEGER, fetched_at REAL NOT NULL, PRIMARY KEY(id,mode));
                CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS failures (kind TEXT NOT NULL, key TEXT NOT NULL,
                retry_at REAL NOT NULL, PRIMARY KEY(kind,key));''')

    def connect(self):
        return sqlite3.connect(self.path, timeout=15)

    def read(self, kind, key):
        with closing(self.connect()) as c:
            return c.execute('SELECT mime,data FROM images WHERE kind=? AND key=?',(kind,str(key))).fetchone()

    def keys(self):
        with closing(self.connect()) as c:
            return set(c.execute('SELECT kind,key FROM images'))

    def remember(self, urls):
        with closing(self.connect()) as c, c:
            c.executemany('INSERT INTO urls(id,url) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET url=excluded.url',
                          [(i,u) for i,u in urls.items() if valid_avatar_url(u)])

    def ranks(self, pid):
        with closing(self.connect()) as c:
            return {mode:dict(global_rank=g,country_rank=r,fetched_at=t) for mode,g,r,t in c.execute('SELECT mode,global_rank,country_rank,fetched_at FROM ranks WHERE id=?',(pid,))}


    def _rank_plan(self, ids, mode, stale_seconds):
        ids=list(dict.fromkeys(ids))
        selected=set(ids); now=time.time()
        with closing(self.connect()) as c:
            rows={i:t for i,t in c.execute('SELECT id,fetched_at FROM ranks WHERE mode=?',(mode,)) if i in selected}
            paused=c.execute("SELECT value FROM state WHERE key='blocked_until'").fetchone()
        missing=[i for i in ids if i not in rows]
        stale=[i for i in ids if i in rows and now-rows[i]>=max(3600,stale_seconds)]
        targets=set(missing+stale)
        cooldown=max(0,int(paused[0]-now+0.999)) if paused and paused[0]>now else 0
        return {'total':len(ids),'fresh':len(ids)-len(targets),'stale':len(stale),'missing':len(missing),'eligible':len(targets),'cooldown_seconds':cooldown}, [i for i in ids if i in targets]

    def rank_sync_meta(self, ids, mode, stale_seconds=86400):
        return self._rank_plan(ids,mode,stale_seconds)[0]

    def sync_ranks(self, ids, mode, client, limit=10, stale_seconds=86400):
        # Caller holds the shared request lock; all eligibility is rechecked server-side.
        meta, targets=self._rank_plan(ids,mode,stale_seconds)
        if not targets:
            return {'saved':0,'skipped':meta['fresh'],'remaining':0,'message':'All selected rank snapshots are fresh. Zero osu! requests sent.'}
        self.check_pause()
        saved=0; error=None
        for pid in targets[:max(1,min(limit,25))]:
            try:
                self.sync_rank(pid,mode,client,stale_seconds=stale_seconds)
                saved+=1
            except InputError as exc:
                error=str(exc); break
        remaining=self.rank_sync_meta(ids,mode,stale_seconds)['eligible']
        message=f'Saved {saved} rank snapshots; skipped {meta["fresh"]} fresh. {remaining} missing or stale.'
        if error: message+=' '+error
        return {'saved':saved,'skipped':meta['fresh'],'remaining':remaining,'message':message,'error':error}

    def sync_rank(self, pid, mode, client, stale_seconds=3600):
        existing=self.ranks(pid).get(mode)
        if existing and time.time()-existing['fetched_at'] < max(3600,stale_seconds):
            return existing
        self.check_pause()
        try:
            rank=client.fetch_rank(pid,mode)
        except RemoteBlocked as exc:
            self.pause(exc.seconds)
            raise
        now=time.time()
        with closing(self.connect()) as c,c:
            c.execute('INSERT OR REPLACE INTO ranks VALUES (?,?,?,?,?)',(pid,mode,rank['global_rank'],rank['country_rank'],now))
        return {**rank,'fetched_at':now}

    def check_pause(self):
        with closing(self.connect()) as c:
            row = c.execute("SELECT value FROM state WHERE key='blocked_until'").fetchone()
        if row and row[0] > time.time():
            raise InputError(f'osu! requests paused; try again in {int(row[0]-time.time())+1} seconds.')

    def pause(self, seconds):
        with closing(self.connect()) as c, c:
            c.execute("INSERT INTO state VALUES ('blocked_until',?) ON CONFLICT(key) DO UPDATE SET value=max(value,excluded.value)",(time.time()+seconds,))

    def pending(self, players):
        keys = self.keys()
        avatars = sorted({str(p['id']) for p in players if ('avatar',str(p['id'])) not in keys}, key=int)
        flags = sorted({p['country'].upper() for p in players if re.fullmatch('[A-Za-z]{2}',p['country'] or '') and ('flag',p['country'].upper()) not in keys})
        return avatars, flags

    def sync(self, players, client):
        avatars, flags = self.pending(players)
        if not avatars and not flags:
            return {'saved':0,'remaining':0,'failed':0,'message':'All player images are already saved locally.'}
        self.check_pause()
        with closing(self.connect()) as c:
            urls = dict(c.execute('SELECT id,url FROM urls'))
            delayed = set(c.execute('SELECT kind,key FROM failures WHERE retry_at>?',(time.time(),)))
        avatars = [a for a in avatars if ('avatar',a) not in delayed][:BATCH_SIZE]
        flags = [f for f in flags if ('flag',f) not in delayed][:BATCH_SIZE]
        saved = failed = 0
        message = ''
        try:
            missing = [int(a) for a in avatars if int(a) not in urls]
            if missing:
                fetched = client.fetch_avatars(missing)
                self.remember(fetched)
                urls.update({i:u for i,u in fetched.items() if valid_avatar_url(u)})
            jobs = [('avatar',a,urls.get(int(a))) for a in avatars] + [('flag',f,flag_url(f)) for f in flags]
            for kind,key,url in jobs:
                try:
                    if not url: raise InputError('Profile image unavailable.')
                    mime, blob = download_image(url,kind)
                    with closing(self.connect()) as c, c:
                        c.execute('INSERT OR REPLACE INTO images VALUES (?,?,?,?,?)',(kind,key,mime,blob,time.time()))
                        c.execute('DELETE FROM failures WHERE kind=? AND key=?',(kind,key))
                    saved += 1
                except RemoteBlocked:
                    raise
                except InputError:
                    failed += 1
                    with closing(self.connect()) as c, c:
                        c.execute('INSERT OR REPLACE INTO failures VALUES (?,?,?)',(kind,key,time.time()+3600))
                        if kind == 'avatar': c.execute('DELETE FROM urls WHERE id=?',(int(key),))
        except RemoteBlocked as exc:
            self.pause(exc.seconds)
            message = str(exc)
        except InputError as exc:
            message = str(exc)
        a,f = self.pending(players)
        remaining = len(a)+len(f)
        if not message:
            message = f'Saved {saved} images locally. {remaining} still missing.'
            if failed: message += ' Failed images can be retried after one hour.'
            elif remaining and not avatars and not flags: message += ' Failed images are in cooldown.'
        return {'saved':saved,'remaining':remaining,'failed':failed,'message':message}
