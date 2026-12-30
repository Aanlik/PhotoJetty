"""Build web/dist, then run this loopback-only test with Python Playwright and Chrome."""
import asyncio
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

from playwright.async_api import async_playwright, expect


async def verify(url):
    old, recent, live = ('a' * 24, 'b' * 24, 'c' * 24)
    second = 'd' * 32
    evidence = '2026-12-30 01:00:00 WARNING Media download response: HTTP 410; component=asset-original; file=IMG_410.HEIC'
    timeout = 'WARNING Timeout while downloading /photos/FILE_HTTP 410.JPG'
    gone = 'ERROR Gone (410)'
    service_error = 'ERROR Service error (410)'
    exit_ok = '引擎步骤完成（action=backup, exit=0）'
    now = 1798596000

    def item(seq, rid, message, category='system', level='info', **fields):
        return dict(seq=seq, run_id=rid, at=now+seq, level=level, category=category, message=message, **fields)

    summary = dict(scope='full', scope_label='全量遍历', scope_reasons=[], cloud_total=2036, downloaded=0,
                   files_downloaded=0, skipped=64, failed_assets=1, pending_import=1971, conflict_count=3,
                   deleted=0, errors=1, duration_sec=31, completed_traversal=True)
    runs = [
        dict(id=recent, action='backup', stage='incomplete', task_id='primary', started=now, summary=summary),
        dict(id=old, action='auth', stage='completed', task_id=second, started=now-600, summary=None),
    ]
    primary = dict(email='fixture@example.invalid', region='com', folder='Photos', videos=True)
    state = dict(login=True, initialized=True, storage=True, manual=True, linked=True, version='one', taskName='家庭图库',
                 task=primary, archiveLabel='/test-fixture', history=runs, active=None, recent=runs[:1],
                 others={second: dict(taskName='备用任务', task={**primary, 'folder':'Other'}, linked=True, version='two')})
    logs = {
        recent: [item(1, recent, evidence, 'error', 'warn',
                      media_http=dict(status=410, kind='asset', version='original', file='IMG_410.HEIC'))]
                + [item(seq, recent, f'INFO skipping existing_{seq}.jpg', 'skip') for seq in range(2, 241)]
                + [item(241, recent, exit_ok)],
        old: [item(400, old, '认证校验结束'), item(401, old, timeout, 'error', 'warn'),
              item(402, old, gone, 'error', 'error'), item(403, old, service_error, 'error', 'error')],
        live: [item(600, live, '新一轮备份正在进行')],
    }
    state_unavailable = False
    reads, clears, formats, browser_errors = [], [], [], []

    async def api(route):
        op = urlsplit(route.request.url).path.rsplit('/', 1)[1]
        data = route.request.post_data_json or {}
        if op == 'state':
            if clears and state_unavailable:
                return await route.fulfill(status=503,json={})
            result = state
        elif op == 'run-history':
            assert data in [dict(task_id=second, offset=0), dict(task_id=None, offset=50)]
            result = dict(rows=[runs[1]], more=False)
        elif op == 'run-logs':
            reads.append(data)
            retained = logs[data['run_id']]
            selected = [row for row in retained if row['seq'] > data.get('after', 0)
                        and row['seq'] < data.get('before', float('inf'))]
            result = dict(rows=selected[:data['limit']] if data.get('after') else selected[-data['limit']:],
                          counts={cat:sum(r['category'] == cat for r in retained)
                                  for cat in ('system','skip','auth','download','delete','error')},
                          truncated=data['run_id'] == recent, history_pruned=data['run_id'] == recent)
        elif op == 'run-logs-clear':
            clears.append(data)
            rid = data.get('run_id')
            runs[:] = [run for run in runs if rid and run['id'] != rid]
            result = {}
        elif op == 'run-logs-export':
            formats.append((data['run_id'], data['format']))
            return await route.fulfill(body='Fixture only\n', content_type=(
                'text/plain' if data['format'] == 'text' else 'application/x-ndjson'))
        elif op == 'notice-list':
            result = []
        else:
            result = {}
        await route.fulfill(json=result)

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel='chrome')
        page = await browser.new_page(viewport={'width':1280,'height':900})
        page.set_default_timeout(5000)
        page.on('pageerror', lambda error: browser_errors.append(str(error)))
        await page.route('**/api/**', api)
        await page.goto(url)
        await page.get_by_role('button', name='运行日志', exact=True).click()
        detail = page.get_by_role('region', name='运行详情', exact=True)
        view = detail.locator('.rl-view')
        filters = page.get_by_role('group', name='日志分类')
        search = page.get_by_role('searchbox', name='搜索日志')
        await expect(detail.get_by_text('备份有未完成项', exact=True)).to_be_visible()
        await expect(detail.get_by_text('全量遍历', exact=True)).to_be_visible()
        await expect(detail.get_by_text('引擎正常退出，但任务仍有资产或范围未备份完整。')).to_be_visible()
        await expect(detail.locator('.rl-metric').filter(has_text='已有资产待核验')).to_have_text('已有资产待核验1,971')
        await expect(detail.locator('.rl-metric').filter(has_text='未备份完整')).to_have_text('未备份完整1')
        assert any(request.get('before') == 42 for request in reads), reads
        await expect(detail.get_by_text('241 条留存')).to_be_visible()
        await expect(detail.get_by_text('部分历史明细已按留存策略清理',exact=False)).to_be_visible()

        await detail.locator('.rl-diagnostics summary').click()
        await expect(detail.get_by_text('媒体 · 原始版本 · 请求下载内容', exact=True)).to_be_visible()
        await detail.get_by_role('button', name='定位', exact=True).click()
        await expect(view.locator('[data-seq="1"]')).to_be_focused()
        await expect(filters.get_by_role('button',name='错误 1')).to_have_attribute('aria-pressed', 'true')
        await search.fill('missing')
        await expect(view.get_by_text('没有匹配的日志。')).to_be_visible()
        await search.fill('410')
        await expect(view.get_by_text(evidence, exact=True)).to_be_visible()
        await detail.get_by_role('button', name='原文视图').click()
        await expect(view.locator('pre')).to_have_text(evidence)
        await detail.get_by_role('button', name='分类视图').click()

        for label, fmt, extension in [('导出文本','text','txt'), ('导出 JSONL','jsonl','jsonl')]:
            async with page.expect_download() as download:
                await detail.get_by_role('button', name=label).click()
            assert (await download.value).suggested_filename == f'photojetty-{recent}.{extension}'
            assert formats[-1] == (recent, fmt)

        if output := os.environ.get('PJ_LOG_SCREENSHOTS'):
            folder = Path(output)
            folder.mkdir(parents=True, exist_ok=True)
            await page.screenshot(path=folder/'logs-desktop.png', full_page=True)
            await page.set_viewport_size({'width':390,'height':844})
            await page.screenshot(path=folder/'logs-mobile.png', full_page=True)
        await page.set_viewport_size({'width':390,'height':844})
        bounds = await detail.bounding_box()
        assert bounds and bounds['x'] >= 0 and bounds['x'] + bounds['width'] <= 391, bounds
        assert await view.evaluate('(el) => el.scrollWidth <= el.clientWidth + 1')

        await page.get_by_label('按账号筛选运行记录').select_option(second)
        await expect(detail.get_by_role('heading', name='账号验证')).to_be_visible()
        await expect(view.get_by_text('认证校验结束')).to_be_visible()
        await expect(search).to_have_value('')
        await expect(detail.locator('.rl-diagnostics')).to_have_count(0)
        await expect(detail.get_by_text(evidence, exact=True)).to_have_count(0)
        await search.fill('410')
        for line in (timeout, gone, service_error):
            await expect(view.get_by_text(line, exact=True)).to_be_visible()
        await expect(detail.locator('.rl-diagnostics')).to_have_count(0)
        await detail.get_by_role('button', name='原文视图').click()
        await expect(view.locator('pre')).to_have_text('\n'.join((timeout, gone, service_error)))

        await page.get_by_role('button', name='删除 账号验证').click()
        confirm = page.get_by_role('dialog')
        await expect(confirm.get_by_text('待处理决定和照片会保留', exact=False)).to_be_visible()
        await confirm.get_by_role('button', name='取消').click()
        assert clears == []
        await page.get_by_role('button', name='删除 账号验证').click()
        state_unavailable = True
        await confirm.get_by_role('button', name='删除运行记录').click()
        await expect(page.get_by_text('清理已完成，但运行列表未能立即刷新。',exact=False)).to_be_visible()
        state_unavailable = False
        await expect(detail.get_by_role('heading', name='没有符合条件的运行')).to_be_visible(timeout=9000)
        assert clears == [{'run_id':old}]

        state['active'] = dict(id=live, action='backup', stage='running', task_id='primary', started=now+1)
        await page.goto(url)
        await page.get_by_role('button', name='运行日志', exact=True).click()
        await expect(view.get_by_text('新一轮备份正在进行')).to_be_visible()
        await expect(detail.get_by_role('button', name='清空所有运行记录')).to_be_disabled()
        logs[live].append(item(601, live, '实时追加日志'))
        await expect(view.get_by_text('实时追加日志')).to_be_visible(timeout=7000)
        assert any(request.get('after') == 600 for request in reads), reads
        await page.get_by_role('button', name='备份有未完成项', exact=False).filter(has_text='手动备份').click()
        await expect(detail.get_by_role('button', name='清空所有运行记录')).to_be_disabled()
        state['active'] = None
        runs.append(dict(id=old, action='auth', stage='completed', task_id=second, started=now-600))
        await page.set_viewport_size({'width':1280,'height':900})
        await page.reload()
        await page.get_by_role('button',name='运行日志',exact=True).click()
        picker = page.get_by_label('按账号筛选运行记录')
        for shortcut, value, count in [('查看全部','all',2), ('异常','failed',1)]:
            await picker.select_option(second)
            await page.get_by_role('button',name='概览',exact=True).click()
            await page.locator('.overview-split .link-btn, .stat-tile').filter(has_text=shortcut).click()
            await expect(picker).to_have_value(value)
            await expect(page.locator('.logs-rail-item')).to_have_count(count)
            await expect(detail.get_by_text('241 条留存')).to_be_visible()

        for action in ('list_names','sample','auth'):
            other = dict(id=live,action=action,stage='completed',started=now+60,task_id='primary')
            state['history'] = [other, *runs]
            await page.reload()
            hero = page.locator('.overview-hero')
            await expect(hero).to_contain_text('备份有未完成项')
            await hero.get_by_role('button',name='查看备份日志').click()
            await expect(detail.get_by_text('241 条留存')).to_be_visible()
            state['active'] = dict(other,stage='running')
            await page.reload()
            card = page.locator('.task-hero-row').first
            await expect(card).to_contain_text(dict(auth='账号验证',list_names='列出文件名',sample='试备份')[action])
            await expect(card).not_to_contain_text('正在同步')
            state['active'] = None

        state['historyMore'] = True
        state['history'] = [runs[0]] + [dict(runs[0],id=f'{i:024x}') for i in range(49)]
        await page.reload()
        await page.get_by_role('button',name='运行日志',exact=True).click()
        await page.get_by_role('button',name='下一页',exact=True).click()
        await expect(view.get_by_text('认证校验结束')).to_be_visible()
        await picker.select_option(second)
        await expect(view.get_by_text('认证校验结束')).to_be_visible()
        async with page.expect_download():
            await detail.get_by_role('button',name='导出文本').click()
        assert formats[-1] == (old,'text')
        await picker.select_option('all')
        await page.locator('.logs-rail-open').first.click()
        await expect(detail.get_by_text('241 条留存')).to_be_visible()
        state.update(history=[],historyMore=False)
        logs[recent] = []
        await expect(page.locator('.logs-rail-item')).to_have_count(0,timeout=9000)
        await expect(detail.get_by_text('241 条留存')).to_have_count(0)
        await expect(detail.get_by_role('button',name='导出文本')).to_be_disabled()
        assert not browser_errors, browser_errors
        await browser.close()


if __name__ == '__main__':
    public = Path(os.environ.get('PJ_WEB_DIST') or Path(__file__).resolve().parents[2]/'web/dist')
    with ThreadingHTTPServer(('127.0.0.1', 0), partial(SimpleHTTPRequestHandler, directory=public)) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            asyncio.run(verify(f'http://127.0.0.1:{server.server_port}'))
        finally:
            server.shutdown()
    print('PASS: run outcome vs. process exit, retained-history search, HTTP evidence, filters and exports, safe deletion, live log updates')
