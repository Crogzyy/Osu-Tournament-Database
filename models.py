"""SQLAlchemy Core schema; compatible with the original v0.1 SQLite file."""
from sqlalchemy import Boolean, false, Column, ForeignKey, Index, Integer, MetaData, Table, Text

metadata = MetaData()
players = Table('players', metadata,
    Column('id', Integer, primary_key=True), Column('name', Text, nullable=False),
    Column('country', Text, nullable=False))
matches = Table('matches', metadata,
    Column('id', Integer, primary_key=True), Column('name', Text, nullable=False),
    Column('tournament', Text, nullable=False), Column('start', Text, nullable=False),
    Column('end', Text, nullable=False), Column('mode', Text, nullable=False),
    Column('format', Text, nullable=False), Column('score_a', Integer, nullable=False),
    Column('score_b', Integer, nullable=False), Column('source', Text, nullable=False))
maps = Table('maps', metadata,
    Column('id', Integer, primary_key=True),
    Column('match_id', Integer, ForeignKey('matches.id'), nullable=False),
    Column('day', Text, nullable=False), Column('title', Text, nullable=False),
    Column('data', Text, nullable=False))
Index('maps_match', maps.c.match_id)
scores = Table('scores', metadata,
    Column('map_id', Integer, ForeignKey('maps.id'), primary_key=True),
    Column('player_id', Integer, ForeignKey('players.id'), primary_key=True),
    Column('side', Integer, nullable=False), Column('score', Integer, nullable=False))

brackets = Table('brackets', metadata,
    Column('tournament', Text, primary_key=True), Column('size', Integer, nullable=False),
    Column('third_place', Boolean, nullable=False, server_default=false()),
    Column('losers_bracket', Boolean, nullable=False, server_default=false()))
bracket_slots = Table('bracket_slots', metadata,
    Column('tournament', Text, ForeignKey('brackets.tournament', ondelete='CASCADE'), primary_key=True),
    Column('round_size', Integer, primary_key=True), Column('slot', Integer, primary_key=True),
    Column('match_id', Integer, ForeignKey('matches.id', ondelete='CASCADE'), nullable=False, unique=True))

match_lobbies = Table('match_lobbies', metadata,
    Column('lobby_id', Integer, primary_key=True),
    Column('match_id', Integer, ForeignKey('matches.id', ondelete='CASCADE'), nullable=False))
Index('match_lobbies_match', match_lobbies.c.match_id)
