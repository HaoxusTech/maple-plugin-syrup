"""Exercise the scheduled 08:00 report with real cron, Codex, Git and PostgreSQL."""

import asyncio
import hashlib
from contextlib import AsyncExitStack
from datetime import datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
import shlex
import shutil
import ssl
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import asyncpg
from aiohttp import web

from maple.approved_skills import MANIFEST
from maple.audit_latch import AuditLatch
from maple.live import NativeSession
from maple.managed_report import REPORT_FAILURE_TEXT
from maple.managed_schedules import Occurrences, run_registry
from maple.mediation import EffectNotApplied, EffectUncertain
from maple.slack_coordination import SlackCoordinator
from maple.slack_file_reply import SlackFileReply
from maple.slack_reply import SlackReply
from maple.slack_reply_dispatch import SlackReplyDispatcher
from maple.slack_reply_outbox_postgres import PostgresSlackReplyOutbox
from maple.slack_pause_control import SlackPauseControl, request
from maple.slack_shared_delivery import SharedSlackDelivery
from maple.web_read import WebReadRelay
from maple.worker_transport import WorkerClient, WorkerServer
from maple.worker_event_inbox import WorkerEventInbox

from qualify_syrup_moves import MODULE, fixture
from move_calc import ESTIMATED_UNITS, estimated_weights
from test_mediation import CheckBox, Loader


REPO = Path(os.environ.get('MAPLE_ROOT', '/opt/maple'))
PIN = 'b'*40
PRINCIPAL = 'finance-fixture@example.org'


def write_json(path, value):
    with open(path,'w',opener=lambda name,flags:os.open(name,flags,0o600)) as stream:
        json.dump(value,stream)


async def returned(value):
    return value


class Audit:
    def __init__(self):
        self.events=[]
    async def record(self,kind,payload):
        self.events.append((kind,json.loads(payload)))


async def listen(stack, server):
    stack.push_async_callback(server.wait_closed)
    stack.callback(server.close)


async def tick_from_cron(stack, root):
    previous=subprocess.run(['/usr/bin/crontab','-l'],capture_output=True,text=True)
    assert previous.returncode==1 and not previous.stdout.strip()
    log=root/'cron.log'
    args=[sys.executable,'-m','maple.slack_pause_control','--socket',str(root/'pause.sock'),
          '--peer-uid',str(os.getuid()),'tick-schedules']
    line='* * * * * '+shlex.join(args)+' > '+shlex.quote(str(log))+' 2>&1'
    subprocess.run(['/usr/bin/crontab','-'],input='PYTHONPATH='+os.environ['PYTHONPATH']+'\n'+line+'\n',
                   text=True,check=True)
    stack.callback(subprocess.run,['/usr/bin/crontab','-r'],check=True)
    cron=await asyncio.create_subprocess_exec('/usr/sbin/cron','-f')
    try:
        async with asyncio.timeout(75):
            while not log.exists() or not log.stat().st_size:
                assert cron.returncode is None
                await asyncio.sleep(.25)
        return json.loads(log.read_text())
    finally:
        if cron.returncode is None:
            cron.terminate()
            await cron.wait()


async def open_reply_outbox(stack, pool, audit, dsn, root):
    await pool.execute((REPO/'config/slack-replies-postgres.sql').read_text())
    await pool.execute("""CREATE ROLE morning_reply LOGIN PASSWORD 'fixture-outbox';
        GRANT USAGE ON SCHEMA maple_slack_replies TO morning_reply;
        GRANT SELECT,INSERT ON ALL TABLES IN SCHEMA maple_slack_replies TO morning_reply;
        GRANT UPDATE(state,attempt,retry_after_ns,rotation,outcome) ON maple_slack_replies.replies TO morning_reply;
        GRANT UPDATE(not_before_ns) ON maple_slack_replies.method_rate_limit TO morning_reply;
        GRANT UPDATE(not_before_ns) ON maple_slack_replies.channel_pacing TO morning_reply;
        GRANT USAGE ON ALL SEQUENCES IN SCHEMA maple_slack_replies TO morning_reply;""")
    parsed=urlsplit(dsn)
    secret=root/'reply-uri'
    secret.touch(mode=0o600)
    secret.write_text(f'postgresql://morning_reply:fixture-outbox@127.0.0.1:{parsed.port}{parsed.path}?sslmode=disable')
    outbox=await PostgresSlackReplyOutbox.open(secret,audit,principal=PRINCIPAL,team_id='T1',bot_id='B1',
                                               allow_insecure_loopback_fixture=True)
    stack.push_async_callback(outbox.close)
    return outbox


