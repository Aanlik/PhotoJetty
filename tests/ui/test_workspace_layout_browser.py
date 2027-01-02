"""Check the built app without an iCloud or NAS connection. Set PJ_LAYOUT_SCREENSHOTS to save evidence."""
import asyncio
import os
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

from playwright.async_api import async_playwright, expect

TASK = 'a' * 32
RUN = 'b' * 24
PREVIOUS = 'c' * 24
AT = 1798603200
ROOT = '/vol1/家庭照片/PhotoJetty'
PERMISSION = dict(ok=True, writable=True, free_bytes=81 * 2**30, total_bytes=256 * 2**30)
SUMMARY = dict(scope='incomplete', scope_label='未完成', scope_reasons=['有资产未完成'],
               cloud_total=2036, downloaded=0, skipped=64, failed_assets=1,
               pending_import=1971, conflict_count=13, deleted=0, errors=1, duration_sec=17,
               completed_traversal=True)
RUNS = [
    dict(id=RUN, task_id='primary', action='backup', stage='incomplete', started=AT,
         summary=SUMMARY),
    dict(id=PREVIOUS, task_id=TASK, action='backup', stage='completed', started=AT-3600,
         files=47, scheduled=True, summary=dict(
             SUMMARY, scope='full', scope_label='全量遍历', scope_reasons=[], downloaded=47,
             pending_import=0, failed_assets=0, errors=0)),
]


def file_rows(start, count, reason, **extra):
    return [dict(id=i, run=RUN, reason=reason, decision='open', asset=f'asset-{i}',
                 version='revision-3', component='AssetVersionSize:original',
                 path=f'{ROOT}/2026/12/IMG_{i:04d}_暑假相册的原始照片.HEIC',
                 expected=6398241, actual=6398241 if reason == 'unverified' else 4892) | extra
            for i in range(start, start+count)]


def task(title, email, folder, **extra):
    return dict(taskName=title, version='task-v1', linked=True,
                task=dict(email=email, region='com', folder=folder, videos=True),
                schedule=dict(rule=dict(mode='interval', hours=12), manual_paused=False,
                              auth='verified', pending=False, next='2026-12-31 08:30')) | extra


STATE = dict(login=True, initialized=True, manual=True, storage=True, schedulerEnabled=True,
             archiveLabel=ROOT, archiveRoots={'default': dict(label='家庭照片', host_path=ROOT, **PERMISSION)},
             appVersion='1.7.1', active=None, smtpTransportEnabled=False,
             history=RUNS, others={TASK: task('旅行照片', 'travel@example.invalid', 'Travel', recent=RUNS[1:])})
STATE.update(task('家庭相册', 'family@example.invalid', 'Family', recent=RUNS[:1],
                  manualConflictCount=13, pendingImports=1971, fileQueueCount=12,
                  hiddenImports=2, cleanupRecoveryCount=1))
FILES = dict(manual=file_rows(1, 13, 'size', can_save=True),
             imports=file_rows(100, 1971, 'unverified', can_verify=True),
             queue=file_rows(3000, 12, 'unverified', decision='verify'),
             hidden=file_rows(4000, 2, 'unverified'),
             cleanup=file_rows(5000, 1, 'cleanup', can_allow_delete=True,
                               rule='同步删除本地文件', detail='已登记的前一次副本信息发生变化'),
             history=[], transfers=file_rows(6000, 1, 'transfer'))
LOGS = [
    dict(seq=1, at=AT, level='info', category='system', message='Started photo backup'),
    dict(seq=2, at=AT+12, level='error', category='error',
         media_http=dict(status=410, kind='asset', version='original', file='IMG_4501.HEIC'),
         message='Media download response: HTTP 410; component=asset-original; file=IMG_4501.HEIC'),
    dict(seq=3, at=AT+17, level='info', category='system', message='引擎步骤完成（action=backup, exit=0）'),
]


