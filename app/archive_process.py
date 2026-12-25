"""Private supervisor for the opt-in archive build; no CLI passthrough."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys

from . import deployment
from .engine import drain, exchange, execute
from .runner import Stop


def archive_engine(task, action, session, job, folder):
    if getattr(deployment, 'TRIAL_ONLY', False) and action not in ('auth','verify','sample'):
        raise Stop('blocked')
    if action == 'backup' and not getattr(task, 'archive_root', None):
        return execute_archive(task, action, session, job, folder, enabled=True)
    return execute(task, action, session, job, folder)


def execute_archive(task, action, session, job, folder, *, enabled=False):
    if enabled is not True or action != 'backup' or task.bounded_retry:
        raise Stop('failed')
    _supervise(task, session, job, folder, 'archive_worker')


def _supervise(task, session, job, folder, module, *, timeout=None):
    if module not in ('archive_worker', 'archive_child'):
        raise Stop('failed')
    job.check()
    root = Path(__file__).resolve().parents[1]
    engine = getattr(deployment, 'ENGINE_SOURCE', root/'engine/src')
    tz = 'Asia/Shanghai'
    if task.advanced is not None and task.advanced.archive_timezone:
        tz = task.advanced.archive_timezone
    env = {'PYTHONPATH': os.pathsep.join((str(root), str(engine))),
           'HOME':'/tmp', 'TZ': tz}
    data = {key:getattr(task, key) for key in ('email','region','videos','folder')}
    if task.advanced is not None and task.advanced.has_overrides():
        data['advanced'] = task.advanced.model_dump(exclude_defaults=True)
    with ExitStack() as stack:
        reader, writer = os.pipe()
        report = stack.enter_context(os.fdopen(reader,'rb',buffering=0))
        sink = stack.enter_context(os.fdopen(writer,'wb',buffering=0))
        proc = stack.enter_context(subprocess.Popen(
            [sys.executable,'-P','-B','-m',module,str(writer),str(session)],
            pass_fds=(writer,), start_new_session=True, cwd=folder, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0))
        sink.close()
        try:
            try:
                proc.stdin.write(json.dumps(data).encode())
                proc.stdin.close()
            except BrokenPipeError:
                pass
            exchange(proc, task, 'backup', job, report, archive=True, timeout=timeout)
        finally:
            drain(proc)
