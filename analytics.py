"""Read-only tournament and player reports from selected, imported maps."""
import json
import re
import unicodedata
from statistics import mean, median, pstdev
from collections import defaultdict
from sqlalchemy import select, func
from models import players, matches, maps, scores
from db import MATCH_COLUMNS
from osu import InputError
from brackets import read_bracket, display_order


def tournament_list(db):
    with db.engine.begin() as c:
        c.exec_driver_sql('BEGIN')
        rows = c.execute(select(matches.c.tournament, matches.c.id, matches.c.mode, matches.c.start, matches.c.end,
            func.count(maps.c.id).label('map_count')).outerjoin(maps, maps.c.match_id == matches.c.id)
            .group_by(matches.c.id)).mappings()
        groups = {}
        for r in rows:
            name = r['tournament']
            g = groups.setdefault(name, dict(name=name, matches=0, maps=0, modes=set(), start=r['start'], end=r['end']))
            g['matches'] += 1; g['maps'] += r['map_count']; g['modes'].add(r['mode'])
            g['start'] = min(g['start'], r['start']); g['end'] = max(g['end'], r['end'])
    return sorted(({**g, 'modes':sorted(g['modes'])} for g in groups.values()), key=lambda g:(not bool(g['name']), g['name'].casefold(),g['name']))


def mods_list(value):
    if not isinstance(value, list): return None
    result = []
    for m in value:
        if isinstance(m, str): result.append(m.upper())
        elif isinstance(m, dict) and isinstance(m.get('acronym'), str):
            label = m['acronym'].upper()
            if m.get('settings'): label += ' '+json.dumps(m['settings'],sort_keys=True,separators=(',',':'))
            result.append(label)
        else: return None
    return result


def score_mods(game, player):
    gm = mods_list((game.get('raw') or {}).get('mods'))
    pm = mods_list((player.get('raw') or {}).get('mods'))
    # Keep effective mods on each score; do not label missing metadata as NM.
    known = sorted(set((gm or [])+(pm or []))-{'NM'})
    return ' '.join('+' + m for m in known) + (' · unknown' if gm is None or pm is None else '') if known else ('Unknown' if gm is None or pm is None else 'NM')


def identity(p, player_rows):
    row=player_rows.get(p['id'],p)
    return dict(player_id=p['id'],name=row['name'],country=row.get('country',''))


def summarize_scores(rows):
    values=[r['score'] for r in rows]
    return dict(attempts=len(values), average=mean(values), median=median(values), minimum=min(values), maximum=max(values), deviation=pstdev(values))


def positive_id(value):
    """Treat integer and decimal-string IDs as the same identifier."""
    if type(value) is int and value > 0:
        return value
    if isinstance(value, str) and re.fullmatch(r'[0-9]{1,19}', value.strip()):
        return int(value) or None
    return None


def clean_label(value):
    if not isinstance(value, str):
        return ''
    return ' '.join(unicodedata.normalize('NFC', value).split()).casefold()


def map_identity(g):
    raw = g.get('raw') or {}
    bm = raw.get('beatmap') or {}
    bs = bm.get('beatmapset') or raw.get('beatmapset') or {}
    bid = next((v for v in (positive_id(g.get('beatmap_id')), positive_id(raw.get('beatmap_id')), positive_id(bm.get('id'))) if v), None)
    title, version = clean_label(bs.get('title')), clean_label(bm.get('version'))
    if not (title and version):
        # The old importer saves title and difficulty joined by an em dash.
        parts = (g.get('title') or '').rsplit(' — ', 1)
        if len(parts) == 2:
            title, version = map(clean_label, parts)
    fingerprint = (title, version) if title and version else None
    scoring = raw.get('scoring_type') or g.get('scoring_type') or 'Unknown'
    return bid, fingerprint, clean_label(bs.get('artist')), g['mode'], scoring