class LocalFiles(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


async def exercise(url):
    snapshots = os.environ.get('PJ_LAYOUT_SCREENSHOTS')
    if snapshots:
        Path(snapshots).mkdir(parents=True, exist_ok=True)
    unsupported = []
    trial_count = 1
    other_cleanup = file_rows(7000,1,'cleanup',decision='allow_delete',rule='同步删除本地文件')
    pending = dict(local=1,cloud=0,isolation=0)

    async def api(route):
        full = route.request.url
        if not full.startswith(url):
            return await route.abort()
        if '/api/' not in full:
            return await route.continue_()
        op = urlsplit(full).path.rsplit('/', 1)[-1]
        data = route.request.post_data_json or {}
        if op == 'state':
            result = STATE
        elif op == 'run-logs':
            rows = [] if data.get('before') is not None else [
                dict(log, run_id=data['run_id']) for log in LOGS
                if (not data.get('category') or data['category'] == log['category'])
                and (data['run_id'] == RUN or log['level'] != 'error')]
            result = dict(rows=rows, counts=dict(download=0, skip=0, delete=0, auth=0, error=1, system=2))
        elif op == 'conflict-workspace-counts':
            result = {key: len(value) if data['task_id'] == 'primary' else 0 for key, value in FILES.items()}
            if data['task_id'] == TASK:
                result.update(cleanup=1,cleanup_pending=pending)
        elif op == 'conflict-workspace-list':
            rows = FILES[data['view']] if data['task_id'] == 'primary' else []
            if data['task_id'] == TASK and data['view'] == 'cleanup':
                rows = other_cleanup
            offset, limit = data['offset'], data['limit']
            result = dict(rows=rows[offset:offset+limit], total=len(rows), offset=offset)
        elif op in ('conflict-workspace-preview','conflict-workspace-apply'):
            assert data['task_id'] == TASK and data['view'] == 'cleanup' and data['choice'] == 'open'
            assert data['items'] == [dict(id=7000,run=RUN,decision='allow_delete')]
            result = dict(changed=0,unavailable=0)
            if op.endswith('preview'):
                result['eligible'] = data['items']
            else:
                other_cleanup[0]['decision'] = 'open'
                pending['local'] = 0
                STATE['others'][TASK]['conflictRevision'] += 1
                result['updated'] = 1
        elif op == 'cleanup-recovery-list':
            result = dict(rows=[dict(id=6001, run=PREVIOUS, reason='cleanup_recovery',
                                     decision='interrupted', path=f'{ROOT}/IMG_6001.HEIC',
                                     recovery_paths=[f'{ROOT}/.icloudpd-pruned/recovery.json'])], more=False)
        elif op == 'archive-dirs':
            result = dict(currentRoot='default', rootLabel=ROOT, permission=PERMISSION,
                          roots=[dict(id='default', label='家庭照片', host_path=ROOT, permission=PERMISSION)],
                          dirs=[])
        elif op == 'preview':
            result = dict(path=f'{ROOT}/Family/2026/12', schedule=STATE['schedule'])
        elif op == 'smtp-read':
            result = dict(version='demo', revision='demo', status='empty',
                          settings=dict(host='smtp.example.invalid', port=587, username='',
                                        sender='', recipient='', tls=True, renew=True, expired=True, storage=True, enabled=False))
        elif op == 'notice-list':
            result = dict(rows=[], more=False)
        elif op == 'trial-cleanup-preview':
            result = dict(issues=['存储二：读取失败，请检查挂载和权限。'], items=[dict(root_id='ext-aaaaaaaaaaaa' if i == 1 else 'default',
                                      root_label='离线相册' if i == 1 else '主相册',
                                      name='trial-' + f'{i:024x}', file_count=12, total_bytes=34567890,
                                      revision=f'{i:048x}', modified_at=AT) for i in range(trial_count)])
        elif op == 'trial-cleanup':
            assert data['items'] == [dict(root='ext-aaaaaaaaaaaa' if i == 1 else 'default',name='trial-' + f'{i:024x}',revision=f'{i:048x}')
                                     for i in range(100)]
            result = dict(removed=[], skipped=['changed', 'offline'], partial=[dict(file_count=1)],
                          failed_roots=[dict(root_id='ext-aaaaaaaaaaaa', count=1)], freed_files=1, freed_bytes=5)
        elif op == 'update-check':
            result = {}
        else:
            unsupported.append(op)
            return await route.fulfill(status=400, json={})
        await route.fulfill(json=result)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel='chrome')
        for width, height in ((1440, 1000), (1024, 820), (820, 900), (390, 844), (360, 800)):
            page = await browser.new_page(viewport=dict(width=width, height=height))
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            await page.route('**/*', api)
            await page.goto(url)
            main = page.get_by_role('main')
            nav = page.get_by_role('navigation', name='主导航')

            async def visit(name):
                await nav.get_by_role('button', name=name, exact=True).click()
                await expect(main.get_by_role('heading', level=1, name=name, exact=True)).to_be_visible()
                await expect(nav.get_by_role('button', name=name, exact=True)).to_have_attribute('aria-current', 'page')
                await expect(nav.locator('[aria-current="page"]')).to_have_count(1)

            async def measure(label):
                await page.evaluate('document.fonts.ready')
                geometry = await main.evaluate('''main => {
                  const header = main.querySelector('h1').getBoundingClientRect();
                  const nav = document.querySelector('.workspace-sidebar nav').getBoundingClientRect();
                  const panel = main.querySelector(
                    '.overview-hero, .account-index, .task-editor-layout, .cw-task-band, .logs-master-detail, .configuration-tabs'
                  )?.getBoundingClientRect();
                  const bounds = main.getBoundingClientRect();
                  return {left: header.left, right: bounds.right,
                          panelLeft: panel?.left, panelRight: panel?.right, expectedRight: bounds.right - (header.left - bounds.left),
                          doc: document.documentElement.scrollWidth, width: window.innerWidth,
                          navLeft: nav.left, navRight: nav.right};
                }''')
                assert geometry['doc'] <= geometry['width']+1, (width, label, geometry)
                assert geometry['navLeft'] >= 0 and geometry['navRight'] <= width+1, (width, label, geometry)
                assert not errors, (width, label, errors)
                if geometry['panelLeft'] is not None:
                    assert abs(geometry['panelLeft']-geometry['left']) <= 1, (width, label, geometry)
                    assert abs(geometry['panelRight']-geometry['expectedRight']) <= 1, (width, label, geometry)
                if snapshots and width in (1440, 1024, 820, 390):
                    await page.mouse.move(0, height - 1)
                    await page.screenshot(path=Path(snapshots)/f'{width}-{label}.png', full_page=True,
                                          animations='disabled')
                return geometry['left'], geometry['right']

            await visit('概览')
            assert await page.locator('.workspace-sidebar').evaluate(
                "(el) => getComputedStyle(el).backgroundColor === getComputedStyle(document.body).backgroundColor"
            )
            assert await nav.locator('[aria-current="page"]').evaluate(
                "(el) => getComputedStyle(el).color !== getComputedStyle(el.closest('aside')).color"
            )
            await expect(main.get_by_text('家庭相册', exact=True)).to_be_visible()
            if width in (1440,390):
                pending['local'] = 1
                other_cleanup[0]['decision'] = 'allow_delete'
                STATE['others'][TASK].update(cleanupPending=pending,conflictRevision=1)
                await page.reload()
                shortcut = main.get_by_role('button',name='1 项清理待执行',exact=False)
                await expect(shortcut).to_be_visible()
                await measure('00-cleanup-shortcut')
                await shortcut.click()
                await expect(main.get_by_role('combobox',name='按任务筛选')).to_have_value(TASK)
                cleanup = main.get_by_role('button',name='清理与恢复',exact=False)
                await expect(cleanup).to_have_attribute('aria-expanded','true')
                await expect(cleanup).to_contain_text('本地删除 1 项')
                await expect(cleanup).to_be_in_viewport()
                await main.get_by_role('button',name='IMG_7000_暑假相册的原始照片.HEIC').click()
                await page.get_by_role('button',name='撤回放行').click()
                await page.locator('.app-confirm').get_by_role('button',name='撤回选择',exact=True).click()
                await expect(cleanup).not_to_contain_text('本地删除')
                await visit('概览')
                await expect(shortcut).to_have_count(0)
            edges = await measure('01-overview')
            overview_card = main.get_by_role('region', name='最近备份')
            overview_bounds = await overview_card.bounding_box()
            assert overview_bounds and overview_bounds['height'] <= (82 if width >= 820 else 128), overview_bounds
            await visit('Apple 账号')
            await expect(main.get_by_role('button', name='设置 家庭相册')).to_be_visible()
            assert await measure('02-accounts') == edges
            if width in (1440, 390):
                await main.get_by_role('button', name='设置 家庭相册').click()
                await expect(main.get_by_role('button', name='返回 Apple 账号列表')).to_be_visible()
                assert await measure('06-task-editor') == edges
                await main.get_by_role('button', name='返回 Apple 账号列表').click()
            await visit('冲突处理')
            await expect(main.get_by_text('IMG_0001_暑假相册的原始照片.HEIC', exact=False).first).to_be_visible(timeout=6000)
            assert await measure('03-conflicts') == edges
            if width == 1440:
                for locator, expected in (
                    (main.locator('.cw-file-name').first,'rgba(0, 0, 0, 0)'),
                    (main.locator('.cw-type-filter button').first,'--accent-soft'),
                    (main.locator('.cw-fold-toggle').first,'--surface-subtle'),
                ):
                    await locator.hover()
                    color = await locator.evaluate('''(node, expected) => {
                      const probe = document.createElement('span');
                      node.append(probe);
                      probe.style.backgroundColor = expected.startsWith('--') ? `var(${expected})` : expected;
                      const color = getComputedStyle(probe).backgroundColor;
                      probe.remove();
                      return color;
                    }''',expected)
                    await expect(locator).to_have_css('background-color',color)
                if snapshots:
                    await main.locator('.cw-file-name').first.hover()
                    await page.screenshot(path=Path(snapshots)/'1440-hover-file.png')
            pagination = main.get_by_role('combobox', name='人工待办每页显示条数')
            await expect(pagination).to_have_value('10')
            inline_label = await pagination.evaluate('''select => {
                const label = select.closest('label');
                return getComputedStyle(label).flexDirection === 'row';
            }''')
            assert inline_label, (width, 'page size label wraps out of its control')
            if width in (1440, 390):
                await main.get_by_role('button', name='IMG_0001_暑假相册的原始照片.HEIC').click()
                dialog = page.get_by_role('dialog')
                await expect(dialog).to_be_visible()
                bounds = await dialog.bounding_box()
                assert bounds and bounds['x'] >= 0 and bounds['x'] + bounds['width'] <= width+1
                if snapshots:
                    await page.screenshot(path=Path(snapshots)/f'{width}-08-file-details.png')
                await page.keyboard.press('Escape')
                await expect(dialog).not_to_be_visible()
                await main.get_by_role('button', name='已有文件待核验', exact=False).click()
                await expect(main.get_by_role('combobox', name='已有文件每页显示条数')).to_have_value('10')
                await main.get_by_role('button', name='清理与恢复', exact=False).click()
                await expect(main.get_by_text('清理批次恢复', exact=True)).to_be_visible()
                assert await measure('09-conflict-expanded') == edges
            if width in (1440, 390):
                await visit('概览')
                await main.get_by_role('button', name='12 项在队列中', exact=False).click()
                queue = main.get_by_role('button', name='处理队列', exact=False)
                await expect(queue).to_have_attribute('aria-expanded', 'true')
                await expect(queue).to_be_in_viewport()
            await visit('运行日志')
            await expect(main.locator('.logs-rail-item.active').get_by_text('备份有未完成项')).to_be_visible()
            await expect(main.get_by_text('HTTP 410', exact=False).first).to_be_visible()
            assert await measure('04-logs') == edges
            await visit('系统设置')
            await expect(main.get_by_role('heading', name='存储检查', exact=True)).to_be_visible()
            assert await measure('05-settings') == edges
            policy = await main.locator('.configuration-retention').bounding_box()
            trial = await main.locator('.configuration-trial').bounding_box()
            assert trial['y'] >= policy['y'] + policy['height']
            assert all(abs(trial[key] - policy[key]) <= 1 for key in ('x', 'width'))
            await main.get_by_role('button', name='扫描试备份目录').click()
            await expect(main.get_by_text('存储二：读取失败，请检查挂载和权限。')).to_be_visible()
            await main.get_by_label('全选试备份目录').check()
            await expect(main.get_by_role('button', name='清理所选（1）')).to_be_visible()
            assert await measure('05-trial') == edges
            if width == 1440:
                trial_count = 101
                await main.get_by_role('button', name='扫描试备份目录').click()
                await main.get_by_label('选择前 100 个目录').check()
                await expect(main.locator('.trial-directory input').last).to_be_disabled()
                await main.get_by_role('button', name='清理所选（100）').click()
                await page.get_by_role('button', name='删除试备份目录', exact=True).click()
                await expect(main.get_by_text('有 2 个目录未完成清理', exact=False)).to_be_visible()
                await expect(main.get_by_text('「离线相册」无法访问，跳过 1 个目录', exact=False)).to_be_visible()
                await expect(main.get_by_text('其中 1 个目录已删除文件', exact=False)).to_be_visible()
                await expect(main.get_by_text('删除 1 个文件', exact=False)).to_be_visible()
                trial_count = 1
            if width in (1440, 390):
                tabs = main.get_by_role('tablist', name='系统设置分类')
                for label in ('邮件通知', '通知记录', '版本与更新'):
                    await tabs.get_by_role('tab', name=label).click()
                    await expect(main.get_by_role('tabpanel')).to_be_visible()
                    assert await measure(f'07-{label}') == edges
                # Running and stopping indicators belong to the overview; the logs still show the selected run.
                for cancelling in (False, True):
                    STATE['active'] = dict(RUNS[0], stage='running', cancelling=cancelling,scheduled=True)
                    await page.reload()
                    await visit('概览')
                    current = main.get_by_role('region', name='当前运行')
                    await expect(current.get_by_role('status')).to_have_text('正在中止' if cancelling else '进行中')
                    await expect(current.get_by_text('计划备份',exact=False)).to_be_visible()
                    if not cancelling:
                        await expect(current.get_by_role('button', name='中止本次')).to_be_visible()
                        assert await measure('10-running') == edges
                    for label in ('Apple 账号', '运行日志', '系统设置', '冲突处理'):
                        await visit(label)
                        await expect(main.get_by_text('正在手动备份…', exact=False)).to_have_count(0)
                        await expect(main.get_by_text('正在计划备份…', exact=False)).to_have_count(0)
                        await expect(main.get_by_text('正在中止，等待进程退出…', exact=True)).to_have_count(0)
                        await expect(main.get_by_role('button', name='中止本次', exact=True)).to_have_count(0)
                if width == 1440:
                    STATE['active']['cancelling'] = False
                    manual = main.get_by_role('region',name='人工待办')
                    await manual.get_by_role('button',name='下一页').click()
                    old = manual.get_by_role('checkbox',name='选择 IMG_0011_暑假相册的原始照片.HEIC')
                    unchanged = manual.get_by_role('checkbox',name='选择 IMG_0012_暑假相册的原始照片.HEIC')
                    await old.check()
                    await unchanged.check()
                    await manual.get_by_role('button',name='IMG_0011_暑假相册的原始照片.HEIC').click()
                    dialog = page.get_by_role('dialog')
                    await expect(dialog.get_by_role('button',name='下载并另存',exact=True)).to_be_visible()
                    FILES['manual'][10]['run'] = PREVIOUS
                    STATE['conflictRevision'] = 1
                    await expect(dialog.get_by_text('这条记录已变化',exact=False)).to_be_visible()
                    await expect(dialog.get_by_role('button',name='下载并另存',exact=True)).to_have_count(0)
                    await page.keyboard.press('Escape')
                    await expect(old).not_to_be_checked()
                    await expect(unchanged).to_be_checked()
                    await expect(manual.get_by_text('第 11–13 项 / 共 13 项')).to_be_visible()
                    FILES['manual'].extend(file_rows(14,1,'size',can_save=True))
                    STATE.update(conflictRevision=2,manualConflictCount=14)
                    await expect(manual.get_by_text('第 11–14 项 / 共 14 项')).to_be_visible()
                    await expect(manual.get_by_role('checkbox',name='选择 IMG_0014_暑假相册的原始照片.HEIC')).not_to_be_checked()
                    await expect(manual.get_by_text('已选 2 项')).to_be_visible()
                    FILES['manual'].pop()
                    FILES['manual'][10]['run'] = RUN
                    STATE.update(conflictRevision=0,manualConflictCount=13)
                STATE['active'] = None
            await page.close()
        await browser.close()
    assert not unsupported, unsupported
    print('PASS: five shared page edges and navigation at 1440, 1024, 820, 390, 360 px')


if __name__ == '__main__':
    dist = Path(__file__).resolve().parents[2] / 'web/dist'
    handler = partial(LocalFiles, directory=dist)
    with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        asyncio.run(exercise(f'http://127.0.0.1:{server.server_port}/'))
