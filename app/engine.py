"""The fixed fork is the only child process. No engine output is forwarded."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import select
import signal
import socket
import subprocess
import sys
import time

from . import cli_policy, config
from .runner import EngineDeadline, Stop, StreamExhausted

MFA = re.compile(rb'Please enter two-factor authentication code'
                 rb'(?: or device index \(a(?:\.\.[a-z])?\) to send SMS with a code)?: *$')


def _advanced_args(task, action):
    """Compile non-default safe advanced settings into CLI flags."""
    adv = task.advanced
    if adv is None:
        return []
    out = []
    if action == 'auth':
        if adv.mfa_no_auto_push:
            out.append('--mfa-no-auto-push')
        if adv.adp_web_access:
            out.append('--adp-web-access')
        return out
    if action in ('xmp_only', 'list_names', 'rebuild_baseline') and (adv.until_found is not None or adv.set_exif_datetime):
        if action != 'rebuild_baseline':
            raise ValueError('incompatible media options')
    if adv.adp_web_access:
        out.append('--adp-web-access')
    if adv.size is not None:
        out.extend(['--size', adv.size])
    if adv.live_photo_size is not None:
        out.extend(['--live-photo-size', adv.live_photo_size])
    if adv.force_size:
        out.append('--force-size')
    if adv.align_raw is not None:
        out.extend(['--align-raw', adv.align_raw])
    if adv.skip_photos:
        out.append('--skip-photos')
    if adv.skip_live_photos and task.videos:
        out.append('--skip-live-photos')
    if adv.skip_screenshots:
        out.append('--skip-screenshots')
    if adv.xmp_sidecar or (action=='backup' and adv.cleanup_requires_xmp()):
        out.append('--xmp-sidecar')
    if adv.set_exif_datetime and action not in ('xmp_only', 'list_names', 'rebuild_baseline'):
        out.append('--set-exif-datetime')
    if adv.keep_unicode_in_filenames:
        out.append('--keep-unicode-in-filenames')
    if adv.live_photo_mov_filename_policy is not None:
        out.extend(['--live-photo-mov-filename-policy', adv.live_photo_mov_filename_policy])
    for pattern in adv.exclude_filename:
        out.extend(['--exclude-filename', pattern])
    if action == 'backup' and adv.recent is not None:
        out.extend(['--recent', str(adv.recent)])
    if adv.until_found is not None and action not in ('xmp_only', 'list_names', 'rebuild_baseline'):
        out.extend(['--until-found', str(adv.until_found)])
    if adv.use_os_locale:
        out.append('--use-os-locale')
    if adv.preserve_original_jpeg_extension:
        out.append('--preserve-original-jpeg-extension')
    if adv.library is not None:
        out.extend(['--library', adv.library])
    for album in adv.albums:
        out.extend(['--album', album])
    if adv.created_after is not None or adv.created_before is not None:
        start_iso, stop_iso = config.date_window_bounds(
            adv.created_after, adv.created_before, adv.date_timezone)
        if start_iso is not None:
            out.extend(['--skip-created-before', start_iso])
        if stop_iso is not None:
            out.extend(['--skip-created-after', stop_iso])
    if action in ('backup', 'xmp_only', 'rebuild_baseline'):
        prefix = '' if task.folder == '.' else '../'
        for attr, flag in (
            ('live_photo_directory', '--live-photo-directory'),
            ('screenshot_directory', '--screenshot-directory'),
            ('video_directory', '--video-directory'),
        ):
            target = getattr(adv, attr)
            if target is not None:
                out.extend([flag, prefix + target])
    return out


def preview_options(task, action='backup'):
    """Pure local preview of advanced CLI options and scope."""
    adv = task.advanced
    if action == 'xmp_only':
        scope = 'metadata_only'
    elif action == 'list_names':
        scope = 'names_only'
    elif adv is not None and adv.until_found is not None:
        scope = 'limited'
    else:
        scope = 'media'
    opts = []
    if adv is not None:
        if adv.folder_structure is not None:
            opts.extend(['--folder-structure', adv.folder_structure])
        if adv.file_match_policy is not None:
            opts.extend(['--file-match-policy', adv.file_match_policy])
        if adv.temp_suffix is not None:
            opts.extend(['--temp-suffix', adv.temp_suffix])
        opts.extend(_advanced_args(task, action))
    if action == 'xmp_only':
        opts.append('--xmp-sidecar-only')
    elif action == 'list_names':
        opts.append('--only-print-filenames')
    return scope, opts


def command(task, action, session):
    if action == 'rebuild_baseline':
        raise ValueError('自动清理停用期间不能重新认领旧文件')
    common = ['--domain', task.region, '--cookie-directory', str(session)]
    if action == 'verify':
        return cli_policy.validate_argv(
            action, [sys.executable, '-P', '-m', 'icloudpd.photojetty_session', *common])
    args = [sys.executable, '-P', '-m', 'starters.icloudpd', '--log-level', 'info',
            '--no-progress-bar', '--username', task.email, *common,
            '--password-provider', 'console', '--mfa-provider', 'console']
    if action == 'auth':
        args.append('--auth-only')
        args.extend(_advanced_args(task, action))
        return cli_policy.validate_argv(action, args)
    if action not in ('backup','sample','xmp_only','list_names','rebuild_baseline'):
        raise ValueError
    adv = task.advanced
    file_match = (adv.file_match_policy if adv and adv.file_match_policy else 'name-size-dedup-with-suffix')
    folder_structure = (adv.folder_structure if adv and adv.folder_structure else '{:%Y/%m}')
    temp_suffix = (adv.temp_suffix if adv and adv.temp_suffix else '.partial')
    args.extend(['--directory', '.', '--file-match-policy', file_match,
                 '--folder-structure', folder_structure, '--temp-suffix', temp_suffix])
    if not task.videos:
        args.extend(['--skip-videos', '--skip-live-photos'])
    args.extend(_advanced_args(task, action))
    if action == 'sample':
        args.extend(['--recent', '3'])
    elif action == 'xmp_only':
        args.append('--xmp-sidecar-only')
    elif action == 'list_names':
        args.append('--only-print-filenames')
    elif action == 'rebuild_baseline':
        args.append('--auto-delete')
    return cli_policy.validate_argv(
        action,
        args,
    )


def unique(items):
    if len(dict(items)) != len(items):
        raise ValueError
    return dict(items)


def validate_result(raw):
    try:
        data = json.loads(raw.decode(), object_pairs_hook=unique)
    except ValueError:
        raise Stop('unknown') from None
    if (not isinstance(data, dict) or set(data) != {'version','stage','result','retryable'}
            or type(data['version']) is not int or data['version'] != 1 or data['stage'] != 'session'):
        raise Stop('unknown')
    status = data['result']
    if data['retryable'] is not (status in ('service','network','limited')):
        raise Stop('unknown')
    if status in ('challenge', 'missing'):
        raise Stop('needs_auth')
    if status != 'valid':
        raise Stop(status if status in ('network','limited','service','cancelled') else 'unknown')


def drain(proc):
    # Container init reaps descendants. Do not release the run while its group exists.
    deadline = time.monotonic() + 3
    while True:
        proc.poll()
        try:
            os.killpg(proc.pid, signal.SIGTERM if time.monotonic() < deadline else signal.SIGKILL)
        except ProcessLookupError:
            proc.wait()
            return
        time.sleep(.05)


class EngineExit(Stop):
    """Child exited nonzero; structured incomplete evidence may refine the result."""


EXHAUSTED = b'{"version":1,"result":"stream_exhausted"}\n'


def exchange(proc, task, action, job, report=None, *, timeout=None, guard_socket=None):
    streams = {proc.stdout: b'', proc.stderr: b''}
    line_bufs = {proc.stdout: b'', proc.stderr: b''}
    if report is not None:
        streams[report] = b''
    if guard_socket is not None:
        streams[guard_socket] = b''
    evidence = b''
    limit = {'verify':60,'auth':360,'sample':600,'backup':86400,
             'xmp_only':3600,'list_names':600,'rebuild_baseline':14400}[action]
    deadline = time.monotonic() + (limit if timeout is None else min(limit, timeout))
    asked = set()
    result = bytearray()
    password = b'iCloud Password for ' + task.email.encode() + b':'

    def emit_line(raw: bytes) -> None:
        text = raw.decode('utf-8', errors='replace').strip()
        if not text:
            return
        if password.decode('utf-8', errors='ignore') in text or MFA.search(raw):
            return
        log_fn = getattr(job, 'log', None)
        if log_fn is not None:
            log_fn(text)

    while streams:
        job.check()
        if time.monotonic() > deadline:
            raise EngineDeadline()
        ready, _, _ = select.select(list(streams), [], [], .25)
        for stream in ready:
            chunk = os.read(stream.fileno(), 4096)
            if not chunk:
                if stream in line_bufs and line_bufs[stream]:
                    emit_line(line_bufs[stream])
                    line_bufs[stream] = b''
                del streams[stream]
                continue
            if stream is guard_socket:
                if chunk != b'?':
                    raise Stop('unknown')
                job.check()
                guard_socket.sendall(b'!')
                continue
            if stream is report:
                # Drain even oversized reports, retaining one byte beyond the exact frame.
                evidence = (evidence + chunk)[:len(EXHAUSTED)+1]
                continue
            if action == 'verify':
                if stream is proc.stdout:
                    result.extend(chunk)
                    if len(result) > 512:
                        raise Stop('unknown')
                continue
            # Line-buffer sanitized operational logs while keeping prompt detection intact.
            line_bufs[stream] += chunk
            while b'\n' in line_bufs[stream] or b'\r' in line_bufs[stream]:
                parts = re.split(rb'[\r\n]+', line_bufs[stream], maxsplit=1)
                emit_line(parts[0])
                line_bufs[stream] = parts[1] if len(parts) > 1 else b''
            if len(line_bufs[stream]) > 1024:
                emit_line(line_bufs[stream][:512])
                line_bufs[stream] = line_bufs[stream][512:]
            tail = streams[stream] = (streams[stream] + chunk)[-2048:]
            if tail.rstrip(b' ').endswith(password):
                stage = 'password'
            elif MFA.search(tail):
                stage = 'code'
            else:
                continue
            if action != 'auth':
                raise Stop('needs_auth' if stage == 'code' else 'unknown')
            if stage in asked or stage == 'password' and asked:
                raise Stop('failed')
            asked.add(stage)
            log_fn = getattr(job, 'log', None)
            if log_fn is not None:
                log_fn('等待输入 Apple ID 密码' if stage == 'password' else '等待输入双重认证验证码',
                       level='info', category='auth')
            job.emit("await_" + stage)
            proc.stdin.write(job.ask(stage).encode() + b'\n')
            streams[stream] = b''
            line_bufs[stream] = b''
    # EOF is not process exit. Keep checking cancellation and the volume
    # during the existing five-second exit grace, never past the action limit.
    exit_deadline=min(deadline,time.monotonic()+5)
    while True:
        job.check()
        remaining=exit_deadline-time.monotonic()
        if remaining<=0:
            raise EngineDeadline()
        try:
            code=proc.wait(timeout=min(.25,remaining))
            break
        except subprocess.TimeoutExpired:
            continue
    job.check()
    if code == 1 and evidence == EXHAUSTED and action in ('sample','backup'):
        log_fn = getattr(job, 'log', None)
        if log_fn is not None:
            log_fn('流传输重试预算已耗尽（5s / 15s 均失败），已中止并触发告警', level='error', category='error')
        job.emit('stream_exhausted')
        raise StreamExhausted()
    if code:
        log_fn = getattr(job, 'log', None)
        if log_fn is not None:
            log_fn(f'引擎异常退出（action={action}, exit={code}）', level='error', category='error')
        job.emit('engine_nonzero')
        raise EngineExit('failed')
    if action == 'verify':
        validate_result(result)
        job.emit("session_valid")
    else:
        log_fn = getattr(job, 'log', None)
        if log_fn is not None:
            log_fn(f'引擎步骤完成（action={action}, exit=0）', level='info', category='system')
        job.emit(action + "_exited")


def execute(task, action, session, job, folder):
    job.check()
    bounded_retry = action in ('backup','sample') and task.bounded_retry and not (action=='backup' and task.advanced and task.advanced.has_destructive())
    if bounded_retry and not config.BOUNDED_RETRY_AVAILABLE:
        raise Stop('failed')
    if action=='backup' and task.advanced and task.advanced.has_destructive() and not (
            getattr(job,'guard_publication',False) and getattr(job,'inventory',{}).get('cleanup')):
        raise Stop('failed')
    args = command(task, action, session)
    env = {k:os.environ[k] for k in ("PYTHONPATH","HOME","TZ","PYTHONDONTWRITEBYTECODE","PYTHONUNBUFFERED") if k in os.environ}
    if getattr(job,'scratch_db',None) and action in ('backup','sample','xmp_only'):
        env['PHOTOJETTY_STAGE_DB'] = job.scratch_db
    if task.advanced is not None and task.advanced.archive_timezone:
        env['TZ'] = task.advanced.archive_timezone
    else:
        env.setdefault('TZ', 'Asia/Shanghai')
    with ExitStack() as stack:
        report = None
        pass_fds = ()
        if bounded_retry:
            log_fn = getattr(job, 'log', None)
            if log_fn is not None:
                log_fn('已启用有限流传输重试保护（5s / 15s，最多 2 次，取消优先）', level='info', category='system')
            reader, writer = os.pipe()
            report = stack.enter_context(os.fdopen(reader, 'rb', buffering=0))
            sink = stack.enter_context(os.fdopen(writer, 'wb', buffering=0))
            pass_fds = (writer,)
            env['PHOTOJETTY_RETRY_FD'] = str(writer)
        guard_socket = child_socket = None
        if action in ('backup','sample','xmp_only') and getattr(job, 'guard_publication', False):
            guard_socket, child_socket = socket.socketpair()
            stack.enter_context(guard_socket)
            stack.enter_context(child_socket)
            pass_fds += (child_socket.fileno(),)
            env['PHOTOJETTY_GUARD_FD'] = str(child_socket.fileno())
            if action in ('backup','xmp_only'):
                env['PHOTOJETTY_INVENTORY'] = json.dumps(dict(job.inventory, guard_fd=child_socket.fileno()))
        summary_file = None
        if action in ('backup', 'sample', 'xmp_only', 'rebuild_baseline') and session is not None:
            summary_file = Path(session) / '.photojetty-summary.json'
            summary_file.unlink(missing_ok=True)
            env['PHOTOJETTY_SUMMARY_PATH'] = str(summary_file)
        if action == 'rebuild_baseline':
            env['PHOTOJETTY_REBUILD_BASELINE'] = '1'
        proc = stack.enter_context(subprocess.Popen(
            args, cwd=folder or session, start_new_session=True, env=env, pass_fds=pass_fds,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            bufsize=0, close_fds=True))
        failure = None
        try:
            if report is not None:
                sink.close()
            if action == 'verify':
                proc.stdin.write(task.email.encode() + b'\n')
                proc.stdin.close()
            if child_socket is not None:
                child_socket.close()
                exchange(proc, task, action, job, report, guard_socket=guard_socket)
            else:
                exchange(proc, task, action, job, report)
        except EngineExit as error:
            failure = error
        finally:
            drain(proc)
            if summary_file is not None and summary_file.is_file() and not summary_file.is_symlink():
                try:
                    parsed = json.loads(summary_file.read_text(encoding='utf-8'))
                    if isinstance(parsed, dict):
                        job.engine_summary = parsed
                except (OSError, ValueError):
                    pass
        if failure is not None:
            evidence=job.engine_summary
            if (summary_file is not None and isinstance(evidence,dict)
                    and type(evidence.get('assets_failed')) is int
                    and (evidence.get('listing_complete') is False or evidence['assets_failed']>0)):
                raise Stop('incomplete')
            raise failure
        if summary_file is not None and (not isinstance(job.engine_summary, dict)
                    or job.engine_summary.get('listing_complete') is not True
                    or type(job.engine_summary.get('assets_failed')) is not int):
            raise Stop('incomplete')