async def main():
    if os.environ.get('MAPLE_MORNING_TEST_FIXTURE')!='1' or os.getuid()!=0:
        raise RuntimeError('Use a disposable cron fixture as root.')
    home=Path('/home/maple')
    assert not (home/'syrup').exists()
    now=datetime.now(timezone.utc)
    # Run at today's genuine 08:00-or-later cut in a test zone. Toronto DST
    # behavior is separately covered by the managed scheduler clock fixture.
    offset=(10-now.hour+12)%24-12
    zone=ZoneInfo(f'Etc/GMT{-offset:+d}' if offset else 'UTC')
    today=now.astimezone(zone).date()
    cutoff=datetime.combine(today,time(8),tzinfo=zone)
    data,_=fixture()
    old=data['observations']['XNYS:DEMO']
    prior=cutoff-timedelta(days=2,hours=-6)
    latest=cutoff-timedelta(hours=16)
    market_zone=zone
    prior_day=prior.astimezone(zone).date().isoformat()
    latest_day=latest.astimezone(zone).date().isoformat()
    history=old['history']
    history['market_zone']=zone.key
    earliest=[row for row in history['sessions'][:-2] if row['session']<prior_day]
    history['sessions']=[*earliest,{'session':prior_day,'split_adjusted_close':'100'},
                         {'session':latest_day,'split_adjusted_close':'106.01'}]
    closes=[{'session':row['session'],
             'close_at':datetime.combine(datetime.fromisoformat(row['session']).date(),time(16),
                                         tzinfo=market_zone).isoformat()} for row in earliest]
    closes.extend([{'session':prior_day,'close_at':prior.isoformat()},
                   {'session':latest_day,'close_at':latest.isoformat()}])
    market={'schema':'holding-observations/v1','instrument_id':'XNYS:DEMO','currency':'USD','history':history,
            'retrieved_at':now.isoformat(),
            'facts':[dict(item,observed_at=(latest-timedelta(hours=2)).isoformat()) for item in old['facts']]
                     +[{'kind':'macro','text':'Missing timestamp'}],
            'opinions':[dict(item,observed_at=(latest+timedelta(hours=1)).isoformat()) for item in old['opinions']]}
    calendar={'schema':'exchange-sessions/v1','exchange':'XNYS','covered_through':today.isoformat(),
              'market_zone':market_zone.key,'sessions':closes}
    holdings={'schema':'holdings/v1','holdings':[
        {'exchange':'XNYS','symbol':'DEMO','currency':'USD','as_of':today.isoformat(),'units':'2'},
        {'exchange':'XNYS','symbol':'QUIET','currency':'USD','as_of':today.isoformat(),'units':'1'}]}
    revision=json.loads(subprocess.check_output([
        sys.executable,os.environ['MAPLE_FIXTURE_HOLDINGS_SCRIPT'],'save','--expected','none'],
        input=json.dumps(holdings).encode()))['revision']
    quiet={**market,'instrument_id':'XNYS:QUIET','history':{**history,
        'sessions':[*history['sessions'][:-1],{'session':latest_day,'split_adjusted_close':'105'}]}}

    async with AsyncExitStack() as stack:
        root=Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='maple-morning-fixture-')))
        key,cert=root/'fixture.key',root/'fixture.crt'
        subprocess.run(['/usr/bin/openssl','req','-x509','-newkey','rsa:2048','-nodes',
            '-subj','/CN=127.0.0.1','-addext','subjectAltName=IP:127.0.0.1','-days','1',
            '-keyout',str(key),'-out',str(cert)],capture_output=True,check=True)
        os.environ['SSL_CERT_FILE']=str(cert)
        tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert,key)
        routes={'calendar':calendar,'market':market,'quiet':quiet}
        http_reads=[]
        async def feed(incoming):
            name=incoming.match_info['name']
            http_reads.append(name)
            return web.json_response(routes[name])
        calls=[]
        async def reject_model(model_request):
            calls.append(model_request.path)
            return web.json_response({'error':'A managed script needs no model call.'},status=500)
        upload={}
        share={}
        file_calls=[]
        notices=[]
        prepare_error=None
        async def prepare_file(incoming):
            upload['prepared']=dict(await incoming.post())
            file_calls.append('prepare')
            if prepare_error=='missing_scope':
                return web.json_response({'ok':False,'error':'missing_scope'})
            if prepare_error=='unavailable':
                return web.Response(status=503)
            return web.json_response({'ok':True,'file_id':'F1','upload_url':slack_origin+'/upload/v1/fixture'})

        async def upload_file(incoming):
            upload['bytes']=await incoming.read()
            file_calls.append('upload')
            return web.Response(text='OK')

        async def share_file(incoming):
            share.update(dict(await incoming.post()))
            file_calls.append('share')
            # Slack accepted the upload, but the HTTP response was lost.
            return web.Response(status=500)

        async def file_info(incoming):
            file_calls.append('info')
            assert incoming.query['file']=='F1'
            return web.json_response({'ok':True,'file':{'id':'F1','name':upload['prepared']['filename'],
                'size':len(upload['bytes']),'shares':{'private':{share['channel_id']:[
                    {'thread_ts':share['thread_ts'],'ts':'1797230000.123456'}]}}}})

        async def post_notice(incoming):
            payload=await incoming.json()
            notices.append(payload)
            return web.json_response({'ok':True,'channel':payload['channel'],'ts':f'1797230001.00000{len(notices)}',
                                      'message':{'thread_ts':payload['thread_ts'],'text':payload['text']}})

        app=web.Application()
        app.router.add_get('/{name}',feed)
        app.router.add_post('/api/chat.postMessage',post_notice)
        app.router.add_post('/v1/responses',reject_model)
        app.router.add_post('/api/files.getUploadURLExternal',prepare_file)
        app.router.add_post('/upload/v1/fixture',upload_file)
        app.router.add_post('/api/files.completeUploadExternal',share_file)
        app.router.add_get('/api/files.info',file_info)
        runner=web.AppRunner(app)
        await runner.setup()
        stack.push_async_callback(runner.cleanup)
        site=web.TCPSite(runner,'127.0.0.1',0,ssl_context=tls)
        await site.start()
        url=f'https://127.0.0.1:{runner.addresses[0][1]}/'
        model_site=web.TCPSite(runner,'127.0.0.1',0)
        await model_site.start()
        slack_origin=f'http://127.0.0.1:{runner.addresses[1][1]}'
        model_origin=slack_origin+'/v1'
        write_json(home/'syrup'/'move-sources.json',{
            'XNYS:DEMO':{'calendar':url+'calendar'},
            'XNYS:QUIET':{'calendar':url+'calendar','market_file':url+'quiet'}})
        write_json(home/'syrup'/'sheet-sources.json',{'XNYS:DEMO':{'market_file':url+'market'}})

        recorder=Audit()
        audit=AuditLatch(recorder)
        await listen(stack,await WebReadRelay(audit,peer_uid=os.getuid(),principal=PRINCIPAL,
                                             allow_loopback_fixture=True).listen(root/'web.sock'))
        native_home,work=root/'codex-home',root/'work'
        native_home.mkdir(mode=0o700)
        work.mkdir()
        (native_home/'config.toml').write_text(
            'model_provider = "fixture"\nmodel = "offline-fixture"\n'
            '[model_providers.fixture]\nname = "Fixture"\n'
            f'base_url = "{model_origin}"\nwire_api = "responses"\n'
            'requires_openai_auth = false\n'
            '[projects.'+json.dumps(str(work))+']\ntrust_level = "trusted"\n')
        native=NativeSession('/codex/bin/codex',work,root/'native-state',native_home,
            environment={'HOME':str(home),'PATH':'/codex/bin:/usr/bin:/bin','LANG':'C.UTF-8',
                         'MAPLE_WEB_SOCKET':str(root/'web.sock'),'MAPLE_INKBOX_UID':str(os.getuid())},
            model='offline-fixture')
        await native.start()
        stack.push_async_callback(native.close)
        approved=root/'approved'
        skill='skills/material-moves'
        shutil.copytree(MODULE,approved/skill/'scripts',ignore=shutil.ignore_patterns('__pycache__'))
        script=skill+'/scripts/morning_report.py'
        (approved/MANIFEST).write_text(json.dumps({'modules':{'maple-syrup':{
            'approval':{'revision':PIN},'skills':[skill+'/SKILL.md']}},'files':[{'path':script}]}))
        native.approved_skills_root=approved/'skills'
        await listen(stack,await WorkerServer(native).listen(root/'worker.sock'))
        worker=WorkerClient(root/'worker.sock',audit,peer_uid=os.getuid())
        dsn=os.environ['MAPLE_SCHEDULE_TEST_DATABASE']
        pool=await asyncpg.create_pool(dsn,min_size=1,max_size=3)
        stack.push_async_callback(pool.close)
        await pool.execute((REPO/'config/managed-schedule-occurrences-postgres.sql').read_text())
        occurrences=Occurrences(pool)
        outbox=await open_reply_outbox(stack,pool,audit,dsn,root)
        turn_bindings=[]
        private_frame=json.dumps({'type':'events_api','envelope_id':'E1',
            'payload':{'team_id':'T1','event_id':'Ev1','event':{'type':'message','channel_type':'im',
            'channel':'D1','user':'U1','ts':'123.460000','thread_ts':'123.450000',
            'text':'Please send my morning move report in this thread.'}}}).encode()
        async def bind(observation,origin,**values):
            turn_bindings.append((observation,origin,values))
        scope=SimpleNamespace(user_id='U1',delivery_paused=lambda:returned(False),
            event_for_message_id=lambda source:returned('event:Ev1' if source=='u-0001' else None),
            retained_request=lambda source:returned(
                {'state':'confirmed','raw_frame':private_frame} if source=='event:Ev1' else None),
            bindings=lambda *_:returned([]),known_message_ids=lambda *_:returned(set()),
            followup_origin=lambda *_:returned(None),
            source_turns=lambda source,principal:returned(['original-turn'] if principal==PRINCIPAL else []),
            retain_native_queue=lambda:None,bind_sandbox_input=bind)
        ledger=SimpleNamespace(audit=audit,principal=PRINCIPAL,
            prepare_reply=lambda ids:returned(None),
            review_session_for_reply=lambda ids:returned(native.thread if ids==['event:Ev1'] else None),
            record_reply=lambda *_:returned(None))

        class Verify:
            def __init__(self):
                self.audit=audit

            async def __call__(self,request):
                assert (request.user_id,request.channel_id,request.thread_ts)==('U1','D1','123.450000')
                return PRINCIPAL

        inbox=WorkerEventInbox(root/'events',audit,principal=PRINCIPAL)
        stack.callback(inbox.close)
        gate=CheckBox()
        loader=Loader(audit)
        slack=SlackReply(audit,loader,gate,team_id='T1',token='xoxb-fixture',rate_limiter=outbox,
                         endpoint=slack_origin+'/api/chat.postMessage',allow_loopback_fixture=True)
        files=SlackFileReply(audit,loader,gate,team_id='T1',token='xoxb-fixture',outbox=outbox,
                             api_origin=slack_origin,upload_origin=slack_origin,fixture=True)
        enabled=True
        async def fixture_profile(key,*,expected_session):
            assert expected_session==native.thread
            return {'modules':{'maple-syrup':PIN}} if enabled else {'modules':{}}
        dispatcher=SlackReplyDispatcher(outbox,inbox,scope,Verify(),slack,audit,principal=PRINCIPAL,
            session_ledger=ledger,file_reply=files,attachment_worker=SimpleNamespace(approved_modules=fixture_profile))
        entry=SimpleNamespace(principal=PRINCIPAL,receipts=scope,worker=worker,lock=asyncio.Lock(),
            failed=False,paused=False,_terminal_locks=set(),chat_outbox=outbox,session_ledger=ledger)
        receipts=SimpleNamespace(team_id='T1',bot_id='B1',user_id=None,scope=lambda **_:scope)
        for name in ('pending','resume_page','delivery_paused','set_delivery_paused'):
            setattr(receipts,name,lambda *_args,**_kwargs:returned(False))
        identity=SimpleNamespace(audit=audit,principal=None,team_id='T1',bot_id='B1',resolve=lambda _:returned(None))
        sessions=SimpleNamespace(reserve=lambda **_:returned(native.thread),bind=lambda **_:returned(None))
        shared=SharedSlackDelivery(receipts,audit,identity,sessions,lambda **_:None,team_id='T1',bot_id='B1')
        shared.users['U1']={'delivery':entry}
        registry=root/'schedule.json'
        row={'principal':PRINCIPAL,'team_id':'T1','user_id':'U1','job_id':'syrup-morning-test',
             'revision':PIN,'kind':'daily','timezone_name':zone.key,'local_time':'08:00','enabled':True,
             'origin':'u-0001','script':{'module':'maple-syrup','path':script,'args':['--zone',zone.key],
                                   'report_directory':'syrup/moves'}}
        write_json(registry,[row])
        async def tick(at=None):
            return await run_registry(registry,shared,occurrences,observed_at=at or datetime.now(timezone.utc))
        assert await tick(cutoff-timedelta(minutes=1))=={}
        coordinator=SlackCoordinator(SimpleNamespace(client=object(),receipts=receipts,audit=audit),shared,audit)
        control=SlackPauseControl(coordinator,audit,peer_uid=os.getuid(),tick_schedules=tick)
        await stack.enter_async_context(control.listen_private(root))
        outcome=await tick_from_cron(stack,root)
        assert outcome=={'completed':1},outcome
        again=await request(root/'pause.sock',peer_uid=os.getuid(),operation='tick-schedules')
        assert again=={'already_claimed_or_busy':1},again
        observed=[value for kind,value in recorder.events if kind=='managed_script_observed']
        assert len(observed)==1 and len(turn_bindings)==1 and calls==[]
        assert observed[0]['thread_id']==native.thread and observed[0]['exit_code']==0
        saved=json.loads(observed[0]['output'])
        path=Path(saved['report_json'])
        report=json.loads(path.read_text())
        assert report['holdings_revision']==revision and report['cutoff']==cutoff.astimezone(timezone.utc).isoformat()
        assert [result['status'] for result in report['results']]==['material','within_threshold']
        assert report['delivery_candidate']==saved['delivery_candidate'] and report['risk']['status']=='observed'
        risk=report['risk']
        assert risk['basis']==ESTIMATED_UNITS
        assert not (home/'syrup'/'move-valuations.json').exists()
        assert [(item['name'],item['previous_pct'],item['current_pct'],item['change_pp']) for item in risk['exposures']
                if item['dimension']=='holding']==[
                    ('XNYS:DEMO','66.6667','66.8791','0.2124'),('XNYS:QUIET','33.3333','33.1209','-0.2124')]
        assert 'estimated allocation changes' in saved['preview']
        positions=[{**item,'instrument_id':'XNYS:'+item['symbol']} for item in holdings['holdings']]
        unsized=[positions[0],{key:value for key,value in positions[1].items() if key!='units'}]
        partial=estimated_weights(unsized,report['results'],cutoff,today)
        assert partial['status']=='partial' and partial['coverage'][1]['missing']==['XNYS:QUIET']
        assert 'exposures' not in partial
        mixed=estimated_weights([positions[0],{**positions[1],'currency':'CAD'}],report['results'],cutoff,today)
        assert mixed['status']=='unavailable' and 'one reporting currency' in mixed['reason']
        assert len(report['results'][0]['facts'])==4 and len(report['results'][0]['opinions'])==1
        assert sum(len(case['returns']) for case in report['results'][0]['comparisons'])==9
        assert http_reads==['calendar','market','quiet']
        assert len([value for kind,value in recorder.events if kind=='web_read_http_complete'])==3
        db=await pool.fetchrow('SELECT state,attempts FROM maple_managed_schedules.occurrences WHERE job_id=$1',
                               row['job_id'])
        assert tuple(db)==('completed',1)
        artifact_path=path.with_name('report.html')
        artifact=artifact_path.read_bytes()
        assert b'Estimated allocation changes. Both closes use your saved share counts.' in artifact
        assert b'Sector breakdown is unavailable.' in artifact
        artifact_path.write_text('<html>A test edit made after the upload was staged.</html>')
        assert observed[0]['report_sha256']==hashlib.sha256(artifact).hexdigest()
        assert 'report' not in observed[0]
        try:
            await dispatcher.dispatch_next()
        except EffectUncertain:
            pass
        else:
            raise AssertionError('The lost Slack response must remain uncertain')
        enabled=False
        assert await dispatcher.dispatch_next()
        enabled=True
        assert not await dispatcher.dispatch_next()
        assert file_calls==['prepare','upload','share','info']
        assert upload['bytes']==artifact
        artifact_path.write_bytes(artifact)
        assert share['initial_comment']==saved['preview']
        assert share['channel_id']=='D1' and share['thread_ts']=='123.450000'
        material=gate.material[-1]
        assert material.native_session_id==native.thread and material.files[0].content==artifact
        proof=await pool.fetchrow('SELECT state,outcome FROM maple_slack_replies.replies WHERE job_id=$1',
                                  observed[0]['report_reply_job'])
        assert proof['state']=='delivered' and json.loads(proof['outcome'])['fidelity']=='exact'
        if output:=os.environ.get('MAPLE_MORNING_FIXTURE_OUTPUT'):
            shutil.copyfile(path.with_name('report.html'),Path(output)/'fixture-morning-report.html')

        async def check_followup(job_id,status):
            write_json(registry,[{**row,'job_id':job_id}])
            assert await tick()=={'completed':1}
            observation=next(value for kind,value in reversed(recorder.events)
                             if kind=='managed_script_observed')
            receipt=json.loads(observation['output'])
            followup=json.loads(Path(receipt['report_json']).read_text())
            assert {result['status'] for result in followup['results']}=={status}
            assert receipt['delivery_candidate'] is None

        calendar['sessions']=closes[:-1]
        await check_followup('syrup-morning-closed','closed')
        assert http_reads[-1:]==['calendar'] and len(http_reads)==4
        calendar['covered_through']=(today-timedelta(days=1)).isoformat()
        await check_followup('syrup-morning-stale-calendar','incomplete')
        assert http_reads[-1:]==['calendar'] and len(http_reads)==5
        assert not await dispatcher.dispatch_next() and file_calls==['prepare','upload','share','info']

        calendar.update(sessions=closes,covered_through=today.isoformat())
        write_json(registry,[{**row,'job_id':'syrup-morning-revoked'}])
        assert await tick()=={'completed':1}
        assert len(http_reads)==8
        enabled=False
        assert await dispatcher.dispatch_next()
        assert not await dispatcher.dispatch_next() and file_calls==['prepare','upload','share','info']
        assert len([event for event,_ in recorder.events if event=='managed_report_module_unavailable'])==1
        enabled=True
        wrong_scope={**row['script'],'report_directory':'syrup/unrelated'}
        write_json(registry,[{**row,'job_id':'syrup-morning-file-outside-scope','script':wrong_scope}])
        assert await tick()=={'failed':1}
        assert not await dispatcher.dispatch_next() and len(http_reads)==11
        native.approved_skills_root=None
        write_json(registry,[{**row,'job_id':'syrup-morning-disabled'}])
        assert await tick()=={'failed':1}
        assert len(http_reads)==11 and not await dispatcher.dispatch_next()
        original_frame=private_frame
        other_user=json.loads(private_frame)
        other_user['payload']['event']['user']='U2'
        private_frame=json.dumps(other_user).encode()
        write_json(registry,[{**row,'job_id':'syrup-morning-other-user'}])
        assert await tick()=={'origin_unavailable':1}
        assert len(http_reads)==11 and file_calls==['prepare','upload','share','info'] and notices==[]

        private_frame=original_frame
        native.approved_skills_root=approved/'skills'
        enabled=True
        prepare_error='missing_scope'
        write_json(registry,[{**row,'job_id':'syrup-morning-no-file-permission'}])
        assert await tick()=={'completed':1}
        assert await dispatcher.dispatch_next() and await dispatcher.dispatch_next()
        assert not await dispatcher.dispatch_next()
        assert len(notices)==1 and notices[0]['text']==REPORT_FAILURE_TEXT
        assert file_calls==['prepare','upload','share','info','prepare']

        prepare_error='unavailable'
        write_json(registry,[{**row,'job_id':'syrup-morning-upload-exhausted'}])
        assert await tick()=={'completed':1}
        async def dispatch_when_ready():
            # The outbox owns retry delays and channel pacing. A tick can find no
            # eligible job while an attempt or its failure notice is queued.
            async with asyncio.timeout(12):
                while not await dispatcher.dispatch_next():
                    await asyncio.sleep(.1)

        for _ in range(4):
            try:
                await dispatch_when_ready()
            except EffectNotApplied:
                continue
            raise AssertionError('A refused pre-share upload needs an unapplied effect')
        await dispatch_when_ready()
        assert not await dispatcher.dispatch_next()
        assert await tick()=={'already_claimed_or_busy':1}
        assert len(notices)==2 and all(item['channel']=='D1' and item['thread_ts']=='123.450000'
                                       and item['text']==REPORT_FAILURE_TEXT for item in notices)
        assert file_calls==['prepare','upload','share','info']+['prepare']*5
        assert len([value for kind,value in recorder.events if kind=='web_read_http_complete'])==17
        print(json.dumps({'cron':True,'postgres':True,'actual_native_script':True,'audited_https_reads':17,
            'holdings_git':True,'material':1,'within_threshold':1,'forward_returns':9,
            'automatic_estimated_weights':True,'missing_size_and_fx_disclosed':True,
            'fixture_zone':zone.key,'slot':saved['local_date'],'duplicate_suppressed':True,
            'closed_session_opened_no_market_feed':True,'stale_calendar_reported_incomplete':True,
            'exact_html_and_preview':True,'original_private_thread':True,
            'lost_share_reconciled_without_second_upload':True,'disabled_module_no_new_upload':True,'different_owner_refused':True,
            'file_outside_private_export_refused':True,'missing_scope_notice':True,
            'exhausted_upload_notice':True,'failure_notice_no_duplicate':True,'live_slack':False}))


if __name__=='__main__':
    asyncio.run(main())