def map_keys(games):
    """Reconcile local tournament map aliases before applying round filters.

    Full song+difficulty matches can represent reuploaded tournament charts.
    Known conflicting artists and contradictory metadata on one ID are not
    guessed. Preserve source IDs on scores; no stored records are rewritten.
    """
    info = {g['id']: map_identity(g) for g in games}
    artists = defaultdict(set)
    for bid, fp, artist, mode, scoring in info.values():
        if fp and artist:
            artists[(fp, mode, scoring)].add(artist)
    fingerprints = {}
    by_id = defaultdict(set)
    for gid, (bid, fp, artist, mode, scoring) in info.items():
        if fp:
            known = artists[(fp, mode, scoring)]
            if not artist and len(known) > 1:
                continue
            artist = artist or next(iter(known), '')
            signature = (fp, artist, mode, scoring)
            fingerprints[gid] = signature
            if bid is not None:
                by_id[(bid, mode, scoring)].add(signature)
    aliases = defaultdict(set)
    for id_key, signatures in by_id.items():
        if len(signatures) == 1:
            aliases[next(iter(signatures))].add(id_key[0])
    result = {}
    for gid, (bid, fp, artist, mode, scoring) in info.items():
        signature = fingerprints.get(gid)
        if bid is not None:
            id_signatures = by_id[(bid, mode, scoring)]
            # Same verified ID always stays together, including older rows with no metadata.
            signature = next(iter(id_signatures)) if len(id_signatures) == 1 else None
            canonical = min(aliases[signature]) if signature is not None else bid
        elif signature is not None:
            candidates = aliases[signature]
            canonical = min(candidates) if candidates else 'title:' + json.dumps(signature[:2], ensure_ascii=False, separators=(',', ':'))
        else:
            canonical = f'game:{gid}'
        result[gid] = ((canonical, mode, scoring), bid)
    return result


def tournament_detail(db, name, round_filter="all"):
    with db.engine.begin() as c:
        c.exec_driver_sql('BEGIN')
        match_rows = [dict(r) for r in c.execute(select(*MATCH_COLUMNS).where(matches.c.tournament==name).order_by(matches.c.end.desc(),matches.c.id.desc())).mappings()]
        if not match_rows: raise InputError('Tournament not found.')
        records = c.execute(select(maps.c.match_id,maps.c.data).join(matches,matches.c.id==maps.c.match_id).where(matches.c.tournament==name)).all()
        player_rows = {r['id']:dict(r) for r in c.execute(select(players)).mappings()}
        bracket=read_bracket(c,name)
    round_by_match={p['match_id']:p['round_size'] for p in bracket['placements']}
    if round_filter not in ('all','unassigned',*[str(r) for r in bracket['rounds']]):
        raise InputError('Invalid round for this tournament.')
    rosters=defaultdict(lambda:[{},{}])
    groups={}; participants=set(); map_ids_by_match=defaultdict(set)
    decoded = [(mid, json.loads(payload)) for mid, payload in records]
    keys = map_keys([g for _, g in decoded])
    for mid, g in decoded:
        map_ids_by_match[mid].add(g['id'])
        for side, roster in enumerate(g['sides']):
            for p in roster:
                participants.add(p['id']); rosters[mid][side][p['id']]=identity(p,player_rows)
        if round_filter!='all' and (str(round_by_match.get(mid,'unassigned'))!=round_filter): continue
        key, bid = keys[g['id']]; scoring=key[2]
        group=groups.setdefault(key,dict(beatmap_id=key[0] if type(key[0]) is int else None,title=g['title'],mode=g['mode'],scoring=scoring,game_ids=set(),source_ids=set(),attempts=0,best={},history=[]))
        if bid is not None: group['source_ids'].add(bid)
        for side, roster in enumerate(g['sides']):
            for p in roster:
                pid=p['id']; participants.add(pid)
                mods=score_mods(g,p)
                group['game_ids'].add(g['id']); group['attempts']+=1
                r=dict(player_id=pid,name=player_rows[pid]['name'],country=player_rows[pid]['country'],score=p['score'],mods=mods,beatmap_id=bid,match_id=mid,game_id=g['id'],date=g.get('ended_at',g['day']))
                r['opponents']=[identity(o,player_rows) for o in g['sides'][1-side]]
                group['history'].append(r.copy())
                previous=group['best'].get(pid)
                if previous is None or (r['score'],-r['game_id'])>(previous['score'],-previous['game_id']): group['best'][pid]=r
    boards=[]
    for key,g in groups.items():
        history=sorted(g['history'],key=lambda r:(r['date'],r['game_id'],r['player_id']))
        by_player=defaultdict(list)
        for row in history: by_player[row['player_id']].append(row)
        best=sorted(g['best'].values(),key=lambda r:(-r['score'],r['player_id']))
        last_score=None; rank=0
        for i,row in enumerate(best,1):
            if row['score']!=last_score: rank=i; last_score=row['score']
            row['rank']=rank
            attempts=by_player[row['player_id']]
            row['stats']=summarize_scores(attempts) | {'change':attempts[-1]['score']-attempts[0]['score'] if len(attempts)>1 else None}
        boards.append({k:v for k,v in g.items() if k not in ('best','game_ids','history','source_ids')} | {'key':json.dumps(key,separators=(',',':')),'plays':len(g['game_ids']),'beatmap_ids':sorted(g['source_ids']),'scores':best,'history':history,'stats':summarize_scores(history)})
    boards.sort(key=lambda g:(g['title'].casefold(),g['mode'],g['scoring'],g['key']))
    for m in match_rows:
        m['map_count']=len(map_ids_by_match[m['id']]); m['round_size']=round_by_match.get(m['id']); m['sides']=[list(side.values()) for side in rosters[m['id']]]
    display_order(bracket, match_rows)
    return dict(name=name,matches=match_rows,maps=boards,players=len(participants),map_count=len(records),bracket=bracket,round_filter=round_filter)


