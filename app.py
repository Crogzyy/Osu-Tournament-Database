"""FastAPI local web runner. Launch with python app.py."""
import argparse
import logging
import os
import re
import threading
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, Request, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr
from starlette.exceptions import HTTPException
from starlette.datastructures import MutableHeaders
from db import Database
from osu import InputError, match_id
from service import Application
from brackets import configure, place

ROOT = Path(__file__).resolve().parent

class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    link: StrictStr = Field(min_length=1,max_length=200)

class MergePreviewRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    links: list[StrictStr] = Field(min_length=2,max_length=5)

class ImportRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    token: StrictStr = Field(min_length=1,max_length=128)
    selected: list[StrictInt] = Field(min_length=1,max_length=5000)
    tournament: StrictStr = Field(default='',max_length=200)

class AssignmentRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    tournament: StrictStr = Field(max_length=200)
    expected: StrictStr = Field(max_length=200)


class RankSyncRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ids: list[StrictInt] = Field(min_length=1, max_length=10000)
    mode: StrictStr = Field(min_length=3, max_length=6)
    limit: StrictInt = Field(default=10, ge=1, le=25)
    stale_hours: StrictInt = Field(default=24, ge=1, le=168)


class BracketSetup(BaseModel):
    model_config = ConfigDict(extra='forbid')
    tournament: StrictStr = Field(min_length=1,max_length=200)
    size: StrictInt
    third_place: StrictBool | None = None
    losers_bracket: StrictBool | None = None

class BracketPlacement(BaseModel):
    model_config = ConfigDict(extra='forbid')
    tournament: StrictStr = Field(min_length=1,max_length=200)
    round_size: StrictInt
    slot: StrictInt
    match_id: StrictInt | None = Field(ge=1,le=9223372036854775807)
    expected: StrictInt | None = Field(ge=1,le=9223372036854775807)

def load_env():
    p=ROOT/'.env'
    if p.exists():
        for line in p.read_text(encoding='utf-8-sig').splitlines():
            if line.strip() and not line.lstrip().startswith('#') and '=' in line:
                k,v=line.split('=',1); os.environ.setdefault(k.strip(),v.strip().strip('"').strip("'"))

