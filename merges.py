"""Combine closed lobby previews, retaining every source lobby and game ID."""
from copy import deepcopy
from osu import InputError, select_games


def combine_lobbies(lobbies):
    if not 2 <= len(lobbies) <= 5 or len({p['id'] for p in lobbies}) != len(lobbies):
        raise InputError('Select two to five different lobbies.')
    lobbies = sorted(lobbies, key=lambda p: (p['start'], p['id']))
    games = []
    seen = set()
    for p in lobbies:
        for g in p['games']:
            if g['id'] in seen:
                raise InputError('Duplicate game ID across lobbies; merge cancelled.')
            seen.add(g['id'])
            games.append({**g, 'source_lobby_id': p['id']})
    games.sort(key=lambda g: (g.get('ended_at', ''), g['id']))
    return dict(id=lobbies[0]['id'], name=lobbies[0]['name'], start=min(p['start'] for p in lobbies),
                end=max(p['end'] for p in lobbies), lobby_ids=[p['id'] for p in lobbies],
                lobbies=[{k:p[k] for k in ('id','name','start','end')} for p in lobbies], games=games)


def selected_games(preview, selected):
    if not preview.get('lobbies'):
        return select_games(preview, selected)
    if not isinstance(selected,list) or not selected or any(type(i) is not int for i in selected) or len(set(selected)) != len(selected):
        raise InputError('Select valid maps without duplicates.')
    eligible = {g['id'] for g in preview['games'] if not g['reason']}
    if not set(selected) <= eligible:
        raise InputError('Selection contains an unavailable map.')
    selected_set=set(selected)
    aligned=[]
    known={}
    rules=None
    for lobby in preview['lobbies']:
        games=[g for g in preview['games'] if g['source_lobby_id']==lobby['id'] and g['id'] in selected_set]
        if not games:
            raise InputError(f"Select at least one official map from lobby #{lobby['id']}.")
        games=deepcopy(select_games({'games':games},[g['id'] for g in games]))
        current_rules={(g['mode'],g['format'],g['raw'].get('scoring_type')) for g in games}
        if len(current_rules)!=1 or (rules is not None and current_rules!=rules):
            raise InputError('Merged maps must use the same mode, format and scoring system.')
        rules=current_rules
        local={p['id']:s for g in games for s,roster in enumerate(g['sides']) for p in roster}
        if known:
            directions={known[pid]^s for pid,s in local.items() if pid in known}
            if len(directions)!=1:
                raise InputError('Cannot safely align these lobbies: players changed teams or no shared players identify the sides.')
            flip=directions.pop()
            if flip:
                for g in games:
                    g['sides'].reverse();g['totals'].reverse()
                    if g['winner'] is not None: g['winner']=1-g['winner']
                local={pid:1-s for pid,s in local.items()}
        known.update(local)
        aligned.extend(games)
    aligned.sort(key=lambda g:(g.get('ended_at',''),g['id']))
    # Validate the final consistent affiliation and same two players in 1v1.
    return select_games({'games':aligned},[g['id'] for g in aligned])
