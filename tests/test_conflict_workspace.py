"""Offline workspace contracts: paging, snapshot rechecks and non-destructive visibility."""
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from fastapi.testclient import TestClient

from app import backup_conflicts as conflicts
from app.admin import Admin
from app.config import Config, Task
from app.main import create
from app.scheduler import ScheduledTask


class ConflictWorkspaceTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = self.root = Path(tmp.name).resolve()
        cfg = self.cfg = Config(root/'config.toml',ScheduledTask)
        task = Task.parse(dict(folder='Photos',email='fixture@example.invalid',region='com',videos=True))
        cfg.save(task.model_dump(),'new')
        self.snap = cfg.read()
        self.task = self.snap.task
        self.scope = dict(task_id='primary',version=self.snap.version)
        self.settings = conflicts.task_settings(self.task)
        other_id = 'b' * 32
        other_cfg = Config(root/f'task-{other_id}.toml',ScheduledTask)
        other_cfg.save(dict(task.model_dump(),folder='Other'),'new')
        self.other_scope = dict(task_id=other_id,version=other_cfg.read().version)
        Admin(root).initialize('test-password-123')
        vol = SimpleNamespace(root=root,token=b'x'*32,check=lambda:None)
        app = create(root,vol,engine=lambda *args:None,allow_http=True)
        self.client = TestClient(app,base_url='http://localhost')
        self.client.__enter__()
        self.addCleanup(self.client.__exit__,None,None,None)
        self.db = sqlite3.connect(root/'runtime.db',isolation_level=None)
        self.addCleanup(self.db.close)
        self.assertEqual(self.post('login',dict(password='test-password-123')).status_code,200)

    def post(self, op, data):
        return self.client.post('/api/'+op,json=data,headers={'Origin':'http://localhost','X-PhotoJetty':'1'})

    def call(self, op, view=None, reason='', **payload):
        scope = self.scope if view is None else dict(self.scope,view=view,reason=reason)
        result = self.post('conflict-workspace-'+op,scope|payload)
        self.assertEqual(result.status_code,200,result.text)
        return result.json()

    def observe(self, rows, run='r', task_id='primary'):
        conflicts.observe(self.db,task_id,self.task,run,rows)

    def get(self, key):
        return self.db.execute('SELECT decision,grouped,archived FROM backup_conflict WHERE id=?',(key,)).fetchone()

    def media(self, key, **overrides):
        return dict(path=f'/archive/file-{key}.jpg',reason='unverified',asset=f'asset-{key}',version='v',
                    zone='z',master='m',resource='original',stamp=[1,2,10],actual=10,expected=10,
                    settings=self.settings,can_save=True) | overrides

    def test_paging_filtered_selection_and_partial_batch(self):
        self.observe([self.media(i,reason='size',actual=9,can_save=i%2==0) for i in range(230)])
        self.observe([self.media(300,reason='transfer'),self.media(301,reason='xmp')])
        self.observe([self.media(0,reason='size',actual=9)],task_id='elsewhere')
        self.assertEqual(self.call('counts')['manual'],231)
        self.assertEqual(self.call('counts')['transfers'],1)
        first = self.call('list','manual','size',offset=0,limit=10)
        self.assertEqual([r['id'] for r in first['rows']],list(range(230,220,-1)))
        second = self.call('list','manual','size',offset=200,limit=200)
        self.assertEqual(len(second['rows']),30)
        self.assertEqual(second['offset'],200)
        selected = self.call('selection','manual','size')['items']
        self.assertEqual(len(selected),230)
        previews = [self.call('preview','manual','size',choice='save',items=selected[i:i+80])
                    for i in range(0,len(selected),80)]
        preview = dict(eligible=[entry for p in previews for entry in p['eligible']],
                       unavailable=sum(p['unavailable'] for p in previews))
        self.assertEqual(len(preview['eligible']),115)
        self.assertEqual(preview['unavailable'],115)
        self.assertEqual(self.get(1),('open',0,0))
        self.db.execute("UPDATE backup_conflict SET last_run='fresh' WHERE id=1")
        self.observe([self.media(302,reason='size',actual=9)],run='fresh')
        outcomes = [self.call('apply','manual','size',choice='save',items=preview['eligible'][i:i+80])
                    for i in range(0,len(preview['eligible']),80)]
        applied = {key:sum(o[key] for o in outcomes) for key in ('updated','changed','unavailable')}
        self.assertEqual(applied,dict(updated=114,changed=1,unavailable=0))
        self.assertEqual(self.get(1),('open',0,0))
        self.assertEqual(self.get(3),('save',0,0))
        self.assertEqual(self.get(232),('open',0,0))
        self.assertEqual(self.get(234),('open',0,0))
        self.assertEqual(self.call('counts')['queue'],114)
        self.assertEqual(self.post('conflict-workspace-list',
            dict(self.scope,view='manual',reason='',offset=0,limit=201)).status_code,422)
        self.assertEqual(self.post('conflict-workspace-apply',
            dict(self.scope,version='old',view='manual',reason='size',choice='keep',items=selected[:1])).status_code,409)

    def test_snapshot_applies_ten_thousand_in_twenty_steps_and_is_replay_safe(self):
        with self.db:
            self.db.execute('BEGIN')
            self.observe([self.media(i,reason='size',actual=9,can_save=i!=4) for i in range(1,10001)])
            self.observe([self.media(10001,reason='transfer')])
        selected = self.call('selection','manual','size',snapshot=True)
        token = selected['snapshot']
        self.assertEqual(selected['count'],10000)
        self.assertEqual([r['id'] for r in selected['items']],list(range(10000,0,-1)))
        self.db.execute("UPDATE backup_conflict SET last_run='fresh' WHERE id=2")
        self.observe([self.media(10002,reason='size',actual=9)])
        context = dict(self.scope,view='manual',reason='size',choice='save',snapshot=token)
        for altered in [dict(view='imports',reason='',choice='verify'),dict(reason=''),self.other_scope]:
            with self.subTest(altered=altered):
                self.assertEqual(self.post('conflict-workspace-preview',context | altered).status_code,409)
        plan = self.call('preview','manual','size',choice='save',snapshot=token)
        self.assertEqual({k:v for k,v in plan.items() if k!='preview'},
                         dict(eligible_count=9998,changed=1,unavailable=1))
        self.assertEqual(self.get(1),('open',0,0))
        self.db.execute("UPDATE backup_conflict SET last_run='fresh' WHERE id=3")
        self.db.execute("""UPDATE backup_conflict SET observation=json_set(observation,'$.can_save',0) WHERE id=5""")
        context |= dict(preview=plan['preview'])
        self.assertEqual(self.post('conflict-workspace-apply',dict(context,step=1)).status_code,409)
        baseline = 0
        for step in range(20):
            response = self.post('conflict-workspace-apply',dict(context,step=step))
            self.assertEqual(response.status_code,200,response.text)
            result = response.json()
            self.assertEqual(result['processed'],min(9998,baseline+500))
            self.assertEqual(result['total'],9998)
            self.assertEqual(result['done'],step==19)
            self.assertEqual(result['next_step'], None if step==19 else step+1)
            baseline = result['processed']
            if step in (0,19):
                saved = self.db.execute("SELECT count(*) FROM backup_conflict WHERE decision='save'").fetchone()[0]
                repeated = self.post('conflict-workspace-apply',dict(context,step=step))
                self.assertEqual(repeated.status_code,200,repeated.text)
                self.assertEqual(repeated.json(),result)
                self.assertEqual(self.db.execute("SELECT count(*) FROM backup_conflict WHERE decision='save'").fetchone()[0],saved)
        self.assertEqual(result,dict(updated=9996,changed=2,unavailable=0,processed=9998,total=9998,
                                     done=True,next_step=None))
        self.assertEqual([self.get(i)[0] for i in [1,2,3,4,5,10000,10001,10002]],
                         ['save','open','open','open','open','save','open','open'])
        self.cfg.save(dict(self.task.model_dump(),display_name='Edited'),self.snap.version)
        version = self.cfg.read().version
        self.assertNotEqual(version,self.snap.version)
        for attempted_version in [self.snap.version,version]:
            self.assertEqual(self.post('conflict-workspace-apply',
                                      dict(context,version=attempted_version,step=0)).status_code,409)

    def test_failed_snapshot_step_rolls_back_rows_and_progress_together(self):
        self.observe([self.media(i) for i in range(1,4)])
        token = self.call('selection','manual',snapshot=True)['snapshot']
        plan = self.call('preview','manual',choice='keep',snapshot=token)
        apply_args=dict(self.scope,view='manual',reason='',choice='keep',snapshot=token,preview=plan['preview'],step=0)
        self.db.executescript("""CREATE TRIGGER fixture_failure BEFORE UPDATE OF decision ON backup_conflict
             WHEN NEW.id=2 AND NEW.decision='keep' BEGIN SELECT RAISE(ABORT,'fixture failure'); END;""")
        self.assertEqual(self.post('conflict-workspace-apply',apply_args).status_code,503)
        self.assertEqual([self.get(i)[0] for i in range(1,4)],['open']*3)
        self.db.execute('DROP TRIGGER fixture_failure')
        result=self.post('conflict-workspace-apply',apply_args)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json(),dict(updated=3,changed=0,unavailable=0,processed=3,total=3,done=True,next_step=None))
        self.assertEqual([self.get(i)[0] for i in range(1,4)],['keep']*3)

    def test_hide_restore_excludes_finished_records_and_never_changes_queue(self):
        self.observe([self.media(i) for i in range(1,7)])
        self.db.execute("UPDATE backup_conflict SET grouped=1 WHERE id IN (1,2,3)")
        self.db.execute("UPDATE backup_conflict SET archived=1 WHERE id=2")   # Legacy hide.
        self.db.execute("UPDATE backup_conflict SET archived=1,decision='verified' WHERE id=3")
        self.db.execute("UPDATE backup_conflict SET decision='keep',keep=1 WHERE id=4")
        self.db.execute("UPDATE backup_conflict SET decision='verify' WHERE id=5")
        self.db.execute("UPDATE backup_conflict SET decision='changed',archived=1 WHERE id=6")
        self.assertEqual([r['id'] for r in self.call('list','hidden',offset=0,limit=10)['rows']],[2])
        queued_before=self.get(5)
        selection = self.call('selection','imports')['items']
        self.assertEqual([r['id'] for r in selection],[1])
        self.assertEqual(self.call('apply','imports',choice='dismiss',items=selection)['updated'],1)
        self.assertEqual(self.get(1),('open',1,1))
        self.assertEqual(self.get(5),queued_before)
        self.assertEqual(self.call('apply','queue',choice='dismiss',items=[dict(id=4,run='r',decision='keep')])['updated'],1)
        self.assertEqual(self.get(4),('keep',0,1))
        self.assertEqual(self.db.execute('SELECT keep FROM backup_conflict WHERE id=4').fetchone(),(1,))
        hidden=self.call('selection','hidden')['items']
        self.assertEqual([r['id'] for r in hidden],[4,2,1])
        self.assertEqual(self.call('apply','hidden',choice='restore',items=hidden)['updated'],3)
        self.assertEqual(self.get(4),('keep',0,0))
        self.assertEqual(self.get(1),('open',1,0))
        self.assertEqual(self.get(3),('verified',1,1))
        self.assertEqual(self.get(5),queued_before)
        self.assertEqual(self.call('counts')['hidden'],0)

    def test_changed_file_version_or_path_ownership_reappears_without_verifying(self):
        from icloudpd.photojetty_inventory import Inventory
        local = self.root/'archive'
        local.mkdir()
        zone = dict(zoneName='fixture')
        spec = dict(db=str(self.root/'runtime.db'),volume=[1,2,3],guard_fd=-1,roots=[str(local)])

        def seen(resource, path, run):
            conflicts.begin_scan(self.db,'primary',self.task,run)
            inv = Inventory(dict(spec,run=run),zone)
            try:
                return inv.candidate(resource,str(path),True,lambda _:self.fail('no download expected'))
            finally:
                inv.close()
                conflicts.finish_scan(self.db,run,'completed',False)

        for change in ('bytes','version','owner'):
            with self.subTest(change=change):
                path = local/f'{change}.JPG'
                path.write_bytes(b'photo')
                resource = dict(zone=zone,volume=spec['volume'],asset=change,master=change,
                                version='before',component='AssetVersionSize:original',resource='content',
                                media_type='image/jpeg',expected=5)
                _,_,observation=seen(resource,path,change+'-before')
                self.assertEqual(observation['reason'],'pending_import')
                key = self.db.execute('SELECT max(id) FROM backup_conflict').fetchone()[0]
                self.assertTrue(conflicts.select_action(self.db,'primary',self.task,key,change+'-before','keep'))
                self.assertEqual(self.call('apply','queue',choice='dismiss',items=[
                    dict(id=key,run=change+'-before',decision='keep')])['updated'],1)
                self.assertEqual(self.get(key),('keep',0,1))
                if change=='bytes':
                    path.write_bytes(b'other')
                elif change=='version':
                    resource.update(version='after')
                else:
                    resource.update(asset='other-owner',master='other-owner')
                _,verified,observation=seen(resource,path,change+'-after')
                self.assertFalse(verified)
                self.assertEqual(observation['reason'],'unverified')
                rows=self.call('list','manual',offset=0,limit=10)['rows']
                self.assertTrue(any(row['path']==str(path) and row['version']==resource['version'] for row in rows))
                self.assertNotIn(key,[r['id'] for r in self.call('list','hidden',offset=0,limit=10)['rows']])
                self.assertEqual(path.read_bytes(),b'other' if change=='bytes' else b'photo')

    def test_cleanup_batch_reviews_without_arming_and_legacy_endpoints_cannot_bypass(self):
        from icloudpd.photojetty_inventory import encode, stamp
        original = self.root/'photo.JPG'
        original.write_bytes(b'photo')
        local = conflicts.LOCAL_DELETE
        volume, zone = [1,2,3], 'fixture'
        original_stamp = stamp(original)

        def ticket(i,rule,settings,*,path=None,asset=True,valid=True):
            path = path or str(self.root/f'{i}.JPG')
            ids = [f'asset-{i}','v'] if asset else [None,None]
            gate=encode([rule,*ids,path,zone,volume,settings,None]) if valid else 'unbound'
            return self.media(i,reason='cleanup',rule=rule,path=path,asset=ids[0],version=ids[1],
                              can_retry=True,cleanup_settings=settings,gate=gate)

        self.observe([ticket(1,local,self.settings,path=str(original)),
                      ticket(2,'按清单删除',self.settings),
                      ticket(3,'隔离未认领文件',self.settings,asset=False),
                      ticket(4,'按天数清理云端','not-current'),
                      ticket(5,'按清单删除',self.settings,asset=False),
                      ticket(6,'隔离孤立文件',self.settings,valid=False),
                      ticket(7,'下载后删除云端原件',self.settings)])
        scope=('primary',self.task.identity,conflicts.destination(self.task))
        resource=dict(zone=zone,volume=volume,asset='asset-1',version='v',master='m',
                      resource='media',component='AssetVersionSize:original')
        self.db.execute('INSERT INTO inventory_reference VALUES(?,?,?,?,?,?,?,?)',
                        (*scope,encode(resource),str(original),encode(original_stamp),1,'r'))
        self.db.execute("UPDATE backup_conflict SET decision='retry' WHERE id=7")
        self.assertEqual(self.call('counts')['manual'],0)
        selection=self.call('selection','cleanup')['items']
        token=self.call('selection','cleanup',snapshot=True)['snapshot']
        cleanup=dict(self.scope,view='cleanup',reason='')
        review=dict(local_only=1,single_retry=2,queued=1,stale=1,blocked=2)
        self.assertEqual(self.call('preview','cleanup',choice='review',items=selection),
                         dict(eligible=selection,changed=0,unavailable=0,review=review))
        self.assertEqual(self.call('preview','cleanup',choice='review',snapshot=token),
                         dict(eligible_count=7,changed=0,unavailable=0,review=review))
        for op in ('preview','apply'):
            for choice in ('retry','allow-delete'):
                self.assertEqual(self.post('conflict-workspace-'+op,dict(cleanup,choice=choice,items=selection)).status_code,422)
                self.assertEqual(self.post('conflict-workspace-'+op,dict(cleanup,choice=choice,snapshot=token)).status_code,422)
        self.assertEqual(self.post('conflict-workspace-apply',dict(cleanup,choice='review',items=selection)).status_code,422)
        self.assertEqual(self.post('conflict-batch',dict(self.scope,choice='retry',items=selection)).status_code,422)
        first=selection[-1]
        self.assertEqual(self.post('conflict-batch',dict(self.scope,choice='retry',items=[first])).status_code,409)
        self.assertEqual(self.post('conflict-decision',dict(self.scope,choice='retry',id=1,run='r')).status_code,409)
        self.assertEqual(self.call('preview','cleanup',choice='retry',items=[first]),
                         dict(eligible=[],changed=0,unavailable=1))
        self.assertEqual([self.get(i)[0] for i in range(1,8)], ['open']*6+['retry'])
        self.assertEqual(self.post('conflict-decision',dict(self.scope,choice='retry',id=2,run='r')).status_code,409)
        current = next(row for row in selection if row['id']==2)
        self.assertEqual(self.post('conflict-decision',dict(self.scope,choice='retry',id=2,run='r',revision=current['revision'])).status_code,200)
        self.assertEqual(self.get(2),('retry',0,0))
        self.assertEqual(self.get(1),('open',0,0))
        self.assertEqual(original.read_bytes(),b'photo')

    def test_upgrade_surfaces_revoked_local_retry_without_consuming_the_ticket(self):
        raw = dict(path=str(self.root/'original.jpg'),reason='cleanup',rule=conflicts.LOCAL_DELETE,
                   asset='asset',version='v',detail='归属尚待核验',can_retry=True,cleanup_settings=self.settings)
        self.observe([raw])
        self.db.execute("UPDATE backup_conflict SET decision='retry',archived=1,excluded_run='older'")
        conflicts.init(self.db)
        row, = self.call('list','cleanup',offset=0,limit=10)['rows']
        self.assertTrue(row['retry_revoked'])
        self.assertFalse(row['can_retry'])
        self.assertEqual(row['detail'],raw['detail'])
        original = self.db.execute('SELECT observation,approval_stamp,excluded_run FROM backup_conflict WHERE id=1').fetchone()
        self.assertEqual((json.loads(original[0]),*original[1:]),(raw,None,None))
        self.assertEqual(self.get(1),('open',0,0))

    def test_local_delete_preview_and_apply_require_current_verified_file(self):
        from icloudpd.photojetty_inventory import encode, stamp
        path = self.root/'photo.JPG'
        path.write_bytes(b'photo')
        rule='同步删除本地文件'
        scope=('primary',self.task.identity,conflicts.destination(self.task))
        zone, volume = {'name':'fixture'}, [1,2,3]
        resource=dict(zone=zone,volume=volume,asset='asset-1',version='v',master='m',
                      resource='media',component='AssetVersionSize:original')
        self.observe([self.media(1,path=str(path),reason='cleanup',rule=rule,can_retry=True,
            cleanup_settings=self.settings,gate=encode([rule,'asset-1','v',str(path),zone,volume,self.settings,None]))])
        items=self.call('selection','cleanup')['items']
        self.assertEqual(self.call('preview','cleanup',choice='allow-delete',items=items)['unavailable'],1)
        self.db.execute('INSERT INTO inventory_reference VALUES(?,?,?,?,?,?,?,?)',
                        (*scope,encode(resource),str(path),encode(stamp(path)),1,'r'))
        self.assertEqual(self.call('preview','cleanup',choice='allow-delete',items=items)['eligible'],items)
        path.write_bytes(b'changed')
        self.assertEqual(self.call('apply','cleanup',choice='allow-delete',items=items)['updated'],0)
        self.assertEqual(self.get(1),('open',0,0))
        self.assertEqual(path.read_bytes(),b'changed')

        self.db.execute('UPDATE inventory_reference SET stamp=? WHERE path=?',
                        (encode(stamp(path)),str(path)))
        self.assertEqual(self.call('apply','cleanup',choice='allow-delete',items=items)['updated'],1)
        counts = self.call('counts')
        self.assertEqual(counts['cleanup_pending'],dict(local=1,cloud=0,isolation=0))
        self.assertEqual(counts['queue'],0)
        approved, = self.call('selection','cleanup')['items']
        self.assertEqual(self.call('apply','cleanup',choice='open',items=[approved])['updated'],1)
        self.assertEqual(self.call('counts')['cleanup_pending'],dict(local=0,cloud=0,isolation=0))
        self.assertEqual(path.read_bytes(),b'changed')
        self.assertEqual(self.call('apply','cleanup',choice='allow-delete',items=items)['changed'],1)
        self.assertEqual(self.call('counts')['cleanup_pending']['local'],0)
        fresh=self.call('selection','cleanup')['items']
        self.assertEqual(self.call('apply','cleanup',choice='allow-delete',items=fresh)['updated'],1)


    def test_state_tracks_scoped_row_changes_even_when_counts_stay_the_same(self):
        def state():
            response = self.client.get('/api/state')
            self.assertEqual(response.status_code,200,response.text)
            return response.json()

        self.observe([self.media(1,reason='size',actual=9)])
        before = state()
        original = before['conflictRevision']
        self.assertEqual(before['manualConflictCount'],1)
        self.db.execute('UPDATE backup_conflict SET decision=decision')
        self.assertEqual(state()['conflictRevision'],original)
        self.db.execute("UPDATE backup_conflict SET last_run='another-run' WHERE id=1")
        after = state()
        self.assertGreater(after['conflictRevision'],original)
        self.assertEqual(after['manualConflictCount'],1)
        self.observe([self.media(2,reason='size',actual=9)],task_id='elsewhere')
        self.assertEqual(state()['conflictRevision'],after['conflictRevision'])

        rules = sorted(conflicts.CLOUD_RETRY_RULES) + sorted(conflicts.ISOLATION_RETRY_RULES)
        self.observe([self.media(i,reason='cleanup',rule=rule) for i, rule in enumerate(rules,3)])
        self.db.execute("UPDATE backup_conflict SET decision='retry' WHERE task='primary' AND id>=3")
        before = state()
        self.assertEqual(before['cleanupPending'],dict(local=0,cloud=3,isolation=2))
        self.assertEqual(self.call('counts')['queue'],0)
        self.db.execute("UPDATE backup_conflict SET decision='open' WHERE id=3")
        after = state()
        self.assertGreater(after['conflictRevision'],before['conflictRevision'])
        self.assertEqual(after['cleanupPending'],dict(local=0,cloud=2,isolation=2))


if __name__ == '__main__':
    unittest.main()
