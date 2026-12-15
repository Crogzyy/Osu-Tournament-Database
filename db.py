"""Transactional persistence through SQLAlchemy, with Alembic-managed schema."""
import json
from threading import Lock
from pathlib import Path
from datetime import datetime, timezone
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event, select, insert, update, delete
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError
from models import players, matches, maps, scores, bracket_slots, match_lobbies
from ratings import replay
from osu import InputError
from merges import selected_games

ROOT = Path(__file__).resolve().parent
MATCH_COLUMNS = [c for c in matches.c if c.name != 'source']

class Database:
    def __init__(self, path):
        self._rating_lock = Lock()
        self._rating_cache = None
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_engine(URL.create('sqlite', database=str(self.path)), connect_args={'timeout':15})
        @event.listens_for(self.engine, 'connect')
        def configure(connection, _):
            connection.execute('PRAGMA foreign_keys=ON')
        try:
            config = Config(str(ROOT/'alembic.ini'))
            with self.engine.begin() as connection:
                connection.exec_driver_sql('BEGIN IMMEDIATE')
                config.attributes['connection'] = connection
                command.upgrade(config, 'head')
        except Exception:
            self.engine.dispose()
            raise

    def close(self):
        self.engine.dispose()

    def has(self, mid):
        with self.engine.connect() as c:
            return c.execute(select(match_lobbies.c.match_id).where(match_lobbies.c.lobby_id == mid)).first() is not None

    def save(self, preview, selected, tournament):
        games = selected_games(preview, selected)
        lobby_ids = preview.get('lobby_ids', [preview['id']])
        if not isinstance(tournament, str) or len(tournament)>200:
            raise InputError('Tournament name must be at most 200 characters.')
        mid = preview['id']
        try:
            with self.engine.begin() as c:
                c.exec_driver_sql('BEGIN IMMEDIATE')
                if c.execute(select(match_lobbies.c.lobby_id).where(match_lobbies.c.lobby_id.in_(lobby_ids))).first():
                    raise InputError('This lobby has already been imported.')
                c.execute(insert(matches).values(id=mid, name=preview['name'], tournament=tournament.strip(), start=preview['start'], end=preview['end'], mode=games[0]['mode'], format=games[0]['format'], score_a=sum(g['winner']==0 for g in games), score_b=sum(g['winner']==1 for g in games), source=json.dumps(preview)))
                c.execute(insert(match_lobbies),[{'lobby_id':lid,'match_id':mid} for lid in lobby_ids])
                for g in games:
                    c.execute(insert(maps).values(id=g['id'], match_id=mid, day=g['day'], title=g['title'], data=json.dumps({**g,'match_id':mid})))
                    for side, roster in enumerate(g['sides']):
                        for p in roster:
                            stmt = sqlite_insert(players).values(id=p['id'], name=p['name'], country=p['country'])
                            c.execute(stmt.on_conflict_do_update(index_elements=[players.c.id], set_={'name':stmt.excluded.name,'country':stmt.excluded.country}))
                            c.execute(insert(scores).values(map_id=g['id'],player_id=p['id'],side=side,score=p['score']))
        except IntegrityError:
            raise InputError('A match or map conflicts with an existing record; nothing was imported.') from None
        return mid

    def assign_tournament(self, mid, tournament, expected):
        if not isinstance(tournament,str) or not isinstance(expected,str) or len(tournament)>200 or len(expected)>200:
            raise InputError('Invalid tournament name.')
        with self.engine.begin() as c:
            c.exec_driver_sql('BEGIN IMMEDIATE')
            row=c.execute(select(matches.c.tournament).where(matches.c.id==mid)).first()
            if row is None: raise InputError('Match is not in the database.')
            if row[0]!=expected: raise InputError('Tournament assignment changed. Reload and try again.')
            if tournament and not c.execute(select(matches.c.id).where(matches.c.tournament==tournament).limit(1)).first():
                raise InputError('Select an existing tournament.')
            if row[0]!=tournament:
                c.execute(delete(bracket_slots).where(bracket_slots.c.match_id==mid))
            c.execute(update(matches).where(matches.c.id==mid).values(tournament=tournament))
        return {'id':mid,'tournament':tournament}

    def player_profiles(self):
        with self.engine.connect() as c:
            return [dict(r) for r in c.execute(select(players)).mappings()]

    def overview(self):
        with self.engine.begin() as c:
            c.exec_driver_sql('BEGIN')
            match_rows = [dict(r) for r in c.execute(select(*MATCH_COLUMNS).order_by(matches.c.end.desc(),matches.c.id.desc())).mappings()]
            source_ids={}
            for lid,mid in c.execute(select(match_lobbies.c.lobby_id,match_lobbies.c.match_id).order_by(match_lobbies.c.lobby_id)):
                source_ids.setdefault(mid,[]).append(lid)
            for m in match_rows: m['lobby_ids']=source_ids.get(m['id'],[m['id']])
            game_payloads = tuple(c.execute(select(maps.c.data).order_by(maps.c.day,maps.c.id)).scalars())
            player_rows = {r['id']:dict(r) for r in c.execute(select(players)).mappings()}
        today = datetime.now(timezone.utc).date()
        with self._rating_lock:
            cached = self._rating_cache
            if cached is None or cached[0] != today or cached[1] != game_payloads:
                cached = (today, game_payloads, replay([json.loads(payload) for payload in game_payloads], today))
                self._rating_cache = cached
            ratings = [dict(row) for row in cached[2]]
        for r in ratings:
            p = player_rows[r['player_id']]
            r.update(name=p['name'],country=p['country'])
        return dict(matches=match_rows,leaderboard=ratings,counts=dict(players=len(player_rows),matches=len(match_rows),maps=len(game_payloads)))

    def detail(self, mid):
        with self.engine.begin() as c:
            c.exec_driver_sql('BEGIN')
            r = c.execute(select(*MATCH_COLUMNS).where(matches.c.id==mid)).mappings().first()
            if not r:
                raise InputError('Match is not in the database.')
            games = [json.loads(x[0]) for x in c.execute(select(maps.c.data).where(maps.c.match_id==mid).order_by(maps.c.id))]
            lids=list(c.execute(select(match_lobbies.c.lobby_id).where(match_lobbies.c.match_id==mid).order_by(match_lobbies.c.lobby_id)).scalars())
        games.sort(key=lambda g:(g.get('ended_at',g['day']),g['id']))
        return dict(match=dict(r) | {'lobby_ids':lids}, games=[public_game(g) for g in games])

def public_game(g):
    return {k:v for k,v in g.items() if k not in ('raw','sides')} | ({'sides':[[{k:v for k,v in p.items() if k!='raw'} for p in s] for s in g['sides']]} if 'sides' in g else {})
