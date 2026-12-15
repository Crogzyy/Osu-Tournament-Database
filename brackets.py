"""Manual placement with derived winner/loser feeder ordering. Scores are never rewritten."""
from sqlalchemy import select, insert, update, delete
from models import brackets, bracket_slots, matches
from osu import InputError

SIZES = (16,32,64,128)
THIRD = 1000
LOWER = 1000
GRAND = 1100
RESET = 1101


def rounds(size):
    result=[]
    while size>=2:
        result.append(size); size//=2
    return result


def round_label(r, double=False):
    if r==THIRD: return 'Third place match'
    if r==GRAND: return 'Grand finals'
    if r==RESET: return 'Grand finals reset (if needed)'
    if r>LOWER: return f'Losers R{r-LOWER}'
    label={8:'Quarterfinals',4:'Semifinals',2:'Finals'}.get(r,f'RO{r}')
    return f'Upper {label}' if double else label


def layout(size, third=False, double=False):
    if not size: return []
    result=[dict(id=r,label=round_label(r,double),section='upper',slots=r//2) for r in rounds(size)]
    if third: result.append(dict(id=THIRD,label=round_label(THIRD),section='third',slots=1))
    if double:
        for i in range(1,2*(size.bit_length()-2)+1):
            count=size//(2**((i+1)//2+1))
            result.append(dict(id=LOWER+i,label='Losers finals' if i==2*(size.bit_length()-2) else round_label(LOWER+i),section='lower',slots=count))
        result.extend(dict(id=r,label=round_label(r),section='finals',slots=1) for r in (GRAND,RESET))
    return result


def feeders(size, r, slot):
    """Return ordered (round, slot, outcome) sources. Adjacent upper drops cross in lower even rounds."""
    if r==THIRD: return [(4,1,'loser'),(4,2,'loser')]
    last=LOWER+2*(size.bit_length()-2)
    if r in (GRAND,RESET): return [(2,1,'winner'),(last,1,'winner')]
    if r>LOWER:
        i=r-LOWER
        if i==1: return [(size,2*slot-1,'loser'),(size,2*slot,'loser')]
        if i%2: return [(r-1,2*slot-1,'winner'),(r-1,2*slot,'winner')]
        upper=size//(2**(i//2))
        # Cross the incoming upper losses when there is more than one slot.
        drop=((slot-1)^1)+1 if upper//2>1 else slot
        return [(r-1,slot,'winner'),(upper,drop,'loser')]
    if r==size: return []
    return [(r*2,2*slot-1,'winner'),(r*2,2*slot,'winner')]


def read_bracket(c, name):
    row=c.execute(select(brackets).where(brackets.c.tournament==name)).mappings().first()
    size=row['size'] if row else None
    third=bool(row and row['third_place']); double=bool(row and row['losers_bracket'])
    details=layout(size,third,double)
    for d in details:
        d['feeders']=[[dict(round_id=r,slot=s,outcome=o) for r,s,o in feeders(size,d['id'],slot)] for slot in range(1,d['slots']+1)]
    placements=[dict(r) for r in c.execute(select(bracket_slots.c.round_size,bracket_slots.c.slot,bracket_slots.c.match_id).join(matches,matches.c.id==bracket_slots.c.match_id).where(bracket_slots.c.tournament==name,matches.c.tournament==name)).mappings()]
    return {'size':size,'third_place':third,'losers_bracket':double,'rounds':[d['id'] for d in details], 'round_details':details,'placements':placements}


def configure(db,name,size,third_place=None,losers_bracket=None):
    if not name or size not in SIZES: raise InputError('Select a named tournament and RO16, RO32, RO64 or RO128.')
    with db.engine.begin() as c:
        c.exec_driver_sql('BEGIN IMMEDIATE')
        if not c.execute(select(matches.c.id).where(matches.c.tournament==name).limit(1)).first():
            raise InputError('Tournament not found.')
        current=read_bracket(c,name)
        third=current['third_place'] if third_place is None else third_place
        double=current['losers_bracket'] if losers_bracket is None else losers_bracket
        if type(third) is not bool or type(double) is not bool or (third and double):
            raise InputError('Choose either a third-place match or a losers bracket. Double elimination determines third place in the losers final.')
        if current['size'] and current['size']!=size and current['placements']:
            raise InputError('Clear placed matches before changing the bracket size.')
        valid={d['id']:d['slots'] for d in layout(size,third,double)}
        if any(p['round_size'] not in valid or p['slot']>valid[p['round_size']] for p in current['placements']):
            raise InputError('Clear matches from the rounds being disabled first. Imported matches will not be deleted.')
        values=dict(size=size,third_place=third,losers_bracket=double)
        if current['size'] is None: c.execute(insert(brackets).values(tournament=name,**values))
        else: c.execute(update(brackets).where(brackets.c.tournament==name).values(**values))
        return read_bracket(c,name)


def place(db,name,round_size,slot,mid,expected):
    if not name: raise InputError('Select a named tournament.')
    with db.engine.begin() as c:
        c.exec_driver_sql('BEGIN IMMEDIATE')
        current=read_bracket(c,name)
        valid={d['id']:d['slots'] for d in current['round_details']}
        if round_size not in valid or not 1<=slot<=valid[round_size]: raise InputError('Invalid bracket slot.')
        where=(bracket_slots.c.tournament==name,bracket_slots.c.round_size==round_size,bracket_slots.c.slot==slot)
        old=c.execute(select(bracket_slots.c.match_id).where(*where)).scalar_one_or_none()
        if old!=expected: raise InputError('Bracket slot changed. Reload the tournament and try again.')
        if mid is not None:
            if not c.execute(select(matches.c.id).where(matches.c.id==mid,matches.c.tournament==name)).first():
                raise InputError('Choose a match from this tournament.')
            if any(p['match_id']==mid and (p['round_size'],p['slot'])!=(round_size,slot) for p in current['placements']):
                raise InputError('This match already occupies another slot. Clear that slot before moving it.')
        if old!=mid:
            c.execute(delete(bracket_slots).where(*where))
            if mid is not None: c.execute(insert(bracket_slots).values(tournament=name,round_size=round_size,slot=slot,match_id=mid))
        return read_bracket(c,name)


def display_order(bracket, match_rows):
    """Derive presentation order from feeder results; never mutate recorded sides."""
    by_id={m['id']:m for m in match_rows}
    placed={(p['round_size'],p['slot']):by_id.get(p['match_id']) for p in bracket['placements']}
    for (r,slot), match in placed.items():
        if match is None: continue
        match['bracket_order']=[0,1]; match['bracket_warning']=None
        rosters=[{p['player_id'] for p in side} for side in match['sides']]
        expected=[]; warnings=[]
        for fr,fs,outcome in feeders(bracket['size'],r,slot):
            feeder=placed.get((fr,fs))
            label=f'{round_label(fr,bracket.get("losers_bracket",False))} match {fs}'
            if feeder is None:
                expected.append(None); continue
            if feeder['score_a']==feeder['score_b']:
                expected.append(None); warnings.append(f'Feeder {label} is drawn'); continue
            side=int(feeder['score_b']>feeder['score_a'])
            if outcome=='loser': side=1-side
            ids={p['player_id'] for p in feeder['sides'][side]}
            candidates=[i for i,roster in enumerate(rosters) if ids & roster]
            if len(candidates)!=1 or feeder['format']!=match['format'] or feeder['mode']!=match['mode']:
                expected.append(None); warnings.append(f'Feeder {label} {outcome} cannot be identified uniquely')
            else: expected.append(candidates[0])
        if len(expected)==2:
            if expected[0] is not None and expected[0]==expected[1]: warnings.append('Both feeder results match the same side')
            elif expected[0] is not None: match['bracket_order']=[expected[0],1-expected[0]]
            elif expected[1] is not None: match['bracket_order']=[1-expected[1],expected[1]]
        if r==RESET:
            final=placed.get((GRAND,1)); upper=placed.get((2,1))
            if final and upper and final['score_a']!=final['score_b'] and upper['score_a']!=upper['score_b']:
                upper_ids={p['player_id'] for p in upper['sides'][int(upper['score_b']>upper['score_a'])]}
                hits=[i for i,side in enumerate(final['sides']) if upper_ids & {p['player_id'] for p in side}]
                if hits==[int(final['score_b']>final['score_a'])]: warnings.append('Upper champion won grand finals; a reset is normally unnecessary')
        if warnings: match['bracket_warning']='; '.join(warnings)
