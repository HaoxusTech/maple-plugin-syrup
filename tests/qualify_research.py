"""Exercise research without a feed in a disposable Maple container, with a local web relay."""

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo

from aiohttp import web
from maple.audit_latch import AuditLatch
import maple.web_read as relay


skills = Path(__file__).resolve().parents[1]/'modules/maple-syrup/skills'
sys.path.insert(0, str(skills/'material-moves/scripts'))
import morning_report
from moves import private_holdings


class Audit:
    async def record(self, kind, payload):
        pass


async def check_sources(root):
    calls = []

    async def page(request):
        calls.append(request.path)
        if request.path == '/search':
            return web.Response(content_type='text/html', text=(
                '<a class="result-link" href="https://example.org/prices">Exchange close</a>'
                '<td class="result-snippet">Closing prices</td>'))
        if request.path == '/prices':
            return web.Response(text='Confirmed close: 106 CAD')
        raise web.HTTPNotFound()

    app = web.Application()
    app.router.add_get('/{name}', page)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, '127.0.0.1', 0).start()
    url = f'http://127.0.0.1:{runner.addresses[0][1]}'
    relay._SEARCH = url+'/search'
    sock = root/'web.sock'
    service = relay.WebReadRelay(AuditLatch(Audit()), peer_uid=os.getuid(),
                                 principal='fixture@example.org', allow_loopback_fixture=True)
    async def run(*args):
        cmd = [sys.executable, str(skills/'market-research/scripts/sources.py'), *args]
        raw = await asyncio.to_thread(subprocess.check_output, cmd, env=dict(
            os.environ, MAPLE_WEB_SOCKET=str(sock), MAPLE_INKBOX_UID=str(os.getuid())))
        return [json.loads(line) for line in raw.splitlines()]

    try:
        async with await service.listen(sock):
            hit, = await run('search', 'DEMO exchange prices')
            assert 'Exchange close' in hit.get('content', ''), hit
            ok, missing = await run('read', url+'/prices', url+'/missing', url+'/prices')
            assert '106 CAD' in ok.get('content', '') and ok['retrieved_at'], ok
            assert missing['status'] == 'unavailable' and calls.count('/prices') == 1, calls
            print('Verified search, duplicate read and unavailable source', calls)
    finally:
        await runner.cleanup()


def check_report():
    home = Path('/home/maple/syrup')
    assert not home.exists()
    portfolio = {'schema':'holdings/v1','holdings':[{'company':'Demo Foods','units':'2'}]}
    subprocess.run([sys.executable,skills/'holdings/scripts/holdings.py','save','--expected','none'],
                   input=json.dumps(portfolio).encode(),check=True,stdout=subprocess.DEVNULL)
    before, original = private_holdings()
    listing = dict(company='Demo Foods', symbol='DEMO', exchange='XTSE', currency='CAD')
    (home/'listings.json').write_text(json.dumps([listing]))
    row = json.loads((skills/'material-moves/references/closes.md').read_text().split('```json')[1].split('```')[0])
    research = {'holdings_revision':before, 'listings':{'XTSE:DEMO':row}}
    def report(evidence):
        result = morning_report.refresh(datetime(2026,12,17,13,5,tzinfo=timezone.utc),
            ZoneInfo('America/Toronto'), fetch=lambda _:sys.exit('unexpected feed'), research=evidence)
        return json.loads(Path(result['report_json']).read_bytes())
    invalid = deepcopy(research)
    invalid['listings']['XTSE:DEMO']['basis'] = 'unadjusted'
    assert report(invalid)['delivery_candidate'] is None
    saved = report(research)
    assert saved['results'][0]['status']=='material' and saved['delivery_candidate']
    assert private_holdings() == (before, original)
    print('Verified company-only listing, unchanged portfolio, rejected raw closes, saved move:',
          saved['results'][0]['move_pct'])
    named = portfolio['holdings'][0]
    explicit = dict(symbol='DEMO',exchange='XTSE',currency='CAD',units='10')
    for positions in ([named,explicit],[explicit,named]):
        revision = private_holdings()[0]
        subprocess.run([sys.executable,skills/'holdings/scripts/holdings.py','save','--expected',revision],
                       input=json.dumps(dict(portfolio,holdings=positions)).encode(),check=True,stdout=subprocess.DEVNULL)
        current, document = private_holdings()
        mixed = report(dict(research,holdings_revision=current))
        confirmed, unresolved = mixed['results']
        assert confirmed['instrument_id']=='XTSE:DEMO' and confirmed['status']=='material'
        assert unresolved['status']=='incomplete'
        assert unresolved['reason'].startswith(f"Holding {positions.index(named)+1} ")
        assert private_holdings()==(current,document)
    print('Verified both orders of explicit and company-only holdings for one listing')
    try:
        report(dict(research,holdings_revision='0'*40))
    except ValueError:
        return
    raise AssertionError('Accepted stale inputs')


if __name__ == '__main__':
    if not Path('/.dockerenv').is_file() or Path('/home/maple/syrup').exists():
        sys.exit('Use a fresh disposable container.')
    with tempfile.TemporaryDirectory() as directory:
        asyncio.run(check_sources(Path(directory)))
    check_report()
