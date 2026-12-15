# osu! Tournament DB

An unofficial, local-first archive of competitive osu! matches with Glicko-2 player ladders. Python 3.10+, FastAPI, SQLAlchemy, Alembic, HTTPX, Pydantic and SQLite. No npm or database server.

## Run locally (Windows / VS Code)

1. Install Python 3.10+ and VS Code. On Windows, install the Python launcher (`py`). Open this extracted project folder in VS Code.
2. In the integrated PowerShell terminal run `.\setup.bat`, then `.\run.bat`. Setup creates a virtual environment, installs dependencies and copies `.env.example` to `.env` if needed. Subsequent launches only require `.\run.bat`.
3. The browser opens at http://127.0.0.1:8000. Stop with Ctrl+C. Use `.\run.bat --port 8001` if needed.
4. To enable imports, create an OAuth application at https://osu.ppy.sh/home/account/edit. Fill in `OSU_CLIENT_ID` and `OSU_CLIENT_SECRET` in `.env`, and restart. If prompted for a callback, use `http://localhost:8000`; the client-credentials grant does not use it.
5. Paste a legacy multiplayer URL or ID in Import match, review maps, uncheck warm-ups/remakes, optionally name the tournament, and save.

On macOS/Linux:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp -n .env.example .env
.venv/bin/python app.py
```

Optional: install the Microsoft Python and Python Debugger extensions, select the `.venv` interpreter in VS Code, and press F5. You can also launch with any Python environment where the dependencies are installed using `python app.py`.

## Upgrade from v0.1

Stop the old application and back up its entire folder. Extract v0.2 to a new folder. Copy your existing `.env` and `data/` directory into the new project folder. Do not overwrite your only database copy. Run setup and start the new application. Alembic automatically adopts the intact original SQLite schema and records the migration version. Existing players, matches, maps, scores and rating history inputs are preserved. The calculation policy is unchanged. The original application may not be compatible with future database migrations; retain your backup.

## Rating policy (unchanged from v0.1)

- Glicko-2 starts at 1500 rating, 350 RD, 0.06 volatility, tau 0.5. Daily UTC periods; players' pre-period ratings are used for all observations that day. Inactivity increases RD (capped at 350). Current day's ratings are provisional until the day finishes. Original algorithm: https://www.glicko.net/glicko/glicko2.pdf.
- A selected map is one rating observation for each participant, rather than one observation per best-of match. Map score sums determine win/loss/draw. Series map counts are displayed independently. This intentionally allows substitutions and means longer series have more observations.
- Independent individual ladders for osu!, Taiko, Catch and Mania, split by 1v1 and team. For teams, each player gets one observation against a synthetic opponent with the opposing roster's mean rating and RMS RD. This is a project-specific approximation, not a canonical team Glicko-2 algorithm; it does not measure individual contribution or account for teammate strength. Team rosters may change between maps, but a player cannot switch sides in one imported series.
- Default rank is raw rating; conservative ranking is optional (rating minus twice RD). Provisional: fewer than 10 rated maps or RD > 100. No special weighting for rank, PP, score margin, or tournament prestige.
- Replaying all maps in UTC chronological periods ensures old imports do not corrupt later ratings. The leaderboard is computed on read, not separately persisted. For very large databases a cached incremental replay would be useful.

## Import scope and limitations

Uses public OAuth client credentials and GET /api/v2/matches/{match}, paging backwards until the first event (up to 50 pages). See https://osu.ppy.sh/docs/#get-match. The API must return the historical scores. Only closed legacy lobbies with Score or ScoreV2, two-player head-to-head or equal-sized red/blue teams are supported. A 1v1 can also be red vs blue. Incomplete/unequal rosters, unfinished games, zero-zero maps, accuracy/combo and tag games are not rateable. A failed play's reported score is used as returned; review any tournament-specific rules. API data cannot reliably distinguish warm-ups, remakes, forfeits, disconnects or official rulings, so map selection is manual. One lobby is one archive record; splitting lobbies, multi-lobby series, manual results, edits/deletions and first-class tournaments/teams are future work. Team match score follows red/blue, solo side A is lower osu! ID. No lazer-only room import. Mania key counts are not separate ladders yet.

## Files

- `app.py`: FastAPI application, Pydantic request schemas, local security and Uvicorn runner.
- `service.py`: import previews and confirmation workflow.
- `osu.py`: HTTPX OAuth client, pagination and match normalization.
- `models.py`: SQLAlchemy Core table definitions.
- `db.py`: transactional SQLAlchemy persistence and queries.
- `migrations/`, `alembic.ini`: automatic versioned schema migrations.
- `ratings.py`: independent Glicko-2 engine and chronological replay.
- `static/`: local dashboard, filters and import preview.
- `tests/`: offline regression tests.

Run tests on Windows after setup:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

On macOS/Linux use `.venv/bin/python` instead. The test suite uses temporary databases and mocked osu! responses. No live API credentials are required. Rating history charts (including Chart.js) are deferred until the player-profile feature; the existing dashboard remains dependency-free on the frontend.

Data is saved under `data/tournaments.sqlite3`. Stop the app before copying that file for a backup. `.env` and `data/` are ignored by Git. Keep credentials private. The server is bound to localhost and is not designed for public deployment or multi-user access.

## GitHub

Create an empty repository, then from the project folder run:

```sh
git init
git add .
git commit -m "Initial tournament database"
git branch -M main
git remote add origin https://github.com/YOUR-USERNAME/osu-tournament-db.git
git push -u origin main
```

Choose a license before distributing the project. This project is not affiliated with osu! or ppy.

## Offline player images

The leaderboard, match archive and ratings read only local data. Click **Sync missing images** on the leaderboard to download official osu! profile pictures and country flags for imported players. Each click handles up to 25 missing avatars and 25 missing countries; already cached images are skipped. The image bytes and source avatar URLs are persisted in `data/tournaments.profiles.sqlite3` (separate from `data/tournaments.sqlite3`). Both files are ignored by Git; stop the server before backing up the `data/` directory. No migration of the match database is necessary.

New match imports still require internet access. If a match API response supplies an avatar URL, it is stored for the next sync, avoiding an additional profile lookup. Old saved pictures are not automatically refreshed, and a missing or failed image displays a placeholder or country code until successfully synced. Failed individual images have a one-hour retry cooldown. Requests are paced at least 1.1 seconds apart; HTTP 429 and 403 pause further requests for at least five and fifteen minutes respectively, or longer if osu! sends a longer Retry-After. The pause is stored locally. These precautions reduce, but cannot guarantee prevention of, rate limiting. Never delete the match database to clear profile images.


## v0.3 — Tournaments and player profiles

The Tournaments tab groups imported matches by their exact saved tournament name. Matches imported without a tournament name appear under Unassigned matches. Choose a tournament, then browse its matches or map leaderboards. The latter show the best individual selected-map score per player, grouped by beatmap ID, game mode and scoring type. Mod configurations share a leaderboard; the Mods column shows the effective mods on the best score and each historical attempt. Averages and trends combine raw scores across mods without adjustment. Missing beatmap IDs are kept separate by game ID; missing mod metadata is labeled Unknown. Tied scores share rank. These are local tournament scores, not public osu! beatmap rankings.

Click a player name in the leaderboard or a tournament map board to open their local profile. It includes cached images, mode-specific Glicko-2 ratings, tournament participation and a filterable match history. Match wins/losses are based on the selected-map match score from the player's side; individual map counts reflect only maps played by that player. This includes substitutes in team games.

Official global/country ranks require an explicit **Sync osu! ranks** for the selected mode. These snapshots are persisted in the existing profiles database, survive restarts, and remain readable offline. A successful snapshot is reused for one hour even if the sync button is pressed again. No profile or tournament page makes external requests automatically. The existing shared pacing and persisted cooldown apply to rank sync. An unsuccessful refresh preserves the previous snapshot. A missing rank is displayed as unranked/unavailable; an unsynced mode shows a dash. Official ranks describe osu! performance rankings, not the local Glicko-2 ladder.

To update from the persistent cache and bulk import versions, stop the server and extract the update over the project root. The cache database creates its additional rank table automatically; no match database migration or reimport is needed. The update does not contain a data directory, credentials or dependency changes. Restart with `run.bat` and hard-refresh the browser. Bulk import and image sync remain available.

## v0.4 — Tournament organization and performance analytics

Apply the update over v0.3 with the server stopped. Keep your `.env` and `data/` directory. No migrations or new dependencies are needed.

- In **Matches**, choose a tournament from the row's dropdown and click **Save**. The assignment filter can show unassigned matches only. You can also move a match to another existing tournament or unassign it. Existing tournament names come from imported matches; to introduce a new name, use the import form. The operation changes only the tournament field and rejects stale assignments.
- In **Tournaments → Map leaderboards**, choose a map/rules board. View best, average, median and population standard deviation of all included individual scores. Each player's row shows their best score, average, number of attempts and last-minus-first change; a single attempt has no change value.
- The local SVG chart plots the mean score per recorded map play for the board's rules, or the selected player's individual attempts. Points are ordered by recorded end timestamp and game ID. The horizontal axis is play order, not equal calendar intervals; the vertical axis is scaled to the observed scores. Hover points or expand the attempt table to inspect values. Different modes/scoring/mod configurations remain isolated. No external chart library is needed.
- Lobby buttons are accompanied by the actual opposing roster from the selected map; player match history lists opposing players and teammates encountered on maps the profile player actually played. Avatars and flags use the existing local image cache. Use **Sync missing images** if any are absent.
- All added functionality works offline and leaves the existing rating and import rules unchanged. Tournament statistics use imported selected maps only, not the entire osu! tournament ecosystem.

Validation: `python -m pytest -q` (23 tests), `node --check static/app.js`, and a Chromium interaction test with real local FastAPI responses bridged through a test fetch adapter. Direct browser navigation to localhost was restricted in the test environment; live image rendering and Windows installation were not independently verified.

## v0.7 — Brackets and rank freshness

Stop the server and back up `data/` (both SQLite files) before installing this update. Extract the update into the project root, keeping the directory structure. On startup, Alembic automatically adds `brackets` and `bracket_slots`; existing match, score and cached-rank records are preserved. No new dependencies.

- The leaderboard's **Fresh for** selection (6, 24 or 72 hours; default 24) is remembered in browser storage. Both the batch and individual player profile sync requests honor it. A cached player/mode snapshot, including a valid unranked snapshot, is skipped until it expires. Only missing or stale records count toward the batch limit. Batch requests stop on remote errors and honor the existing shared persistent HTTP cooldown. Browsing and freshness counts are local only.
- Open **Tournaments → Bracket** for a named tournament. Choose RO16, RO32, RO64 or RO128 and create the single-elimination template. Click a match slot, choose an imported match from that tournament and save. A match can occupy only one slot; clear its old slot to move it. Remove placement by choosing the empty option. Resize only when all slots are empty. The bracket is manual, not an automatic advancement/seeding system; there is no double-elimination or third-place playoff in this version.
- Use **Bracket view** to focus one round or scroll across the whole bracket. The round column in tournament matches shows the saved placement. Map leaderboards can be filtered by round, unplaced matches or all rounds; best scores, averages and trend graphs are computed solely from the selected subset. Reassigning a match to a different tournament clears its former bracket slot, without touching its maps or Glicko-2 ratings.
- Tests: `python -m pytest -q` (with development dependencies installed). The new tests cover all four sizes, placement validation, round isolation, cache expiry, partial batch failure and persistence.

## v0.8 — Merge reset lobbies

Back up `data/` with the server stopped before installing this update. Migration
`0003_lobby_sources` records every existing match's original lobby ID and creates
a unique mapping for all future imported source lobbies. No existing scores or
bracket placements are changed.

On Import match, choose **Merge reset lobbies into one match**, then paste two
through five different closed multiplayer lobby URLs/IDs. Preview the merged
match, manually select the official maps in each source lobby (exclude warm-ups,
aborted attempts and remakes), and use **Check combined score**. Enter the
usual tournament name and save as one match. The earliest-starting lobby is
its canonical match ID; the recap links to every source lobby and labels each
map. The merged match occupies one bracket slot, counts once in player history
and match counts, and its selected maps contribute normally to ratings and round
leaderboards. For team games, shared player IDs align sides across resets;
ambiguous roster changes are rejected rather than guessed. All selected maps
must use the same mode, format and scoring system. Map IDs remain distinct;
repeated beatmaps are not automatically excluded. All source lobby IDs are
reserved atomically, preventing reimports. Requests remain sequential and use
existing API pacing and cooldowns. Combined-score checks and viewing saved
matches are local-only. This version merges new imports, not matches already
saved separately. It does not support merging open lobbies.

## v0.9 — Unified mod leaderboards

Existing stored maps are grouped by beatmap ID, mode and scoring system regardless of mods. No migration, API sync or reimport is needed. NM means no mods; applied mods are shown with a plus prefix. Round filtering is unchanged.

## v0.10 — Bracket ordering and tournament picker

- Bracket cards in later rounds show the winner of the upper feeder on top and the winner of the lower feeder on the bottom. The order is derived from existing placements and osu! player IDs; recorded scores and sides are not modified. If one feeder is known, its winner determines the order. For team matches a unique roster overlap identifies the side. Drawn or ambiguous/mismatched feeders display a warning; if no unique order is available, the original order remains. Placement remains manual.
- The import preview now offers a tournament dropdown populated from existing local matches, with **Unassigned** and **+ Enter new tournament name** options. A custom name is saved with the match and becomes an existing option on the next refresh. The selected tournament is reused during bulk imports, and clearing the queue resets it. Merged imports use the same picker.
- No database migration or new dependencies. No extra osu! requests. All 37 pytest tests and a Chromium interaction test with a local API adapter passed.

### v0.11 — Local leaderboard and bracket sync

Map reports normalize numeric beatmap IDs and reconcile matching song/difficulty metadata within the selected tournament, mode and scoring system (including reuploaded IDs). Conflicting known artists stay separate. Unknown/incomplete identities stay separate when ambiguous; identical labels for distinct boards include identifying IDs. Matching metadata is not proof of identical chart contents. Source IDs remain in attempt data, and no imported data is rewritten. Alias resolution uses all tournament records before round filtering, preserving round isolation.

Use **Sync leaderboard stats** in Map leaderboards or **Sync bracket locally** in Bracket to reload the current tournament report from SQLite. Both are read-only, update all derived report data, and make no osu! requests. Existing placement slots are retained; bracket feeder ordering is recalculated, not auto-reseeded. Close or save any active placement editor before syncing. No migration or new dependencies.

## v0.12 — interaction performance

- Leaderboard, match archive, tournament matches, map scores, individual attempts and player match history display 25 rows per page. Filters and aggregate statistics still use all records. Rank sync covers all players in the selected mode/format, including later pages; existing batch/freshness limits apply.
- Only the active tournament subtab renders its main contents. Individual attempts render when expanded. Searches are debounced by 160 ms and avatars use native lazy loading.
- Glicko-2 results are cached in memory using the exact ordered map payloads and UTC date. Changes to map data or date trigger recalculation; tournament reassignment still updates immediately. Database records remain authoritative.
- Local sync controls continue rebuilding their reports from SQLite, with no external osu! requests.
- Testing: 41 Python tests passed. Chromium test adapter using 200 matches and 400 synthetic players verified pagination, search, bracket loading and synchronization. Median map-board rendering plus layout in five synthetic runs: v0.11 387.2 ms, v0.12 33.3 ms. These measurements are not INP, and actual responsiveness must be measured on the user's own database and browser.

Apply the update to v0.11, restart the server and hard refresh the browser. No schema migration or dependencies required.

## v0.13 — Optional third place and losers’ brackets

Open **Tournaments → Bracket**. Select **Third place match** for a single-elimination bronze match, or **Losers' bracket** for double elimination, then click **Save bracket options** (or **Create bracket**). Existing upper placements are retained. Both options work for RO16, RO32, RO64 and RO128. These options are mutually exclusive: standard double elimination determines third place in the losers final. A disabled round must first have its placement cleared; clearing a placement never deletes its imported match.

- Third place draws the losers of semifinals 1 and 2 in that order. The losers bracket uses a standard alternating reduction/drop structure with adjacent upper-drop crossover when possible, ending in a losers final. Grand finals match the two bracket champions, with a separate optional reset slot. Formats with different drop/seeding conventions can still be placed manually; mismatches are warned, not silently corrected. The reset slot should only be used if the lower champion wins the first grand final. No automatic match placement, forfeit, bye or champion enforcement is introduced.
- Empty slots show expected feeders (or their actual participants once known). Completed slots display recorded scores in feeder order, with warnings for ambiguous/conflicting rosters. Section/round focus reduces large-bracket rendering. Each new round appears in the existing map leaderboard round filter. Local sync does not contact osu! or move matches.
- Before upgrading from v0.12, stop the server and back up the entire `data/` folder. Extract this patch into the project root and restart. Alembic 0004 automatically adds options and rebuilds only the bracket slot table, preserving the original rows and uniqueness across all rounds. No dependencies or match reimports required.
- Validation: 49 Python tests, JS syntax, and Chromium interactions with real local backend responses via a testing adapter passed. Direct localhost navigation is restricted in the test environment; actual Windows browser verification remains local.
