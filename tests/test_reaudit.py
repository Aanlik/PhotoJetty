"""Offline acceptance of the 1.5.0 re-audit fixes."""
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from app import backup_conflicts as conflicts
from app.authorized_mounts import AuthorizedVolume, migrate_legacy_bindings, probe_permission
from app.backup_scope import coverage
from app.config import Task
from app.destinations import Destinations
from app.notices import Notices
from app.trial_cleanup import cleanup_trials, preview_trials
from app.volume import RootFault


def task(folder='Photos', **kw):
    return Task.parse(dict(folder=folder, email='fixture@example.invalid', region='com', videos=True, **kw))


class Reaudit(unittest.TestCase):
    def test_save_revokes_previous_cleanup_grant_before_settings_can_return(self):
        from app.config import Config
        from app.runner import Runner
        from app.schedule_admin import ScheduleAdmin
        from app.scheduler import ScheduledTask
        from icloudpd.photojetty_cleanup import Cleanup

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            clock = SimpleNamespace(now=100)
            runner = Runner(root,None,None,schedule_clock=clock)
            self.addCleanup(runner.db.close)
            config = Config(root/'task.toml',ScheduledTask)
            admin = ScheduleAdmin(config,runner,clock)
            enabled = task(advanced={'delete_list':'list.txt'}).model_dump()
            admin.save(dict(version='new',task=enabled))
            a = config.read().task
            scope = ('primary',a.identity,conflicts.destination(a))

            def attempt(run, settings):
                inv = SimpleNamespace(db=runner.db, run=run, scope=scope, zone='test',
                                      volume=[1,2,3], settings=settings)
                worker=Cleanup(inv,{})
                result=worker.ticket('按清单删除','synthetic','rev','/sample.JPG',
                                     require_choice=True,evidence=['same-list'])
                runner.db.execute('DROP TABLE cleanup_candidates')
                return result

            self.assertFalse(attempt('before',conflicts.task_settings(a)))
            row, = conflicts.records(runner.db,'primary',a)
            self.assertTrue(conflicts.select_action(runner.db,'primary',a,row['id'],row['run'],'retry'))
            admin.save(dict(version=config.read().version,task=dict(enabled,display_name='新名称')))
            self.assertEqual(conflicts.records(runner.db,'primary',a)[0]['decision'],'retry')
            admin.save(dict(version=config.read().version,task=dict(enabled,advanced={})))
            admin.save(dict(version=config.read().version,task=enabled))
            conflicts.init(runner.db)
            self.assertFalse(attempt('after',conflicts.task_settings(config.read().task)))
            self.assertEqual(conflicts.records(runner.db,'primary',a)[0]['decision'],'open')

    def test_nested_formal_directory_and_unrelated_trial(self):
        with TemporaryDirectory() as tmp:
            base=Path(tmp).resolve()
            state=base/'state'; state.mkdir()
            root=base/'root'; root.mkdir()
            outer='ext-aaaaaaaaaaaa'; inner='ext-bbbbbbbbbbbb'
            volume=AuthorizedVolume(root,b'k'*32,root_id=outer,state=state)
            owner=task().identity
            keep,clean=('trial-'+n*24 for n in ('a','b'))
            for name in (keep,clean):
                with volume.target(name,owner):
                    (root/name/'sample.jpg').write_bytes(b'fixture')
            formal=root/keep/'Photos'; formal.mkdir()
            (formal/'keep.jpg').write_bytes(b'formal')
            registry=Destinations(state,None)
            registry.roots={outer:(root,root),inner:(root/keep,root/keep)}
            guard=registry.trial_guard(outer,iter([task(archive_root=inner),task('.',archive_root=outer)]))
            kwargs=dict(blocked=guard,valid_accounts={owner})
            self.assertEqual([r['name'] for r in preview_trials(volume,**kwargs)],[clean])
            result=cleanup_trials(volume,[keep,clean],**kwargs)
            self.assertEqual(result['skipped'],[keep])
            self.assertFalse((root/clean).exists())
            self.assertEqual((formal/'keep.jpg').read_bytes(),b'formal')
            self.assertTrue(registry.trial_guard(outer,[task(archive_root='ext-cccccccccccc')])(clean))
            registry.roots[inner]=(root,root)
            # A split output reserves its tree independently of the main output.
            self.assertTrue(registry.trial_guard(outer,[task('Another',archive_root=inner,
                            advanced={'video_directory':'Videos'})])('Videos'))

    def test_ledger_damage_does_not_enroll_replacement(self):
        with TemporaryDirectory() as tmp:
            base=Path(tmp); state=base/'state'; state.mkdir()
            root=base/'root'; root.mkdir()
            volume=AuthorizedVolume(root,b'x'*32,root_id='ext-aaaaaaaaaaaa',state=state)
            with volume.target('Photos',task().identity):
                pass
            ledger=state/'root-bindings.json'; receipt=state/'.root-bindings-initialized'
            original=ledger.read_bytes()
            receipt.unlink()
            volume.check()
            self.assertTrue(receipt.is_file())  # adopt a legacy ledger
            root.rename(base/'original'); root.mkdir()
            for broken in (None,b'[',b'{}',b'[]',b'["bad"]'):
                with self.subTest(broken=broken):
                    if broken is None:
                        ledger.unlink()
                    else:
                        ledger.write_bytes(broken)
                    self.assertFalse(probe_permission(volume)['needs_rebind'])
                    with self.assertRaisesRegex(RootFault,'binding_ledger'), volume.target('Photos',task().identity):
                        pass
                    with self.assertRaisesRegex(RootFault,'binding_ledger'):
                        volume.rebind_root()
                    self.assertFalse((root/'.photojetty-root').exists())
            ledger.write_bytes(original)
            self.assertTrue(probe_permission(volume)['needs_rebind'])
            root.rmdir(); (base/'original').rename(root)
            volume.check()

    def test_upgrade_missing_ledger_reserves_configured_root_only(self):
        with TemporaryDirectory() as tmp, sqlite3.connect(':memory:') as db:
            state=Path(tmp)
            old='ext-aaaaaaaaaaaa'; new='ext-bbbbbbbbbbbb'
            cfg=SimpleNamespace(read=lambda: SimpleNamespace(task=task(archive_root=old),repair=False))
            db.execute('CREATE TABLE backup_verified(root TEXT)')
            migrate_legacy_bindings(state,SimpleNamespace(items={'primary':SimpleNamespace(config=cfg)}),db)
            for rid in (old,new):
                root=state/rid; root.mkdir()
                volume=AuthorizedVolume(root,b'x'*32,root_id=rid,state=state)
                if rid==old:
                    with self.assertRaises(RootFault), volume.target('Photos',task().identity):
                        pass
                    self.assertFalse((root/'.photojetty-root').exists())
                else:
                    with volume.target('Photos',task().identity):
                        self.assertTrue((root/'.photojetty-root').is_file())

    def test_membership_bounded_across_restarts(self):
        with sqlite3.connect(':memory:') as db:
            t=task()
            conflicts.init(db)
            conflicts.observe(db,'primary',t,'base',[{'reason':'unverified'}])
            for idx in range(9):
                run=str(idx)
                conflicts.begin_scan(db,'primary',t,run)
                db.execute('UPDATE inventory_scan SET zone=? WHERE run=?',('zone',run))
                db.executemany('INSERT INTO inventory_asset VALUES(?,?,?,?,?)',
                               [(run,'zone',str(n),'master','rev') for n in range(100)])
                if idx in (2,3):
                    conflicts.init(db)  # process stopped before finish_scan
                else:
                    conflicts.finish_scan(db,run,'completed' if idx in (0,8) else 'incomplete',idx in (0,8))
                count=db.execute('SELECT count(*) FROM inventory_asset').fetchone()[0]
                self.assertEqual(count,100 if idx in (0,8) else 200)
            self.assertEqual(conflicts.count(db,'primary',t),1)

    def test_scope_changes_and_silent_retirement(self):
        t=task(); vol=[None,1,2]; current=coverage(t,vol)
        self.assertEqual(coverage(task(display_name='新名称'),vol),current)
        for changed in [task(advanced={'recent':1}),task(advanced={'library':'Other'}),task('Elsewhere')]:
            self.assertNotEqual(coverage(changed,vol),current)
        self.assertNotEqual(coverage(t,[None,1,3]),current)
        sent=[]; clock=SimpleNamespace(now=10)
        notices=Notices(':memory:',clock,lambda msg: sent.append(msg.kind) or 'sent',enabled=True,
                       subscriptions=['incomplete','recovered'])
        self.addCleanup(notices.close)
        old=f'{t.identity}:primary:old:backup'; new=f'{t.identity}:primary:{current}:backup'
        notices.incomplete(old,'账号','任务','backup',10,detail='incomplete')
        notices.retire_previous_scopes(t.identity,'primary','backup',new)
        notices.resolve_engine_faults(new)
        self.assertEqual(sent,['incomplete'])
        notices.incomplete(new,'账号','任务','backup',11,detail='incomplete')
        notices.resolve_engine_faults(new)
        notices.resolve_engine_faults(new)
        self.assertEqual(sent,['incomplete','incomplete','recovered'])

    def test_scoped_success_history_and_interrupted_run_survive_restart(self):
        from app.runner import Job, Runner
        with TemporaryDirectory() as tmp:
            state=Path(tmp)
            clock=SimpleNamespace(now=100)
            runner=Runner(state,None,None,schedule_clock=clock)
            t=task(); a=coverage(t,[None,1,2]); b=coverage(t,[None,1,3])
            for scope,at in [(a,100),(b,200)]:
                clock.now=at
                job=Job('backup',t.email,'primary',t.region); job.coverage=scope
                runner.log.start(job,t.identity)
                job.engine_summary={'listing_complete':True,'assets_failed':0}
                runner._finish(t,job,'completed',None)
            interrupted=Job('backup',t.email,'primary',t.region)
            runner.log.start(interrupted,t.identity)
            runner.db.execute("UPDATE runs SET coverage=? WHERE id=?",(a,interrupted.id))
            runner.close()
            runner=Runner(state,None,None,schedule_clock=clock)
            try:
                history=dict(runner.db.execute('SELECT coverage,at FROM backup_verified'))
                self.assertEqual(history,{a:100,b:200})
                scope=runner.db.execute('SELECT coverage FROM volume_observation WHERE run_id=?',
                                        (interrupted.id,)).fetchone()
                self.assertEqual(scope[0],a)
            finally:
                runner.close()

    def test_clearing_conflict_history_cannot_clear_or_release_decisions(self):
        with sqlite3.connect(':memory:') as db:
            conflicts.init(db)
            t=task()
            states=['open','keep','save','retry','running','interrupted','changed','verified','saved']
            for i,state in enumerate(states):
                conflicts.observe(db,'primary',t,'r',[dict(asset=str(i),reason='cleanup')])
                db.execute('UPDATE backup_conflict SET decision=? WHERE id=?',(state,i+1))
            self.assertEqual(conflicts.clear_history(db,scope=('primary',t.identity,conflicts.destination(t))),3)
            self.assertEqual(conflicts.count(db,'primary',t),6)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM backup_conflict').fetchone()[0],9)
            self.assertEqual({r['decision'] for r in conflicts.records(db,'primary',t)},set(states[:6]))

    def test_batch_is_atomic_and_run_log_clear_preserves_pending(self):
        from app.main import create
        from app.admin import Admin
        from app.config import Config
        from app.scheduler import ScheduledTask
        from fastapi.testclient import TestClient
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            cfg=Config(root/'config.toml',ScheduledTask)
            cfg.save(task().model_dump(),'new')
            snap=cfg.read()
            Admin(root).initialize('test-password-123')
            vol=SimpleNamespace(root=root,token=b'x'*32,check=lambda:None)
            app=create(root,vol,engine=lambda *a:None,allow_http=True)
            with TestClient(app,base_url='http://localhost') as client, sqlite3.connect(root/'runtime.db',isolation_level=None) as db:
                def post(op,payload):
                    return client.post('/api/'+op,json=payload,headers={'Origin':'http://localhost','X-PhotoJetty':'1'})
                self.assertEqual(post('login',{'password':'test-password-123'}).status_code,200)
                conflicts.observe(db,'primary',snap.task,'r',[{'asset':str(i),'reason':'unverified'} for i in range(3)])
                scope=dict(task_id='primary',version=snap.version)
                items=[dict(id=i,run='r',decision='open') for i in [1,2]]
                self.assertEqual(post('conflict-batch',scope|dict(choice='keep',items=[items[0],items[1]|{'run':'old'}])).status_code,409)
                self.assertEqual(db.execute('SELECT decision FROM backup_conflict WHERE id=1').fetchone()[0],'open')
                self.assertEqual(post('conflict-batch',scope|dict(choice='keep',items=items)).json(),{'updated':2})
                db.execute("UPDATE backup_conflict SET decision='verified' WHERE id=3")
                self.assertEqual(post('run-logs-clear',{}).status_code,200)
                rows=post('conflict-list',scope|dict(before=None)).json()['rows']
                self.assertEqual([(r['id'],r['decision']) for r in rows],[(2,'keep'),(1,'keep')])
                conflicts.observe(db,'primary',snap.task,'r',[{'asset':str(i),'reason':'unverified'} for i in range(4,7)])
                db.execute('UPDATE backup_conflict SET grouped=1 WHERE id>=4')
                self.assertEqual(post('dismiss-imports',scope|dict(through=5,count=3)).status_code,409)
                self.assertEqual(conflicts.pending_imports(db,'primary',snap.task),3)
                self.assertEqual(post('dismiss-imports',scope|dict(through=5,count=2)).json(),{'cleared':2})
                self.assertEqual([r['id'] for r in post('conflict-list',scope|dict(before=None,imports=True)).json()['rows']],[6])
