"""Exercise the built workspace with synthetic data and bounded API requests."""
import asyncio
import os
import re
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from playwright.async_api import async_playwright, expect


async def run(url):
    primary = 'primary'
    secondary = 'b'*32
    folder = '/archive/Photos'
    filename = 'IMG_4826.HEIC'
    long_english = 'IMG_' + 'UnspacedOriginalFileName' * 9 + '.HEIC'
    long_mixed = 'IMG_20261230_' + '家庭相册BackupOriginal高清原件' * 10 + '.HEIC'
    file_log = f'Downloaded {folder}/IMG_123456 原件.JPG'
    cleanup_log = f'WARNING Cleanup held: 已登记的 XMP 缺失 — {folder}/{filename}'
    notice = '本轮云端清单不足以验证清理范围'
    summary = dict(scope='partial',scope_label='局部范围',scope_reasons=['仅最近 1 项'],
                   cloud_total=2,downloaded=1,skipped=0,deleted=0,errors=1,duration_sec=2)
    state = dict(login=True,initialized=True,storage=True,manual=True,linked=True,
                 version='one',appVersion='1.7.1',taskName='家庭相册',
                 task=dict(email='example@example.invalid',region='com',folder='Photos',videos=True),
                 archiveLabel='/archive',archiveRoots={},schedulerEnabled=True,
                 schedule=dict(rule=dict(mode='interval',hours=6),manual_paused=True,auth='verified',
                               timezone='UTC',pending=False,next=None),recent=[],active=None)
    state['others'] = {secondary:dict(task=dict(email='other@example.invalid',folder='B',region='com',
        videos=True),version='two',taskName='其他任务',history=[],recent=[])}
    state['history'] = [
        dict(id='new-run',task_id=primary,started=200,stage='cleanup_pending',action='backup',
             summary=dict(summary,scope='full',scope_label='全量遍历',scope_reasons=[],errors=0,
                          cleanup_held=1,conflict_count=3)),
        dict(id='old-run',task_id=primary,started=100,stage='incomplete',action='backup',scheduled=True,
             summary=dict(summary,cleanup_notice=notice)),
    ]
    rows = [
        dict(id=i,run='f'*24,decision='open',reason='size',path=f'{folder}/IMG_{i:04}.JPG',
             can_save=i%2==0,asset=f'record-{i}',version='rev-7',expected=5,actual=1)
        for i in range(1,231)
    ]
    rows[229]['path'] = f'{folder}/{long_english}'
    rows[227]['path'] = f'{folder}/{long_mixed}'
    rows += [
        dict(id=301,run='old-run',decision='open',reason='transfer',path=f'{folder}/下载未完成.JPG'),
        dict(id=302,run='r',decision='saved',reason='xmp_preserved',path=f'{folder}/海边日落.JPG.xmp'),
        dict(id=303,run='r',decision='open',reason='unverified',can_verify=True,can_dismiss=True,grouped=True,path=f'{folder}/旧图库.JPG'),
        dict(id=304,run='r',decision='open',reason='cleanup',rule='同步删除本地文件',
             detail='已登记的 XMP 缺失',can_allow_delete=True,retry_revoked=True,path=f'{folder}/{filename}'),
        dict(id=305,run='current',decision='open',reason='cleanup',rule='按清单删除',
             detail='核对清单指定的文件',can_retry=True,path=f'{folder}/清单照片.JPG'),
        dict(id=306,run='previous',decision='open',reason='cleanup',stale_cleanup=True,path=f'{folder}/旧设置.JPG'),
    ]
    for row in rows:
        row["revision"] = 0
    recovery_paths = [f'{folder}/.icloudpd-pruned/test-batch/recovery.json',
                      '/other/Photos/.icloudpd-pruned/test-batch/recovery.json']
    recoveries = []
    calls = []
    snapshots = {}
    accelerated_calls = []
    snapshot_previews = []
    cleared = []
    failed_keep_chunk = False

    def belongs(row, view):
        a,d = row.get('archived'),row['decision']
        reason = row['reason']
        if view=='hidden':
            return a and reason=='unverified'
        if a:
            return False
        if view=='history':
            return d in ('saved','changed','verified')
        if view=='cleanup':
            return reason=='cleanup'
        if view=='transfers':
            return reason=='transfer'
        if view=='queue':
            return d in ('keep','verify','save','running')
        if view=='imports':
            return row.get('grouped') and d=='open'
        return d in ('open','mismatch') and not row.get('grouped')

    secondary_hidden = []

    def find(task,view,reason=''):
        if task == secondary and view == 'hidden':
            return secondary_hidden
        if task!=primary:
            return []
        result = [row for row in rows if belongs(row,view)]
        if view=='manual':
            result = [r for r in result if r['reason'] not in ('cleanup','transfer')]
            if reason:
                result = [r for r in result if r['reason']==reason]
        return sorted(result,key=lambda r:r['id'],reverse=True)

    unfinished_batches = 0

    def counts(task):
        result = {v:len(find(task,v)) for v in ('manual','imports','queue','cleanup','hidden','history','transfers')}
        eligible = [row['id'] for row in find(task,'imports') if row.get('can_verify')]
        if eligible:
            result['verify_all']=dict(count=len(eligible),through=max(eligible),revision=0)
        result['unfinished_batches'] = unfinished_batches if task==primary else 0
        result['batch_tokens'] = ['a'*32,'b'*32][:result['unfinished_batches']]
        return result

    def item(row):
        return {k:row[k] for k in ('id','run','decision','revision') if k in row}

    async def api(route):
        nonlocal failed_keep_chunk, unfinished_batches
        op = route.request.url.rsplit('/',1)[1]
        data = route.request.post_data_json or {}
        result = {}
        if op=='state':
            c = counts(primary)
            result = dict(state,manualConflictCount=c['manual'],taskConflictCount=c['manual']+c['cleanup'],
                          pendingImports=c['imports'],fileQueueCount=c['queue'],queuedVerification=c['queue'],
                          hiddenImports=c['hidden'],conflictHistory=c['history'],cleanupRecoveryCount=len(recoveries))
        elif op=='run-logs':
            logs = [dict(seq=1,run_id=data['run_id'],at=123,level='info',category='download',message=file_log)]
            if data['run_id']=='new-run':
                logs.append(dict(seq=2,run_id=data['run_id'],at=124,level='warn',category='delete',message=cleanup_log))
            result = dict(rows=logs,counts={cat:sum(row['category']==cat for row in logs) for cat in
                ('download','skip','delete','error','auth','system')})
        elif op=='conflict-workspace-counts':
            result = counts(data['task_id'])
        elif op in ('conflict-workspace-list','conflict-workspace-selection','conflict-workspace-preview','conflict-workspace-apply'):
            found = find(data['task_id'],data['view'],data['reason'])
            if op.endswith('list'):
                start = min(data['offset'],max(0,((len(found)-1)//data['limit'])*data['limit']))
                result = dict(rows=found[start:start+data['limit']],total=len(found),offset=start)
            elif op.endswith('selection'):
                assert data['snapshot'] is True
                token = f'snapshot-{len(snapshots)}'
                items = [item(row) for row in found]
                snapshots[token] = dict(items=items)
                result = dict(items=items,snapshot=token,count=len(items))
            else:
                assert len(route.request.post_data.encode())<=8192
                selected = snapshots[data['snapshot']] if 'snapshot' in data else None
                if selected is not None:
                    assert 'items' not in data
                    items = selected['items']
                else:
                    assert len(data['items'])<=80
                    items = data['items']
                snapshot = {entry['id']:entry for entry in items}
                matches = [row for row in found if item(row)==snapshot.get(row['id'])]
                choice = data['choice']
                eligible = [row for row in matches if (choice!='save' or row.get('can_save')) and
                            (choice!='verify' or row.get('can_verify')) and
                            (choice!='retry' or row.get('can_retry')) and
                            (choice!='allow-delete' or row.get('can_allow_delete'))]
                changed, unavailable = len(snapshot)-len(matches),len(matches)-len(eligible)
                result = dict(changed=changed,unavailable=unavailable)
                if op.endswith('preview'):
                    if choice=='review':
                        assert data['view']=='cleanup'
                        result['review']=dict(local_only=sum(bool(r.get('can_allow_delete')) for r in eligible),
                            single_retry=sum(bool(r.get('can_retry')) for r in eligible),queued=0,
                            stale=sum(bool(r.get('stale_cleanup')) for r in eligible),blocked=0)
                    if selected is not None:
                        snapshot_previews.append(choice)
                        selected.update(eligible=eligible,progress=0,next_step=0)
                        result.update(eligible_count=len(eligible))
                        if choice!='review':
                            result['preview']='preview-'+data['snapshot']
                    else:
                        result['eligible']=[item(row) for row in eligible]
                else:
                    assert choice!='review'
                    if selected is not None:
                        assert data['preview']=='preview-'+data['snapshot']
                        step = data['step']
                        accelerated_calls.append((choice,step))
                        assert step<=selected['next_step']
                        total = len(selected['eligible'])
                        if step==selected['next_step']:
                            batch = selected['eligible'][selected['progress']:selected['progress']+80]
                            for row in batch:
                                row['decision']=choice
                            selected['progress'] += len(batch)
                            selected['next_step'] += 1
                            if step==0:
                                # The first step was committed, but the reply was lost.
                                return await route.fulfill(json={},status=503)
                        progress = selected['progress']
                        return await route.fulfill(json=dict(updated=progress,changed=0,unavailable=0,
                            processed=progress,total=total,done=progress==total,
                            next_step=None if progress==total else selected['next_step']))
                    if choice=='keep' and any(previous=='keep' for previous,_ in calls):
                        failed_keep_chunk=True
                        await route.fulfill(json={},status=503)
                        return
                    calls.append((choice,list(snapshot)))
                    for row in eligible:
                        if choice in ('restore','dismiss'):
                            row['archived']=choice=='dismiss'
                        else:
                            row['decision']=choice.replace('-','_')
                            if choice=='verify':
                                row['grouped']=False
                    result['updated']=len(eligible)
        elif op=='conflict-workspace-discard':
            assert data==dict(task_id=primary,version='one',batches=['a'*32,'b'*32])
            result=dict(cleared=unfinished_batches)
            unfinished_batches=0
        elif op=='conflict-verify-all':
            expected = counts(primary)['verify_all']
            assert data==dict(task_id=primary,version='one',**expected)
            for row in find(primary,'imports'):
                if row['id']<=data['through'] and row['can_verify']:
                    row.update(decision='verify',grouped=False)
            result=dict(updated=expected['count'])
        elif op=='conflict-clear':
            cleared.append(data['task_id'])
            found=find(data['task_id'],'history')
            for row in found:
                row['archived']=True
            result=dict(cleared=len(found))
        elif op=='cleanup-recovery-list':
            eligible=[r for r in sorted(recoveries,key=lambda row:row['id'],reverse=True)
                      if data['before'] is None or r['id']<data['before']]
            result=dict(rows=eligible[:20],more=len(eligible)>20)
        elif op=='cleanup-recovery-ack':
            row=next(row for row in recoveries if row['id']==data['id'] and row['run']==data['run'])
            recoveries.remove(row)
        elif op=='notice-list':
            result=dict(rows=[dict(id=7,kind='incomplete',delivery='local',occurred=100,resolved=False)],more=False,enabled=False)
        elif op=='notice-detail':
            result=dict(id=7,kind='incomplete',delivery='local',occurred=100,resolved=False,attempts=[],
                        source='正式备份',reason='云端清单不完整',action='events')
        await route.fulfill(json=result)

    capture = os.environ.get('PHOTOJETTY_CAPTURE_DIR')

    async def verify_drawer(page, label):
        sheet = page.locator('.cw-sheet')
        assert await sheet.evaluate('''(d) => {
            const h=d.querySelector('.cw-sheet-head').getBoundingClientRect();
            const b=d.querySelector('.cw-sheet-body').getBoundingClientRect();
            const close=d.querySelector('.cw-icon-button').getBoundingClientRect();
            return Math.abs(b.top-h.bottom)<2 && h.right-close.right<23 &&
                d.getBoundingClientRect().right<=innerWidth && d.scrollWidth<=d.clientWidth;
        }''')
        if capture:
            await page.screenshot(path=str(Path(capture)/f'conflict-{label}-drawer.png'))

    async def goto(page, name):
        await page.get_by_role('button',name=name,exact=True).click()

    async def approve(page, action):
        await page.locator('.app-confirm').get_by_role('button',name=action,exact=True).click()

    async with async_playwright() as pw:
        browser=await pw.chromium.launch(channel='chrome')
        page=await browser.new_page(viewport={'width':1100,'height':920})
        page.set_default_timeout(6000)
        await page.route('**/api/**',api)
        await page.goto(url)

        await goto(page,'Apple 账号')
        await expect(page.locator('.account-card')).to_have_count(2)
        await goto(page,'运行日志')
        await expect(page.get_by_text('本次运行记录了 3 项文件异常')).to_be_visible()
        await page.get_by_role('button',name='前往冲突处理').click()
        await expect(page.get_by_label('按任务筛选')).to_have_value(primary)
        manual=page.get_by_role('region',name='人工待办')
        drawer=page.locator('.cw-sheet')
        await expect(manual.locator('.cw-row')).to_have_count(10)
        await manual.get_by_role('button', name='IMG_0226.JPG', exact=True).click()
        await expect(drawer.get_by_role('button', name='下载并另存', exact=True)).to_be_visible()
        await drawer.get_by_role('button', name='关闭文件详情').click()
        size=manual.get_by_label('人工待办每页显示条数')
        await expect(size).to_have_value('10')
        await manual.get_by_role('checkbox',name='全选本页').check()
        await manual.get_by_role('button',name='下一页').click()
        await expect(manual.get_by_text('已选 10 项')).to_be_visible()
        await manual.get_by_label('选择 IMG_0220.JPG',exact=True).check()
        await size.select_option('200')
        await expect(manual.locator('.cw-row')).to_have_count(200)
        await expect(manual.get_by_text('已选 11 项')).to_be_visible()
        await expect(manual.get_by_text('第 1–200 项 / 共 230 项')).to_be_visible()
        await page.set_viewport_size(dict(width=390,height=844))
        for name in (long_english,long_mixed):
            button=manual.get_by_role('button',name=name,exact=True)
            assert await button.evaluate('''b=>{
                const s=b.firstElementChild;
                return document.documentElement.scrollWidth===innerWidth
                    && b.getBoundingClientRect().right<=innerWidth
                    && s.scrollHeight>s.clientHeight && getComputedStyle(b).whiteSpace==='normal';
            }''')
            await button.click()
            await expect(drawer.get_by_role('heading',name=name,exact=True)).to_be_visible()
            await expect(drawer.get_by_text(f'{folder}/{name}',exact=True)).to_be_visible()
            await verify_drawer(page,'long-filename')
            await drawer.get_by_role('button',name='关闭文件详情').click()
        last=manual.get_by_label('选择 IMG_0031.JPG',exact=True)
        await last.check()
        batch=manual.get_by_role('group',name='批量操作')
        await expect(batch.get_by_text('已选 12 项')).to_be_in_viewport()
        await expect(batch.get_by_role('button',name='下载并另存')).to_be_in_viewport(ratio=1)
        if capture:
            await page.screenshot(path=Path(capture)/'conflict-mobile-200th-selection.png')
        await manual.get_by_label('选择 IMG_0130.JPG',exact=True).evaluate(
            "b=>b.scrollIntoView({block:'center'})")
        await expect(batch.get_by_role('button',name='下载并另存')).to_be_in_viewport(ratio=1)
        await expect(manual.get_by_role('button',name='下一页')).not_to_be_in_viewport()
        assert await batch.evaluate('''b=>[...b.querySelectorAll('button')].every(button=>{
            const r=button.getBoundingClientRect();
            return button.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
        })''')
        if capture:
            await page.screenshot(path=Path(capture)/'conflict-mobile-sticky-batch.png')
        await manual.get_by_role('button',name='下一页').click()
        await expect(manual.locator('.cw-row')).to_have_count(30)
        await expect(batch.get_by_text('已选 12 项')).to_be_visible()
        await page.set_viewport_size(dict(width=1100,height=920))
        await manual.get_by_role('button',name='大小不一致',exact=True).click()
        await expect(manual.get_by_text('已选 12 项')).to_have_count(0)
        await manual.get_by_role('button',name='选择当前筛选全部').click()
        await expect(manual.get_by_text('已选 230 项')).to_be_visible()
        await expect(manual.get_by_role('checkbox',name='全选本页')).to_be_checked()
        await manual.get_by_role('button',name='下载并另存').click()
        await expect(page.locator('.app-confirm')).to_contain_text('将跳过 115 项')
        await expect(page.locator('.app-confirm')).to_contain_text('iCloud 原件下载到 NAS')
        await expect(page.locator('.app-confirm')).to_contain_text('不覆盖现有文件')
        await approve(page,'下载并另存')
        await expect(manual.get_by_role('status')).to_contain_text('已更新 115 项，跳过 115 项')
        assert snapshot_previews==['save']
        assert accelerated_calls==[('save',0),('save',0),('save',1)]
        await expect(manual.locator('.cw-row')).to_have_count(115)
        await manual.get_by_role('button',name='IMG_0229.JPG',exact=True).click()
        await expect(drawer.get_by_text('record-229',exact=True)).to_be_visible()
        await verify_drawer(page,'desktop')
        await drawer.get_by_role('button',name='关闭文件详情').click()
        await manual.get_by_label('选择 IMG_0229.JPG').check()
        await page.get_by_label('按任务筛选').select_option(secondary)
        await expect(manual.get_by_text('当前没有需要你决定的文件')).to_be_visible()
        await page.get_by_label('按任务筛选').select_option(primary)
        await expect(manual.locator('.cw-row')).to_have_count(10)
        await expect(manual.get_by_text('已选 1 项',exact=True)).to_have_count(0)

        queue=page.locator('.cw-fold').filter(has=page.get_by_role('button',name=re.compile('^处理队列')))
        await queue.get_by_role('button',name=re.compile('^处理队列')).click()
        await expect(queue.get_by_label('处理队列每页显示条数')).to_have_value('10')
        await queue.get_by_label('处理队列每页显示条数').select_option('200')
        await expect(queue.locator('.cw-row')).to_have_count(115)
        unfinished_batches=2
        await page.reload()
        await goto(page,'冲突处理')
        await manual.get_by_role('button',name='放弃剩余批次').click()
        await expect(page.get_by_role('dialog',name='放弃剩余批量操作？')).to_contain_text('已提交的变更会保留')
        await approve(page,'放弃剩余操作')
        await expect(manual.get_by_role('button',name='放弃剩余批次')).to_have_count(0)
        assert len(find(primary,'queue'))==115
        await queue.get_by_role('button',name=re.compile('^处理队列')).click()
        await queue.get_by_label('处理队列每页显示条数').select_option('200')

        imports=page.locator('.cw-fold').filter(has=page.get_by_role('button',name=re.compile('^已有文件待核验')))
        await imports.get_by_role('button',name=re.compile('^已有文件待核验')).click()
        await expect(imports.get_by_label('已有文件每页显示条数')).to_have_value('10')
        await imports.get_by_label('已有文件每页显示条数').select_option('200')
        await imports.get_by_role('button',name='旧图库.JPG',exact=True).click()
        await drawer.get_by_role('button',name='隐藏提示').click()
        await approve(page,'隐藏提示')
        await expect(imports.get_by_role('button',name='旧图库.JPG',exact=True)).to_have_count(0)
        await imports.get_by_role('button',name='已隐藏 1').click()
        await imports.get_by_role('button',name='旧图库.JPG',exact=True).click()
        await drawer.get_by_role('button',name='恢复提示').click()
        await approve(page,'恢复提示')
        await expect(imports.get_by_role('button',name='已隐藏 0')).to_be_visible()
        await imports.get_by_role('button',name='核验本任务符合条件的 1 项').click()
        await approve(page,'核验符合条件的文件')
        await expect(queue.get_by_role('button',name='旧图库.JPG',exact=True)).to_be_visible()

        cleanup=page.locator('.cw-fold').filter(has=page.get_by_role('button',name=re.compile('^清理与恢复')))
        await cleanup.get_by_role('button',name=re.compile('^清理与恢复')).click()
        await cleanup.get_by_role('checkbox',name='全选本页').check()
        await cleanup.get_by_role('button',name='复核所选清理').click()
        await expect(cleanup.get_by_role('status')).to_contain_text('已复核 3 项。未排队，也未删除文件。')
        for label in ('1 项需逐文件放行删除','1 项可逐项安排清理','1 项任务设置已变化'):
            await expect(cleanup.get_by_role('status')).to_contain_text(label)
        assert not any(choice in ('review','retry','allow-delete') for choice,_ in calls)
        await cleanup.get_by_role('button',name='清除选择').click()
        await cleanup.get_by_role('button',name=filename,exact=True).click()
        await expect(drawer.get_by_text('旧排队的本地清理已撤销，需按文件重新确认。')).to_be_visible()
        await expect(drawer.get_by_role('button',name='重新复核清理')).to_have_count(0)
        await drawer.get_by_role('button',name='放行删除',exact=True).click()
        await expect(page.locator('.app-confirm')).to_contain_text(f'{folder}/{filename}')
        await approve(page,'取消')
        await expect(drawer.get_by_role('button',name='放行删除',exact=True)).to_be_visible()
        await drawer.get_by_role('button',name='放行删除',exact=True).click()
        await approve(page,'放行删除')
        await expect(cleanup.get_by_text('待执行删除',exact=True)).to_be_visible()
        await cleanup.get_by_role('button',name=filename,exact=True).click()
        await drawer.get_by_role('button',name='撤回放行').click()
        await approve(page,'撤回选择')
        await expect(cleanup.get_by_text('待执行删除',exact=True)).to_have_count(0)
        await cleanup.get_by_role('button',name='旧设置.JPG',exact=True).click()
        await expect(drawer.get_by_text('旧任务设置的记录不能批准。',exact=False)).to_be_visible()
        await expect(drawer.get_by_role('button',name='重新复核清理')).to_have_count(0)
        await drawer.get_by_role('button',name='关闭文件详情').click()
        await cleanup.get_by_role('button',name='清单照片.JPG',exact=True).click()
        await drawer.get_by_role('button',name='重新复核清理').click()
        await expect(page.locator('.app-confirm')).to_contain_text('删除符合条件的 iCloud 原件')
        await expect(page.locator('.app-confirm')).to_contain_text(f'{folder}/清单照片.JPG')
        await approve(page,'重新复核清理')
        await expect(cleanup.get_by_text('待复核',exact=True)).to_be_visible()

        await page.get_by_role('button',name=re.compile('^已结束记录')).click()
        await expect(page.get_by_role('button',name='海边日落.JPG.xmp',exact=True)).to_be_visible()
        await page.get_by_role('button',name='清空已结束记录',exact=True).click()
        await approve(page,'清空已结束记录')
        await expect(page.get_by_role('button',name='海边日落.JPG.xmp',exact=True)).to_have_count(0)
        assert cleared==[primary]

        await manual.get_by_role('button',name='选择当前筛选全部').click()
        await expect(manual.get_by_text('已选 115 项')).to_be_visible()
        await manual.get_by_label('选择 IMG_0229.JPG').uncheck()
        await expect(manual.get_by_text('已选 114 项')).to_be_visible()
        await manual.get_by_role('button',name='保留本地').click()
        await approve(page,'保留本地')
        await expect(manual.get_by_role('status')).to_contain_text('批量提交中断，已确认更新 80 项')
        assert failed_keep_chunk
        await expect(manual.get_by_text('第 1–10 项 / 共 35 项')).to_be_visible()
        await page.get_by_role('button',name=re.compile('^下载未完成')).click()
        await page.get_by_role('button',name='下载未完成.JPG',exact=True).click()
        await drawer.get_by_role('button',name='查看关联运行').click()
        await expect(page.locator('.rl-status-note')).to_have_text(f'清理未完成：{notice}')
        await page.locator('.logs-rail-item').filter(has_text='手动备份').click()
        await expect(page.get_by_text(file_log,exact=True)).to_be_visible()
        await expect(page.get_by_text('备份完成 · 清理待核对',exact=True).first).to_be_visible()
        await page.get_by_role('button',name=re.compile(r'^清理\s*1$')).click()
        await expect(page.get_by_text(cleanup_log,exact=True)).to_be_visible()
        await expect(page.get_by_text(file_log,exact=True)).to_have_count(0)
        await goto(page,'系统设置')
        await page.get_by_role('tab',name='通知记录').click()
        await page.locator('.notice-line').filter(has_text='备份未完整完成').click()
        await expect(page.get_by_text('云端清单不完整',exact=False).first).to_be_visible()

        recoveries.extend([
            dict(id=401,decision='interrupted',folder='Photos',archive_root='default',recovery_paths=recovery_paths,
                 run='crashed',task_alias='主任务',reason='cleanup_recovery',path=f'{folder}/live.JPG'),
            dict(id=402,decision='interrupted',folder='Photos',archive_root='other',reason='cleanup',
                 rule='同步删除本地文件',interrupted_state='partial',run='interrupted-run',
                 task_alias='任务 aaaaaaaa',path=f'{folder}/partial.JPG'),
        ])
        state['task']['folder']='NewPhotos'
        await page.reload()
        await goto(page,'冲突处理')
        await cleanup.get_by_role('button',name=re.compile('^清理与恢复')).click()
        await cleanup.get_by_role('button',name='清理批次恢复',exact=True).click()
        await expect(drawer.get_by_text('原备份目录')).to_be_visible()
        await expect(drawer.get_by_text('Photos',exact=True)).to_be_visible()
        for path in recovery_paths:
            await expect(drawer.get_by_text(path,exact=True)).to_be_visible()
        await drawer.get_by_role('button',name='确认已处理').click()
        await approve(page,'取消')
        assert len(recoveries)==2
        await drawer.get_by_role('button',name='确认已处理').click()
        await approve(page,'确认已处理')
        await expect(cleanup.get_by_role('button',name='清理批次恢复',exact=True)).to_have_count(0)
        await cleanup.get_by_role('button',name='partial.JPG',exact=True).click()
        await expect(drawer.get_by_text('部分文件可能已隔离',exact=False)).to_be_visible()
        await drawer.get_by_role('button',name='确认已处理').click()
        await approve(page,'确认已处理')
        await expect(cleanup.get_by_role('button',name='partial.JPG',exact=True)).to_have_count(0)
        assert not recoveries

        # Recovery evidence may change in a different run without changing the count.
        recoveries.append(dict(id=403,decision='interrupted',folder='Photos',reason='cleanup',
            rule='下载后删除云端原件',asset='asset-cloud',version='r7',run='cloud-r3',
            revision=1,path=f'{folder}/cloud.JPG'))
        state['cleanupRecoveryRevision']=1
        await cleanup.get_by_role('button',name='cloud.JPG',exact=True).click(timeout=8000)
        await expect(drawer.get_by_text('云端删除结果未知',exact=False)).to_be_visible()
        await expect(drawer.get_by_text('r7',exact=True)).to_be_visible()
        recoveries[0]=dict(recoveries[0],run='cloud-r4',version='r8',revision=2)
        state['cleanupRecoveryRevision']=2
        await expect(drawer.get_by_role('button',name='重新读取')).to_be_visible(timeout=8000)
        await expect(drawer.get_by_role('button',name='确认已处理')).to_be_disabled()
        await drawer.get_by_role('button',name='重新读取').click()
        await expect(drawer.get_by_text('r8',exact=True)).to_be_visible()
        await drawer.get_by_role('button',name='确认已处理').click()
        await expect(page.get_by_role('dialog',name='关闭恢复提示？')).to_contain_text('最近删除')
        if output := os.environ.get('PHOTOJETTY_CAPTURE_DIR'):
            await page.screenshot(path=Path(output)/'cloud-recovery-confirm.png')
        await approve(page,'确认已处理')
        await expect(cleanup.get_by_role('button',name='cloud.JPG',exact=True)).to_have_count(0)

        # A recovery reminder survives successful later runs and takes the user to the list.
        recoveries.extend(dict(id=i,decision='interrupted',folder='Photos',reason='cleanup',
            rule='下载后删除云端原件',version='r8',run='cloud-r4',revision=1,path=f'{folder}/pending-{i}.JPG')
            for i in range(1001,1022))
        state['cleanupRecoveryRevision']=3
        await goto(page,'概览')
        await page.get_by_role('button',name=re.compile('^21 项清理中断待核查')).click(timeout=8000)
        records=page.locator('.cw-inline-section').filter(has=page.get_by_role('heading',name='清理恢复'))
        await records.get_by_role('button',name='下一页').click()
        await expect(records.get_by_text('pending-1001.JPG',exact=True)).to_be_visible()
        recoveries.pop(0)
        state['cleanupRecoveryRevision']=4
        await expect(records.get_by_text('20 项待核查')).to_be_visible(timeout=8000)
        await expect(records.get_by_role('button',name='pending-1002.JPG',exact=True)).to_be_visible()
        await expect(records.get_by_text('当前没有清理恢复记录')).to_have_count(0)
        recoveries.clear()
        state['cleanupRecoveryRevision']=5

        mobile=await browser.new_page(viewport={'width':390,'height':844})
        await mobile.route('**/api/**',api)
        await mobile.goto(url)
        await goto(mobile,'冲突处理')
        await expect(mobile.get_by_role('region',name='人工待办').locator('.cw-row')).to_have_count(10)
        assert await mobile.locator('.cw-page-size, .cw-selection label').evaluate_all(
            "(labels)=>labels.every(label=>getComputedStyle(label).flexDirection==='row')")
        assert await mobile.locator('.cw-card, .cw-task-band').evaluate_all(
            '(boxes)=>boxes.every(b=>b.getBoundingClientRect().right<=innerWidth && b.scrollWidth<=b.clientWidth)')
        await mobile.get_by_role('button',name=re.compile('^清理与恢复')).click()
        await mobile.get_by_role('button',name=filename,exact=True).click()
        await verify_drawer(mobile,'mobile')
        await mobile.locator('.cw-sheet').get_by_role('button',name='放行删除').click()
        assert await mobile.locator('.app-confirm').evaluate(
            '(d)=>d.scrollWidth<=d.clientWidth && d.getBoundingClientRect().right<=innerWidth')
        await approve(mobile,'取消')
        secondary_hidden.append(dict(id=900,run='r',decision='open',archived=True,reason='unverified',
                                     path=f'{folder}/仅隐藏.JPG',revision=0))
        state['others'][secondary]['hiddenImports'] = 1
        rows[:] = [r for r in rows if r['reason'] != 'unverified']
        await page.reload()
        await page.locator('.overview-shortcuts button').filter(has_text='查看已有文件与隐藏提示').click()
        await expect(page.get_by_label('按任务筛选')).to_have_value(secondary)
        await expect(page.get_by_label('按任务筛选')).to_contain_text('待核验 0 项 · 已隐藏 1 项')
        await expect(page.locator('.cw-inline-section')).to_contain_text('仅隐藏.JPG')
        await browser.close()


if __name__=='__main__':
    public=Path(__file__).resolve().parents[2]/'web/dist'
    with ThreadingHTTPServer(('127.0.0.1',0),partial(SimpleHTTPRequestHandler,directory=public)) as server:
        Thread(target=server.serve_forever,daemon=True).start()
        try:
            asyncio.run(run(f'http://127.0.0.1:{server.server_port}'))
        finally:
            server.shutdown()
