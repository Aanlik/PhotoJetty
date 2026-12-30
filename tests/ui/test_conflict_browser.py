"""Run after building web/. Synthetic choices never contact the backup engine."""
import asyncio
import re
from functools import partial
from http.server import SimpleHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from playwright.async_api import async_playwright,expect


async def run(url):
    state=dict(login=True,initialized=True,storage=True,manual=True,linked=True,version='one',appVersion='1.5.3',taskName='家庭相册',
               task=dict(email='example@example.invalid',region='com',folder='Photos',videos=True),
               archiveLabel='/archive',archiveRoots={},schedulerEnabled=True,conflictCount=2,pendingImports=1200,conflictHistory=1,queuedVerification=0,
               schedule=dict(rule=dict(mode='interval',hours=6),manual_paused=True,auth='verified',
                             timezone='UTC',pending=False,next=None),others={},history=[],recent=[],active=None)
    state['others']={'b'*32:dict(task=dict(email='other@example.invalid',folder='B',region='com',videos=True),
        version='two',taskName='其他任务',conflictCount=0,history=[],recent=[])}
    file_log = 'Downloaded /vol1/1000/Home/Photos/IMG_123456 原件.JPG'
    local_path = '/archive/Photos/IMG_4826.HEIC'
    cleanup_log = f'WARNING Cleanup held: 已登记的 XMP 缺失 — {local_path}'
    notice = '本轮云端清单不足以验证清理范围'
    summary = dict(scope='partial',scope_label='局部范围',scope_reasons=['仅最近 1 项'],
                   cloud_total=2,downloaded=1,skipped=0,deleted=0,errors=1,duration_sec=2)
    state['history'] = [
        dict(id='new-run',task_id='primary',started=200,stage='cleanup_pending',action='backup',
             summary=dict(summary,scope='full',scope_label='全量遍历',scope_reasons=[],errors=0,cleanup_held=1,conflict_count=3)),
        dict(id='old-run',task_id='primary',started=100,stage='incomplete',action='backup',scheduled=True,
             summary=dict(summary,cleanup_notice=notice)),
    ]
    decisions=[]
    cleared=[]
    clean_decisions={}
    local_actions=[]
    queued=[]
    recovery_paths=['/archive/Photos/.icloudpd-pruned/test-batch/recovery.json',
                    '/other/Photos/.icloudpd-pruned/test-batch/recovery.json']
    recovery_pending=False
    interrupted_cleanup_pending=False
    async def api(route):
        nonlocal recovery_pending, interrupted_cleanup_pending
        op=route.request.url.rsplit('/',1)[1]
        data=route.request.post_data_json or {}
        if op=='state': result=state
        elif op=='run-logs':
            logs = [dict(seq=1,run_id=data['run_id'],at=123,level='info',category='download',message=file_log)]
            if data['run_id']=='new-run':
                logs.append(dict(seq=2,run_id=data['run_id'],at=124,level='warn',category='delete',message=cleanup_log))
            result=dict(rows=[log for log in logs if not data.get('category') or log['category']==data['category']],
                        counts={cat:sum(log['category']==cat for log in logs)
                                for cat in ('download','skip','delete','error','auth','system')})
        elif op=='conflict-list':
            if data.get('history'):
                await route.fulfill(json={'rows':[dict(id=3,run='r',decision='saved',reason='xmp_preserved',path='/archive/海边日落.JPG.xmp')], 'more':False})
                return
            if data.get('queued'):
                await route.fulfill(json={'rows':[dict(id=99,run='r',decision='verify',reason='unverified',path='/archive/旧图库.JPG')], 'more':False})
                return
            if data.get('imports'):
                await route.fulfill(json={'rows':[dict(id=99,run='r',decision='open',reason='unverified',can_verify=True,path='/archive/旧图库.JPG')],'more':False})
                return
            if data['task_id']!='primary':
                await route.fulfill(json={'rows':[],'more':False})
                return
            second=data['before'] is not None
            result=dict(rows=[dict(id=1 if second else 2,run='r',decision=decisions[-1] if decisions and not second else 'open',
                                   asset='record-B',version='rev-7',component='AssetVersionSize:original',reason='size',expected=5,actual=1,can_save=not second,
                                   path='/archive/test-5.JPG' if not second else '/archive/other.JPG')],more=not second)
            if not second and data['task_id']=='primary' and not queued:
                result['verify_all']=dict(count=1200,through=99)
            if second:
                result['rows'] += [
                    dict(id=8,run='current',decision=clean_decisions.get(8,'open'),reason='cleanup',
                         rule='按清单删除',detail='请确认此项清理对象',can_retry=True,path='/archive/listed.JPG'),
                    dict(id=7,run='previous',decision='open',reason='cleanup',
                         rule='按清单删除',detail='请确认此项清理对象',stale_cleanup=True,path='/archive/listed.JPG'),
                ]
            if not second:
                result['rows'] += [dict(id=4,run='r',decision='allow_delete' if local_actions[-1:]==['allow-delete'] else 'open',
                    asset='record-D',reason='cleanup', rule='同步删除本地文件',detail='已登记的 XMP 缺失',
                    path=local_path,can_allow_delete=True,can_retry=True)]
        elif op=='cleanup-recovery-list':
            assert data==dict(before=None)
            result=dict(rows=[],more=False)
            common=dict(decision='interrupted',folder='Photos',archive_root='default',recovery_paths=recovery_paths)
            if recovery_pending:
                result['rows'].append(dict(common,id=10,run='crashed',task_alias='主任务',
                    reason='cleanup_recovery',path='/archive/Photos/live.JPG'))
            if interrupted_cleanup_pending:
                result['rows'].append(dict(common,id=11,run='interrupted-run',task_alias='任务 aaaaaaaa',
                    reason='cleanup',rule='同步删除本地文件',interrupted_state='partial',
                    path='/archive/Photos/partial.JPG'))
        elif op=='cleanup-recovery-ack':
            if data['id']==10:
                assert data==dict(id=10,run='crashed')
                recovery_pending=False
            else:
                assert data==dict(id=11,run='interrupted-run')
                interrupted_cleanup_pending=False
            state['cleanupRecoveryCount']=int(recovery_pending)+int(interrupted_cleanup_pending)
            result={}
        elif op=='conflict-verify-all':
            assert data==dict(task_id='primary',version='one',count=1200,through=99)
            queued.append(data['count'])
            state.update(pendingImports=0,queuedVerification=1200)
            result=dict(updated=1200)
        elif op=='dismiss-imports':
            assert data==dict(task_id='primary',version='one',through=99,count=1200)
            state['pendingImports']=0
            result={'cleared':1200}
        elif op=='conflict-batch':
            if data['items']==[dict(id=4,run='r',decision='allow_delete')]:
                local_actions.append(data['choice']);result={'updated':1}
            else:
                assert data['task_id']=='primary' and data['items']==[dict(id=2,run='r',decision='open')]
                decisions.append(data['choice']);result={'updated':1}
        elif op=='conflict-clear':
            cleared.append(data['task_id']);state['conflictHistory']=0;result={'cleared':1}
        elif op=='conflict-decision':
            if data['id']==8:
                assert data['run']=='current'
                clean_decisions[8]=data['choice']
            elif data['id']==4:
                assert data==dict(task_id='primary',version='one',id=4,run='r',choice=data['choice'])
                assert data['choice'] in ('allow-delete','open')
                local_actions.append(data['choice'])
            else:
                decisions.append(data['choice'])
            result={}
        elif op=='notice-list':
            result=dict(rows=[dict(id=7,kind='incomplete',delivery='local',occurred=100,resolved=False)],more=False,enabled=False)
        elif op=='notice-detail':
            result=dict(id=7,kind='incomplete',delivery='local',occurred=100,resolved=False,attempts=[],
                        source='正式备份',reason='云端清单不完整',action='events')
        else: result={}
        await route.fulfill(json=result)
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(channel='chrome')
        page=await browser.new_page(viewport={'width':1100,'height':920});page.set_default_timeout(4000)
        await page.route('**/api/**',api)
        await page.goto(url)
        await page.get_by_role('button',name='Apple 账号',exact=True).click()
        await expect(page.locator('.account-card')).to_have_count(2)
        await expect(page.get_by_text('备份异常记录（4）',exact=True)).to_have_count(0)
        await page.screenshot(path='/tmp/photojetty-accounts-desktop.png')
        await page.get_by_role('button',name='运行日志',exact=True).click()
        await expect(page.get_by_text('本次运行涉及 3 项冲突')).to_be_visible()
        await page.screenshot(path='/tmp/photojetty-log-conflicts.png')
        await page.get_by_role('button',name='查看当前冲突').click()
        await expect(page.get_by_label('按任务筛选')).to_have_value('primary')
        section=page.locator('.cf-panel')
        grant=section.get_by_role('button',name='放行删除',exact=True)
        local=section.locator('.cf-row').filter(has_text='IMG_4826.HEIC')
        await expect(grant).to_have_count(1)
        await local.get_by_role('button',name='放行删除').click()
        confirm=page.get_by_role('dialog')
        await expect(confirm.get_by_text(local_path,exact=False)).to_be_visible()
        await expect(confirm.get_by_text('不删除 iCloud 文件',exact=False)).to_be_visible()
        await confirm.get_by_role('button',name='取消',exact=True).click()
        assert not local_actions
        await grant.click()
        await confirm.screenshot(path='/tmp/photojetty-allow-delete-dialog.png')
        await confirm.get_by_role('button',name='放行删除',exact=True).click()
        await expect(local.get_by_text('待执行删除',exact=True)).to_be_visible()
        assert local_actions==['allow-delete']
        await page.get_by_label('选择记录 4',exact=True).check()
        await page.get_by_role('button',name='批量撤回').click()
        await expect(grant).to_be_visible()
        assert local_actions==['allow-delete','open']
        await grant.click()
        await confirm.get_by_role('button',name='放行删除',exact=True).click()
        await expect(local.get_by_text('待执行删除',exact=True)).to_be_visible()
        assert local_actions==['allow-delete','open','allow-delete']
        await local.get_by_role('button',name='撤回放行').click()
        await expect(grant).to_be_visible()
        assert local_actions==['allow-delete','open','allow-delete','open']
        await section.get_by_role('button',name='保留旧文件，下次另存一份').click()
        await expect(section.get_by_text('待另存',exact=False)).to_be_visible()
        await section.locator('.cf-row').filter(has_text='test-5.JPG').get_by_role('button',name='撤回选择').click()
        await section.get_by_role('button',name='下一页').click()
        await expect(section.get_by_text('other.JPG',exact=True)).to_be_visible()
        assert not await section.get_by_role('button',name='保留旧文件，下次另存一份').count()
        stale=section.locator('.cf-row').filter(has_text='来自旧任务设置')
        await expect(stale).to_be_visible()
        assert not await stale.get_by_role('button',name='下次复核并按规则处理').count()
        current=section.locator('.cf-row').filter(has_text='listed.JPG').filter(has_not_text='来自旧任务设置')
        await expect(grant).to_have_count(0)
        await current.get_by_role('button',name='下次复核并按规则处理').click()
        await page.get_by_role('dialog').get_by_role('button',name='重新核对',exact=True).click()
        await expect(current.get_by_text('待复核',exact=True)).to_be_visible()
        await current.get_by_role('button',name='撤回选择').click()
        await expect(current.get_by_text('待处理',exact=True)).to_be_visible()
        await section.get_by_role('button',name='上一页').click()
        await expect(section.get_by_text('test-5.JPG',exact=True)).to_be_visible()
        await section.screenshot(path='/tmp/photojetty-conflict-view.png')
        assert decisions==['save','open']
        await page.get_by_role('button',name='冲突处理',exact=True).click()
        await page.get_by_label('按任务筛选').select_option('primary')
        await expect(page.get_by_text('其他任务 · other@example.invalid',exact=True).last).not_to_be_visible()
        await expect(page.get_by_text('旧图库.JPG',exact=True)).not_to_be_visible()
        group=page.get_by_text('已有文件待核验 · 1200 项',exact=True)
        await group.click()
        await expect(page.get_by_text('旧图库.JPG',exact=True)).to_be_visible()
        await expect(page.get_by_role('button',name='下次核验并接纳')).to_be_visible()
        await section.screenshot(path='/tmp/photojetty-conflict-verification.png')
        await section.get_by_role('button',name='核验全部 1200 项').click()
        await page.get_by_role('dialog').get_by_role('button',name='排队核验',exact=True).click()
        await expect(section.get_by_role('button',name='核验全部 1200 项')).to_have_count(0)
        assert queued==[1200]
        await expect(group).to_have_count(0)
        await expect(section.get_by_text('已排队，下次备份核验 · 1200 项')).to_be_visible()
        await expect(section.get_by_text('2 条活跃异常')).to_be_visible()
        await expect(section.get_by_text('海边日落.JPG.xmp',exact=True)).not_to_be_visible()
        await section.get_by_text('已结束日志 · 1 项').click()
        await expect(section.get_by_text('海边日落.JPG.xmp',exact=True)).to_be_visible()
        await page.get_by_role('button',name='全选本页').click()
        await expect(page.get_by_text('已选 2 项')).to_be_visible()
        await page.get_by_role('button',name='取消全选').click()
        await page.get_by_label('选择记录 2',exact=True).check()
        await page.get_by_role('button',name='批量保留').click()
        await expect(page.get_by_text('已保留',exact=True)).to_be_visible()
        await page.get_by_role('button',name='清空已结束日志').click()
        await page.get_by_role('dialog').get_by_role('button',name='清空冲突日志',exact=True).click()
        await expect(page.get_by_role('button',name='全选本页')).to_be_enabled()
        assert cleared==['primary'] and decisions[-1]=='keep'
        await page.screenshot(path='/tmp/photojetty-conflict-center.png')
        state.update(pendingImports=1200,queuedVerification=0)
        mobile=await browser.new_page(viewport={'width':390,'height':844})
        await mobile.route('**/api/**',api)
        await mobile.goto(url)
        await mobile.get_by_role('button',name='Apple 账号',exact=True).click()
        await expect(mobile.locator('.account-card')).to_have_count(2)
        assert await mobile.locator('.account-card').evaluate_all('(cards)=>cards.every(card=>card.getBoundingClientRect().right<=innerWidth && card.scrollWidth<=card.clientWidth)')
        await mobile.screenshot(path='/tmp/photojetty-accounts-mobile.png')
        await mobile.get_by_role('button',name='冲突处理',exact=True).click()
        await mobile.get_by_label('按任务筛选').select_option('primary')
        await expect(mobile.get_by_text('2 条活跃异常')).to_be_visible()
        assert await mobile.locator('.shell > aside').evaluate('(el)=>el.offsetHeight<110')
        assert await mobile.locator('nav button, .cf-panel').evaluate_all('(els)=>els.every(el=>el.getBoundingClientRect().left>=0&&el.getBoundingClientRect().right<=innerWidth)')
        await mobile.screenshot(path='/tmp/photojetty-conflict-mobile.png')
        await mobile.get_by_role('button',name='放行删除',exact=True).click()
        mobile_dialog=mobile.get_by_role('dialog')
        assert await mobile_dialog.evaluate('(el)=>el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().right < innerWidth')
        await mobile_dialog.screenshot(path='/tmp/photojetty-allow-delete-mobile.png')
        await mobile_dialog.get_by_role('button',name='取消',exact=True).click()
        await mobile.locator('.cf-info summary').first.click()
        await expect(mobile.get_by_text('record-B · rev-7')).to_be_visible()
        await mobile.get_by_text('已有文件待核验 · 1200 项',exact=True).click()
        await expect(mobile.get_by_role('button',name='保留文件，隐藏提示')).to_be_visible()
        await mobile.get_by_role('button',name='隐藏全部 1200 条待核验提示').click()
        await mobile.get_by_role('dialog').get_by_role('button',name='隐藏提示',exact=True).click()
        await expect(mobile.get_by_text('已有文件待核验 · 1200 项',exact=True)).not_to_be_visible()
        await expect(mobile.get_by_text('IMG_4826.HEIC',exact=True)).to_be_visible()
        await mobile.close()
        await page.get_by_label('按任务筛选').select_option('b'*32)
        await expect(page.get_by_text('当前没有备份异常记录。')).to_be_visible()
        await page.get_by_role('button',name='系统设置',exact=True).click()
        await page.get_by_role('tab',name='通知记录').click()
        await page.locator('.notice-line').filter(has_text='备份未完整完成').click()
        await expect(page.get_by_text('云端清单不完整',exact=False)).to_be_visible()
        await page.get_by_role('button',name='运行日志',exact=True).click()
        await expect(page.get_by_text(file_log,exact=True)).to_be_visible()
        await expect(page.locator('.logs-rail-item').get_by_text('备份完成 · 清理待核对',exact=True)).to_be_visible()
        await page.get_by_role('tab',name=re.compile(r'^清理\s*1$')).click()
        await expect(page.get_by_text(cleanup_log,exact=True)).to_be_visible()
        await expect(page.get_by_text(file_log,exact=True)).to_have_count(0)
        await expect(page.locator('.coverage-cleanup-notice')).to_have_count(0)
        await page.locator('.logs-rail-item').filter(has_text='计划备份').click()
        await expect(page.locator('.coverage-cleanup-notice')).to_have_text(f'清理未完成：{notice}')
        await expect(page.get_by_text('清理待核对',exact=True)).to_have_count(0)
        await page.locator('.logs-master-detail').screenshot(path='/tmp/photojetty-cleanup-notice.png')
        recovery_pending=True
        interrupted_cleanup_pending=True
        state['cleanupRecoveryCount']=2
        state['task']['folder']='NewPhotos'
        await page.reload()
        await page.get_by_role('button',name='冲突处理',exact=True).click()
        await page.get_by_label('按任务筛选').select_option('primary')
        panel = page.get_by_role('region',name='清理恢复')
        recovery = panel.locator('.cf-row').filter(has_text='清理批次恢复')
        await expect(recovery.get_by_text('待核查',exact=True)).to_be_visible()
        await expect(recovery.get_by_text('原任务：主任务 · 原备份目录：Photos',exact=True)).to_be_visible()
        for path in recovery_paths:
            await expect(recovery.get_by_text(path,exact=True)).to_be_visible()
        await expect(recovery.get_by_role('checkbox')).to_have_count(0)
        await panel.screenshot(path='/tmp/photojetty-cleanup-recovery.png')
        await recovery.get_by_role('button',name='确认已处理').click()
        await expect(page.get_by_role('dialog').get_by_text('不会移动或删除文件',exact=False)).to_be_visible()
        await page.get_by_role('dialog').get_by_role('button',name='取消').click()
        await expect(recovery).to_be_visible()
        assert recovery_pending
        await recovery.get_by_role('button',name='确认已处理').click()
        await page.get_by_role('dialog').get_by_role('button',name='确认已处理').click()
        await expect(recovery).to_have_count(0)
        partial = panel.locator('.cf-row').filter(has_text='partial.JPG')
        await expect(partial.get_by_text('原任务：任务 aaaaaaaa · 原备份目录：Photos',exact=True)).to_be_visible()
        await expect(partial.get_by_text('待核查',exact=True)).to_be_visible()
        await expect(partial.get_by_text('部分文件可能已移入隔离目录',exact=False)).to_be_visible()
        await expect(partial.get_by_role('checkbox')).to_have_count(0)
        await partial.get_by_role('button',name='确认已处理').click()
        await page.get_by_role('dialog').get_by_role('button',name='确认已处理').click()
        await expect(partial).to_have_count(0)
        await expect(panel).to_have_count(0)
        await browser.close()


if __name__=='__main__':
    public=Path(__file__).resolve().parents[2]/'web/dist'
    with ThreadingHTTPServer(('127.0.0.1',0),partial(SimpleHTTPRequestHandler,directory=public)) as srv:
        Thread(target=srv.serve_forever,daemon=True).start()
        try: asyncio.run(run(f'http://127.0.0.1:{srv.server_port}'))
        finally: srv.shutdown()
