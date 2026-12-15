"""Match preview and import workflow."""
import secrets, time, threading
from osu import Client, InputError, RemoteBlocked, match_id, MODES
from analytics import tournament_list, tournament_detail, player_report
from db import public_game
from profile_cache import ProfileCache
from merges import combine_lobbies, selected_games

class Application:
    def __init__(self,db):
        self.db=db; self.client=Client(); self.previews={}; self.lock=threading.Lock(); self.fetch_lock=threading.Lock()
        self.cache=ProfileCache(db.path)

    def overview(self):
        result=self.db.overview()
        keys=self.cache.keys()
        for row in result['leaderboard']:
            pid=str(row['player_id']); country=row['country'].upper()
            row['avatar_url']=f'/media/avatar/{pid}' if ('avatar',pid) in keys else None
            row['flag_url']=f'/media/flag/{country}' if ('flag',country) in keys else None
        a,f=self.cache.pending(self.db.player_profiles())
        result['profile_images_missing']=len(a)+len(f)
        return result

    def match_detail(self, mid):
        result = self.db.detail(mid)
        keys = self.cache.keys()
        for game in result['games']:
            for roster in game['sides']:
                for player in roster:
                    player['player_id'] = player['id']
                    # Never expose a remote image URL on match detail reads.
                    self.add_images(player, keys)
        return result

    def tournaments(self):
        return tournament_list(self.db)

    def tournament(self,name,round_filter="all"):
        result=tournament_detail(self.db,name,round_filter)
        keys=self.cache.keys()
        for match in result['matches']:
            for side in match['sides']:
                for player in side: self.add_images(player,keys)
        for board in result['maps']:
            for row in board['scores']+board['history']:
                self.add_images(row,keys)
                for opponent in row['opponents']: self.add_images(opponent,keys)
        return result

    @staticmethod
    def add_images(row,keys):
        pid=str(row['player_id']); country=row['country'].upper()
        row['avatar_url']=f'/media/avatar/{pid}' if ('avatar',pid) in keys else None
        row['flag_url']=f'/media/flag/{country}' if ('flag',country) in keys else None

    def player(self,pid):
        result=player_report(self.db,pid)
        p=result['player']; p['player_id']=p['id']; keys=self.cache.keys(); self.add_images(p,keys)
        for match in result['history']:
            for row in match['opponents']+match['teammates']: self.add_images(row,keys)
        result['ranks']=self.cache.ranks(pid)
        result['ratings']=[r for r in self.db.overview()['leaderboard'] if r['player_id']==pid]
        return result

    def sync_rank(self,pid,mode,stale_hours=24):
        if mode not in MODES or not any(p['id']==pid for p in self.db.player_profiles()):
            raise InputError('Invalid local player or game mode.')
        with self.fetch_lock:
            return self.cache.sync_rank(pid,mode,self.client,stale_seconds=stale_hours*3600)

    def sync_profiles(self):
        with self.fetch_lock:
            return self.cache.sync(self.db.player_profiles(),self.client)


    def sync_visible_ranks(self, ids, mode, limit=10, stale_hours=24):
        if mode not in MODES:
            raise InputError('Invalid game mode.')
        ids=[] if ids is None else [int(i) for i in ids]
        local={p['id'] for p in self.db.player_profiles()}
        selected=[]
        for pid in ids:
            if pid in local and pid not in selected:
                selected.append(pid)
        if not selected:
            raise InputError('Select at least one valid local player.')
        with self.fetch_lock:
            return self.cache.sync_ranks(selected,mode,self.client,limit=limit,stale_seconds=max(3600,int(stale_hours*3600)))

    def rank_sync_meta(self, ids, mode, stale_hours=24):
        if mode not in MODES:
            raise InputError('Invalid game mode.')
        ids=[] if ids is None else [int(i) for i in ids]
        local={p['id'] for p in self.db.player_profiles()}
        selected=[]
        for pid in ids:
            if pid in local and pid not in selected:
                selected.append(pid)
        return self.cache.rank_sync_meta(selected,mode,max(3600,int(stale_hours*3600)))
    def avatars(self, ids):
        keys=self.cache.keys()
        return {'avatars': {i:f'/media/avatar/{i}' if ('avatar',str(i)) in keys else None for i in ids}}

    def preview(self,link):
        mid=match_id(link)
        if self.db.has(mid): raise InputError('This lobby has already been imported.')
        with self.fetch_lock:
            self.cache.check_pause()
            try: data=self.client.fetch(mid)
            except RemoteBlocked as exc:
                self.cache.pause(exc.seconds)
                raise
        return self.store_preview(data)

    def preview_merge(self, links):
        ids=[match_id(link) for link in links]
        if len(set(ids))!=len(ids) or not 2<=len(ids)<=5:
            raise InputError('Select two to five different lobbies.')
        with self.fetch_lock:
            if any(self.db.has(mid) for mid in ids):
                raise InputError('A source lobby has already been imported. Merge only new lobbies.')
            self.cache.check_pause()
            try:
                lobbies=[self.client.fetch(mid) for mid in ids]
            except RemoteBlocked as exc:
                self.cache.pause(exc.seconds)
                raise
        return self.store_preview(combine_lobbies(lobbies))

    def merge_summary(self,body):
        with self.lock:
            item=self.previews.get(body['token'])
            if not item or item[0]<=time.monotonic(): raise InputError('Preview expired. Preview the match again.')
            if not item[1].get('lobbies'): raise InputError('Not a merged lobby preview.')
            games=selected_games(item[1],body['selected'])
            sides=[{},{}]
            for g in games:
                for idx, roster in enumerate(g['sides']):
                    for p in roster: sides[idx][p['id']]=p['name']
            return {'score_a':sum(g['winner']==0 for g in games),'score_b':sum(g['winner']==1 for g in games),'draws':sum(g['winner'] is None for g in games),'sides':[list(side.values()) for side in sides]}

    def store_preview(self,data):
        with self.lock:
            now=time.monotonic(); self.previews={k:v for k,v in self.previews.items() if v[0]>now}
            if len(self.previews)>=20: self.previews.pop(next(iter(self.previews)))
            token=secrets.token_urlsafe(32); self.previews[token]=(now+1800,data)
        return {**data,'games':[public_game(g) for g in data['games']], 'token':token}
    def save(self,body):
        token=body.get('token')
        if not isinstance(token,str): raise InputError('Preview this match first.')
        with self.lock:
            item=self.previews.get(token)
            if not item or item[0]<=time.monotonic(): raise InputError('Preview expired. Preview the match again.')
            mid=self.db.save(item[1],body.get('selected'),body.get('tournament',''))
            # Reuse official avatar URLs supplied in match payloads, when available.
            selected=set(body['selected'])
            urls={p['id']:p.get('avatar_url') for g in item[1]['games'] if g['id'] in selected for side in g['sides'] for p in side}
            del self.previews[token]
            try: self.cache.remember(urls)
            except Exception:
                import logging
                logging.exception('Match saved; optional profile cache update failed')
        return {'id':mid}