class LocalSecurityMiddleware:
    """Restrict browser access and bound JSON request size before parsing."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive=receive)
        host = request.headers.get('host', '')
        async def send_secure(message):
            if message['type'] == 'http.response.start':
                headers = MutableHeaders(scope=message)
                headers.update({'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Frame-Options':'DENY','Content-Security-Policy':"default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"})
            if scope['path'].startswith('/media/'):
                if message['type'] == 'http.response.start':
                    headers['Content-Security-Policy'] = "default-src 'none'; sandbox; style-src 'unsafe-inline'"
            await send(message)
        async def reject(message, status):
            await JSONResponse({'error':message},status)(scope,receive,send_secure)
        try:
            parsed = urlsplit('http://'+host)
            valid = parsed.port is not None and host in (f'localhost:{parsed.port}',f'127.0.0.1:{parsed.port}')
        except ValueError:
            valid = False
        if not valid:
            await reject('Invalid local host.',403)
            return
        if request.method in ('GET','HEAD'):
            await self.app(scope,receive,send_secure)
            return
        if request.headers.get('origin') != 'http://'+host or request.headers.get('content-type','').split(';')[0].strip().lower() != 'application/json':
            await reject('Local same-origin JSON requests only.',403)
            return
        data = bytearray()
        while True:
            message = await receive()
            if message['type'] == 'http.disconnect':
                return
            data.extend(message.get('body',b''))
            if len(data)>100000:
                await reject('Invalid request size.',413)
                return
            if not message.get('more_body',False):
                break
        if not data:
            await reject('Invalid request size.',400)
            return
        delivered = False
        async def replay_body():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {'type':'http.request','body':bytes(data),'more_body':False}
            return await receive()
        await self.app(scope,replay_body,send_secure)

def create_app(db_path=None, *, client=None):
    @asynccontextmanager
    async def lifespan(api):
        load_env()
        db=Database(db_path or ROOT/'data'/'tournaments.sqlite3')
        try:
            api.state.service=Application(db)
            if client is not None: api.state.service.client=client
            yield
        finally:
            db.close()

    api=FastAPI(title='osu! Tournament DB',version='0.13.0',lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)

    api.add_middleware(LocalSecurityMiddleware)

    @api.exception_handler(InputError)
    async def input_error(request, exc):
        return JSONResponse({'error':str(exc)},400)

    @api.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        fields=', '.join('.'.join(str(v) for v in e['loc']) for e in exc.errors()[:4])
        return JSONResponse({'error':'Invalid request: '+fields},422)

    @api.exception_handler(HTTPException)
    async def http_error(request, exc):
        return JSONResponse({'error':str(exc.detail)},exc.status_code,headers=exc.headers)

    @api.exception_handler(Exception)
    async def unexpected(request, exc):
        logging.exception('Unexpected request failure',exc_info=exc)
        return JSONResponse({'error':'Unexpected server error. Check the VS Code terminal.'},500)

    @api.get('/')
    def index(): return FileResponse(ROOT/'static'/'index.html',media_type='text/html')

    @api.get('/style.css')
    def css(): return FileResponse(ROOT/'static'/'style.css',media_type='text/css')

    @api.get('/app.js')
    def js(): return FileResponse(ROOT/'static'/'app.js',media_type='text/javascript')

    @api.get('/api/overview')
    def overview(request: Request): return request.app.state.service.overview()

    @api.get('/api/tournaments')
    def tournaments(request: Request): return request.app.state.service.tournaments()

    @api.get('/api/tournament')
    def tournament(request: Request, name: str = Query(default='',max_length=200), round_filter: str = Query(default='all',max_length=10)):
        return request.app.state.service.tournament(name,round_filter)

    @api.post('/api/bracket/setup')
    def bracket_setup(body: BracketSetup, request: Request):
        return configure(request.app.state.service.db,body.tournament,body.size,body.third_place,body.losers_bracket)

    @api.post('/api/bracket/place')
    def bracket_place(body: BracketPlacement, request: Request):
        return place(request.app.state.service.db,body.tournament,body.round_size,body.slot,body.match_id,body.expected)

    @api.get('/api/players/{pid}')
    def player(pid: int, request: Request):
        if not 0 < pid <= 9223372036854775807: raise InputError('Invalid player ID.')
        return request.app.state.service.player(pid)

    @api.post('/api/players/{pid}/ranks/{mode}')
    def sync_rank(pid: int, mode: str, request: Request, stale_hours: int = Query(default=24,ge=1,le=168)):
        if not 0 < pid <= 9223372036854775807: raise InputError('Invalid player ID.')
        return request.app.state.service.sync_rank(pid,mode,stale_hours)


    @api.post('/api/ranks/meta')
    def rank_meta(body: RankSyncRequest, request: Request):
        payload=body.model_dump()
        return request.app.state.service.rank_sync_meta(payload['ids'],payload['mode'],payload['stale_hours'])

    @api.post('/api/ranks/sync')
    def sync_ranks(body: RankSyncRequest, request: Request):
        payload=body.model_dump()
        return request.app.state.service.sync_visible_ranks(payload['ids'],payload['mode'],payload['limit'],payload['stale_hours'])

    @api.get('/api/avatars')
    def avatars(request: Request, ids: list[int] = Query(min_length=1, max_length=50)):
        if any(i <= 0 or i > 9223372036854775807 for i in ids):
            raise InputError('Invalid osu! user ID.')
        return request.app.state.service.avatars(ids)

    @api.post('/api/profiles/sync')
    def sync_profiles(request: Request):
        return request.app.state.service.sync_profiles()

    @api.get('/media/{kind}/{key}')
    def local_image(kind: str, key: str, request: Request):
        if not ((kind == 'avatar' and re.fullmatch('[1-9][0-9]{0,18}',key)) or
                (kind == 'flag' and re.fullmatch('[A-Z]{2}',key))):
            raise HTTPException(404,'Image not found.')
        image=request.app.state.service.cache.read(kind,key)
        if not image: raise HTTPException(404,'Image not cached.')
        return Response(image[1],media_type=image[0])

    @api.get('/api/matches/{mid}')
    def detail(mid: str, request: Request): return request.app.state.service.match_detail(match_id(mid))

    @api.post('/api/matches/{mid}/tournament')
    def assign_tournament(mid: str, body: AssignmentRequest, request: Request):
        return request.app.state.service.db.assign_tournament(match_id(mid),body.tournament,body.expected)

    @api.post('/api/preview')
    def preview(body: PreviewRequest, request: Request): return request.app.state.service.preview(body.link)

    @api.post('/api/merge/preview')
    def merge_preview(body: MergePreviewRequest, request: Request):
        return request.app.state.service.preview_merge(body.links)

    @api.post('/api/merge/summary')
    def merge_summary(body: ImportRequest, request: Request):
        return request.app.state.service.merge_summary(body.model_dump())

    @api.post('/api/import',status_code=201)
    def import_match(body: ImportRequest, request: Request): return request.app.state.service.save(body.model_dump())

    return api

app=create_app()

def main():
    parser=argparse.ArgumentParser(); parser.add_argument('--port',type=int,default=8000); parser.add_argument('--no-browser',action='store_true'); args=parser.parse_args()
    if not 1<=args.port<=65535: parser.error('Port must be between 1 and 65535.')
    url=f'http://127.0.0.1:{args.port}'
    print(f'osu! Tournament DB running at {url}\nPress Ctrl+C to stop.',flush=True)
    if not args.no_browser:
        timer=threading.Timer(1.5,webbrowser.open,args=(url,)); timer.daemon=True; timer.start()
    uvicorn.run(app,host='127.0.0.1',port=args.port,proxy_headers=False)

if __name__=='__main__': main()