def player_report(db,pid):
    with db.engine.begin() as c:
        c.exec_driver_sql('BEGIN')
        player=c.execute(select(players).where(players.c.id==pid)).mappings().first()
        if not player: raise InputError('Player not found in the local database.')
        # A player appears only if they actually played a selected map.
        records=c.execute(select(*MATCH_COLUMNS,maps.c.data,scores.c.side).select_from(scores.join(maps,scores.c.map_id==maps.c.id).join(matches,maps.c.match_id==matches.c.id)).where(scores.c.player_id==pid).order_by(matches.c.end.desc(),matches.c.id.desc(),maps.c.id)).mappings()
        history={}
        player_rows={r['id']:dict(r) for r in c.execute(select(players)).mappings()}
        for r in records:
            g=json.loads(r['data']); side=r['side']
            m=history.setdefault(r['id'],{col.name:r[col.name] for col in MATCH_COLUMNS} | dict(side=side,maps=0,wins=0,losses=0,draws=0,opponents={},teammates={}))
            for opponent in g['sides'][1-side]: m['opponents'][opponent['id']]=identity(opponent,player_rows)
            for teammate in g['sides'][side]:
                if teammate['id']!=pid: m['teammates'][teammate['id']]=identity(teammate,player_rows)
            m['maps']+=1
            m['wins' if g['winner']==side else 'draws' if g['winner'] is None else 'losses']+=1
        result=list(history.values())
    groups={}
    totals=dict(wins=0,losses=0,draws=0,maps=0)
    for m in result:
        for key in ('opponents','teammates'): m[key]=list(m[key].values())
        own,other=(m['score_a'],m['score_b']) if m['side']==0 else (m['score_b'],m['score_a'])
        m.update(own_score=own,opponent_score=other,result='Win' if own>other else 'Loss' if own<other else 'Draw')
        key={'Win':'wins','Loss':'losses','Draw':'draws'}[m['result']]
        totals[key]+=1;totals['maps']+=m['maps']
        group=groups.setdefault(m['tournament'],dict(name=m['tournament'],matches=0,wins=0,losses=0,draws=0,maps=0))
        group['matches']+=1;group[key]+=1;group['maps']+=m['maps']
    return dict(player=dict(player),history=result,tournaments=sorted(groups.values(),key=lambda g:(not bool(g['name']),g['name'].casefold())),totals=totals)
