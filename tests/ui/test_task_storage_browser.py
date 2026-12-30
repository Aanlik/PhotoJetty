"""Run after npm run build in web/: python tests/ui/test_task_storage_browser.py."""
import asyncio
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

from playwright.async_api import async_playwright, expect


async def verify(url):
    permission = dict(ok=True, writable=True, free_bytes=10**10, total_bytes=10**11)
    extra = 'ext-aaaaaaaaaaaa'
    roots = [dict(id=key, label=key, host_path='/'+key, permission=permission) for key in ['default',extra]]
    plan = dict(rule=dict(mode='interval',hours='6'), manual_paused=False,auth='verified', timezone='UTC',pending=False,next=None)
    state = dict(login=True, initialized=True,storage=True, manual=True,linked=True,version='one', taskName='Album',
                 task=dict(email='test@example.com',region='com',folder='Photos',videos=True),
                 archiveLabel='/default',archiveRoots={r['id']:dict(label=r['label'],host_path=r['host_path'],**permission) for r in roots},
                 schedulerEnabled=True,schedule=plan,others={},recent=[dict(id='1'*24,action='sample',stage='cancelled',started=1)],history=[],active=None)
    writes=[]
    update_requests=[]
    release={}
    pending=None
    async def api(route):
        nonlocal pending
        op=urlsplit(route.request.url).path.rsplit('/',1)[1]
        data=route.request.post_data_json or {}
        if op=='archive-dirs':
            if data['root']==extra and pending:
                gate=pending
                await gate.wait()
                return await route.fulfill(status=503,json={})
            root=data['root']
            result=dict(currentRoot=root,roots=roots,rootLabel=root,permission=permission,
                        dirs=[dict(name='Directory-'+root,file_count=2,occupied=False)])
        elif op=='state': result=state
        elif op=='update-check':
            update_requests.append(data)
            result=release
        elif op=='preview': result=dict(path='/photos/a.jpg', occupied=False, schedule=plan)
        elif op in ('manual','start','task-add','save'):
            writes.append((op,data))
            result={'id':'1'*24}
        elif op=='task-delete':
            writes.append((op,data))
            if data['scope']=='task':
                del state['others'][data['task_id']]
            else:
                state.update(task=None, schedule=None, linked=False, version='new', recent=[])
            result={}
        elif op=='notice-list': result=[]
        else: result={}
        await route.fulfill(json=result)
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(channel='chrome')
        page=await browser.new_page(viewport={'width':1250,'height':900})
        page.set_default_timeout(4000)
        page.on('pageerror',lambda e: print('page error:',e))
        await page.route('**/api/**',api)
        native_dialogs=[]
        async def unexpected_dialog(dialog):
            native_dialogs.append(dialog.type)
            await dialog.dismiss()
        page.on('dialog',unexpected_dialog)
        await page.goto(url)
        button=lambda name: page.get_by_role('button',name=name,exact=True)
        async def accounts(): await button('Apple 账号').click()
        async def settings():
            await accounts()
            await button('设置 Album').click()
        async def retry():
            async with page.expect_request(lambda r:'/api/start' in r.url):
                await button('重新试备份').click()
                await page.get_by_role('dialog').get_by_role('button',name='重新试备份',exact=True).click()
        await retry()
        await page.goto(url)
        await accounts()
        await retry()
        assert [(op,d['action']) for op,d in writes]==[('start','sample')]*2, writes
        await page.goto(url)
        await settings()
        await expect(page.get_by_text('全局自动派发已启用。')).to_be_visible()
        for name,enter in [('Mouse',False),('Keyboard',True)]:
            await button('选择 / 新建目录').click()
            input_=page.get_by_placeholder('输入新子目录名，例如 家庭相册')
            await input_.fill(name)
            if enter: await input_.press('Enter')
            else: await button('新建并选中').click()
            await expect(page.get_by_placeholder('填 . 表示根目录，或选/建子目录')).to_have_value(name)
            assert not any(op in ('save','task-add') for op,_ in writes)
        await button('选择 / 新建目录').click()
        await expect(page.get_by_text('Directory-default',exact=True)).to_be_visible()
        pending=asyncio.Event()
        await page.get_by_role('tab',name=extra,exact=False).click()
        await expect(page.get_by_text('正在读取目录…')).to_be_visible()
        assert not await page.locator('.dir-row').count()
        pending.set()
        await expect(page.get_by_text('目录不可选，请重试。')).to_be_visible()
        assert not await page.locator('.dir-row').count()
        await page.get_by_role('tab',name='default',exact=False).click()
        await expect(page.get_by_text('Directory-default',exact=True)).to_be_visible()
        pending=asyncio.Event()
        await page.get_by_role('tab',name=extra,exact=False).click()
        await expect(page.get_by_text('正在读取目录…')).to_be_visible()
        await page.get_by_role('tab',name='default',exact=False).click()
        await expect(page.get_by_text('Directory-default',exact=True)).to_be_visible()
        pending.set()
        await page.get_by_text('Directory-default',exact=True).click()
        await expect(page.get_by_placeholder('填 . 表示根目录，或选/建子目录')).to_have_value('Directory-default')
        for enabled, paused, text in [(False,False,'全局自动派发已关闭'),(True,True,'运行计划已手动暂停')]:
            state['schedulerEnabled']=enabled
            plan['manual_paused']=paused
            await page.goto(url)
            await settings()
            await expect(page.get_by_text(text,exact=False)).to_be_visible()
        assert not any(op in ('save','task-add','manual') for op,_ in writes)
        key = 'b'*32
        state['others'][key] = dict(task={**state['task'], 'folder':'Other'}, version='two',
                                    taskName='Other', linked=True, recent=[], schedule=None)
        await page.goto(url)
        await accounts()
        remove = page.locator('.account-card').filter(has_text='Other').get_by_role('button',name='删除任务',exact=True)
        await remove.click()
        dialog = page.get_by_role('dialog')
        await expect(dialog.get_by_role('button',name='取消',exact=True)).to_be_focused()
        await expect(dialog.get_by_text('不会删除 NAS',exact=False)).to_be_visible()
        await page.screenshot(path='/tmp/photojetty-account-confirm.png')
        await page.keyboard.press('Escape')
        await expect(dialog).not_to_be_visible()
        await expect(remove).to_be_focused()
        assert not any(op == 'task-delete' for op,_ in writes)
        await remove.click()
        await dialog.get_by_role('button',name='删除任务',exact=True).click()
        await expect(page.get_by_text('Other',exact=True)).to_have_count(0)
        assert writes[-1] == ('task-delete',dict(task_id=key,version='two',scope='task'))
        await button('删除账号与任务').click()
        await dialog.get_by_role('button',name='删除账号与任务',exact=True).click()
        await expect(page.locator('.account-card')).to_have_count(0)
        assert writes[-1] == ('task-delete',dict(task_id='primary',version='one',scope='account'))
        await expect(button('新增任务')).to_be_visible()
        assert not native_dialogs

        release_url='https://github.com/Aanlik/PhotoJetty/releases/tag/v9.0.0'
        download_url='https://github.com/Aanlik/PhotoJetty/releases/download/v9.0.0/photojetty-native-9.0.0.fpk'
        release.update(current_version='1.5.26', latest_version='9.0.0', has_update=True, release_url=release_url,
                       download_url=download_url, asset_name='photojetty-native-9.0.0.fpk')
        state.update(nativeHost=True,fnosStore=True,appVersion='1.5.26')
        update_requests.clear()
        await page.goto(url)
        await button('系统设置').click()
        update_tab=page.get_by_role('tab',name='版本与更新',exact=True)
        await update_tab.click()
        await expect(page.get_by_text('请在飞牛「应用中心 → 已安装」中为 PhotoJetty 检查并安装更新。')).to_be_visible()
        await expect(page.get_by_role('dialog',name='发现新版本 v9.0.0')).to_have_count(0)
        await expect(page.get_by_role('link',name='查看 Release 页面')).to_have_count(0)
        assert not update_requests

        state['fnosStore']=False
        await page.goto(url)
        modal=page.get_by_role('dialog',name='发现新版本 v9.0.0')
        await expect(modal.get_by_role('link',name='下载更新包')).to_have_attribute('href',download_url)
        await modal.get_by_role('button',name='查看详情').click()
        download=page.get_by_role('link',name='直接下载安装包',exact=False)
        await expect(download).to_have_attribute('href',download_url)
        release.update(download_url=None,asset_name=None)
        await button('重新检查更新').click()
        await expect(download).to_have_count(0)
        await expect(page.get_by_role('link',name='查看 Release 页面')).to_have_attribute('href',release_url)
        assert update_requests[-1] == {'force':True}
        await browser.close()


if __name__=='__main__':
    public=Path(__file__).resolve().parents[2]/'web/dist'
    with ThreadingHTTPServer(('127.0.0.1',0),partial(SimpleHTTPRequestHandler,directory=public)) as srv:
        Thread(target=srv.serve_forever,daemon=True).start()
        try: asyncio.run(verify(f'http://127.0.0.1:{srv.server_port}'))
        finally: srv.shutdown()
    print('PASS: sample retries, draft-only directory creation, stale root rejection, scheduler status, task/account deletion, and update channels')
