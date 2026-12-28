"""One-shot deployment helper, never imported by the web service."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import struct
import tempfile


def owner_acl(raw,uid):
    """Only accept the exact Linux access ACL observed on private fnOS roots."""
    undefined=0xffffffff
    entries=((1,7,undefined),(2,7,uid),(4,0,undefined),(16,7,undefined),(32,0,undefined))
    return raw==struct.pack('<I',2)+b''.join(struct.pack('<HHI',*row) for row in entries)


def private_root(path,*,fnos=False):
    info=path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid():
        return False
    mode=stat.S_IMODE(info.st_mode)
    return mode==0o700 or (fnos and mode==0o770 and
        owner_acl(os.getxattr(path,'system.posix_acl_access',follow_symlinks=False),info.st_uid))



def provision(state,keys,*,fnos=False):
    if state.samefile(keys):
        raise OSError('需要独立密钥卷')
    for path in (state,keys):
        if not private_root(path,fnos=fnos):
            raise OSError('需要应用独占的私有卷')
    fd=os.open(keys,os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if any(state.iterdir()) or os.listdir(fd):
            raise OSError('仅允许在全新空卷初始化；已有数据请挂载原密钥')
        flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW
        with os.fdopen(os.open('photojetty-smtp',flags,0o400,dir_fd=fd),'wb') as key:
            key.write(secrets.token_bytes(32))
            key.flush()
            os.fsync(key.fileno())
        os.fsync(fd)
    finally:
        os.close(fd)


def install(env,*,checkpoint=None):
    """fnOS install callback only. Reinstalls with retained data are not fresh."""
    if env.get('TRIM_APP_STATUS')!='INSTALL' or env.get('TRIM_OLD_APPVER'):
        return
    if env.get('TRIM_UID')!=str(os.getuid()):
        raise OSError('安装身份不匹配')
    state,keys=(Path(env[name]) for name in ('TRIM_PKGVAR','TRIM_PKGETC'))
    if not state.is_absolute() or not keys.is_absolute():
        raise OSError('安装路径必须为绝对路径')
    state,keys=state.resolve(strict=True),keys.resolve(strict=True)
    if state in keys.parents or keys in state.parents:
        raise OSError('密钥必须独立存放')
    if checkpoint is not None:
        # Only the freshly reserved empty checkpoint may precede the first key.
        if (list(state.iterdir())!=[checkpoint] or not private_root(checkpoint)
                or not checkpoint.name.startswith('.install-')):
            raise OSError('安装检查点不匹配')
        state=checkpoint
    if any(state.iterdir()) or any(keys.iterdir()):
        return
    provision(state,keys,fnos=True)


def archive_marker(root,folder,name):
    """Read only the enrollment marker, never follow a substituted child."""
    directory=os.open(folder,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=root)
    try:
        info=os.fstat(directory)
        if info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)!=0o700:
            raise OSError('private directory required')
        fd=os.open(name,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW,dir_fd=directory)
        try:
            info=os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_uid!=os.getuid()
                    or stat.S_IMODE(info.st_mode)!=0o600):
                raise OSError('private marker required')
            marker=os.read(fd,33)
            if len(marker)!=32:
                raise OSError('invalid marker')
            return marker
        finally:
            os.close(fd)
    finally:
        os.close(directory)


VOLUME_SLOTS={'x':'share-x','y':'share-y'}


def fixture_share(env,folder='share',*,empty=False):
    # Offline Linux fixture only: never interpret a supplied path as a bind source.
    allowed={'share'} if folder=='share' else set(VOLUME_SLOTS.values())
    if folder not in allowed:
        raise OSError('unknown volume')
    share=Path('/fixture')/folder
    paths=env.get('TRIM_DATA_SHARE_PATHS','').split(':')
    if len(paths)!=len(set(paths)) or not set(paths)<={'/fixture/'+name for name in allowed}:
        raise OSError('invalid authorization list')
    archive=share/'archive-v1'
    if (str(share) not in paths
            or env.get('TRIM_PKGVAR')!='/fixture/var' or env.get('TRIM_PKGETC')!='/fixture/etc'
            or env.get('TRIM_UID')!=str(os.getuid()) or share.resolve(strict=True)!=share
            or not private_root(share) or not private_root(archive)):
        raise OSError('unauthorized share')
    with open('/proc/self/mountinfo') as mounts:
        paths=[line.split()[4] for line in mounts]
    if (paths.count(str(share))!=1 or any(p.startswith(str(share)+'/') for p in paths)
            or not os.access(archive,os.W_OK) or (empty and any(archive.iterdir()))):
        raise OSError('invalid share mount')
    return share


def _shared_root(env):
    """Validate a single fnOS data-share root, independent of app private dirs."""
    raw = env.get('TRIM_DATA_SHARE_PATHS', '')
    parts = [p for p in raw.split(':') if p]
    if len(parts) != 1:
        raise OSError('need exactly one shared archive path')
    share = Path(parts[0])
    if not share.is_absolute() or share.resolve(strict=True) != share:
        raise OSError('invalid shared archive path')
    info = share.lstat()
    if not stat.S_ISDIR(info.st_mode) or not os.access(share, os.W_OK | os.X_OK):
        raise OSError('shared archive directory unavailable')
    for key in ('TRIM_PKGVAR', 'TRIM_PKGETC', 'TRIM_APPDEST'):
        val = env.get(key)
        if val:
            other = Path(val).resolve(strict=True)
            if other == share or other in share.parents or share in other.parents:
                raise OSError('shared archive overlaps app directory')
    return share


def check_shared(env):
    """Verify strict 0600 private volume.key matches shared archive .photojetty."""
    root = Path(env['TRIM_PKGVAR'])
    if (env.get('TRIM_UID') != str(os.getuid()) or not root.is_absolute()
            or root.resolve(strict=True) != root or not private_root(root, fnos=True)):
        raise OSError('invalid application directory')
    share = _shared_root(env)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        state_key = archive_marker(fd, 'state-v1', 'volume.key')
    finally:
        os.close(fd)
    sfd = os.open(share, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        mfd = os.open('.photojetty', os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=sfd)
        try:
            info = os.fstat(mfd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise OSError('invalid shared marker')
            shared_key = os.read(mfd, 33)
            if len(shared_key) != 32:
                raise OSError('invalid shared marker')
        finally:
            os.close(mfd)
    finally:
        os.close(sfd)
    if not secrets.compare_digest(state_key, shared_key):
        raise OSError('unpaired shared archive')


def check_archive(env,folder="archive-v1"):
    root=Path(env['TRIM_PKGVAR'])
    if (env.get('TRIM_UID')!=str(os.getuid()) or not root.is_absolute()
            or root.resolve(strict=True)!=root or not private_root(root,fnos=True)):
        raise OSError('invalid application directory')
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        state=archive_marker(fd,'state-v1','volume.key')
        if folder=='share' or folder in VOLUME_SLOTS.values():
            external=os.open(fixture_share(env,folder),os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:
                archive=archive_marker(external,'archive-v1','.photojetty')
            finally:
                os.close(external)
        else:
            archive=archive_marker(fd,folder,'.photojetty')
        if not secrets.compare_digest(state,archive):
            raise OSError('unpaired volumes')
    finally:
        os.close(fd)


def wizard_hook(env,hook,*,volumes=False):
    slots=VOLUME_SLOTS if volumes else {'a':'archive-v1','b':'archive-b-v1'}
    if hook in ('install_init','install_callback'):
        if env['wizard_archive_slot'] not in slots:
            raise OSError
        if env.get('TRIM_APP_STATUS')!='INSTALL' or env.get('TRIM_OLD_APPVER'):
            raise OSError
        if hook=='install_init':
            return
    elif hook not in ('upgrade_init','upgrade_callback'):
        raise OSError

    root=Path(env['TRIM_PKGVAR'])
    if (env.get('TRIM_UID')!=str(os.getuid()) or not root.is_absolute()
            or root.resolve(strict=True)!=root or not private_root(root,fnos=True)):
        raise OSError
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit('安装或升级正在进行，请等待完成后重试') from None
        publish_project(env,hook,root,slots)
    finally:
        os.close(fd)


def read_slot(record):
    fd=os.open(record,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        info=os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_uid!=os.getuid()
                or stat.S_IMODE(info.st_mode)!=0o600):
            raise OSError
        return os.read(fd,2).decode('ascii')
    finally:
        os.close(fd)


def bind_install(target,state,archive,*,published):
    # Never rebind an interrupted install to a different empty directory.
    if not target.is_absolute() or target.resolve(strict=True)!=target or not private_root(target):
        raise OSError
    receipt=target/'install.binding'
    identity=b''.join(f'{s.st_dev}:{s.st_ino}:{s.st_ctime_ns}\n'.encode()
                      for s in (state.lstat(),archive))
    if not published:
        try:
            fd=os.open(receipt,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd,'wb') as out:
                out.write(identity)
                out.flush()
                os.fsync(out.fileno())
    fd=os.open(receipt,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        info=os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_uid!=os.getuid()
                or stat.S_IMODE(info.st_mode)!=0o600 or os.read(fd,len(identity)+1)!=identity):
            raise OSError
    finally:
        os.close(fd)


def publish_project(env,hook,root,slots):
    record=root/'archive.slot'
    if hook=='install_callback':
        choice=env['wizard_archive_slot']
        folder=slots[choice]
        pending=root/('.install-'+choice)
        if folder in VOLUME_SLOTS.values():
            archive=(fixture_share(env,folder,empty=True)/'archive-v1').lstat()
            # Bind the first durable checkpoint, before either receipt exists.
            pending=root/f'.install-{choice}-{archive.st_dev}-{archive.st_ino}-{archive.st_ctime_ns}'
            directories=('state-v1',)
        else:
            directories=('state-v1',folder)
        if not any(root.iterdir()):
            pending.mkdir(mode=0o700)
        if list(root.iterdir())==[pending] and private_root(pending) and not any(pending.iterdir()):
            try:
                install(env,checkpoint=pending)
            except OSError:
                print('PhotoJetty: SMTP key unavailable',file=sys.stderr)
        # Only resume our own unfinished, unregistered layout.
        names={p.name for p in root.iterdir()}
        if not private_root(pending) or names-{pending.name,record.name,*directories}:
            raise OSError
        if record.name in names and read_slot(record)!=choice:
            raise OSError
        for name in directories:
            path=root/name
            if name not in names:
                if record.name in names:
                    raise OSError
                path.mkdir(mode=0o700)
            if not private_root(path) or any(path.iterdir()):
                raise OSError
        if folder in VOLUME_SLOTS.values():
            bind_install(Path(env['TRIM_APPDEST']),root/'state-v1',archive,published=record.name in names)
        if record.name not in names:
            staged=pending/'slot'
            if not any(pending.iterdir()):
                with os.fdopen(os.open(staged,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'wb') as out:
                    out.write(choice.encode())
                    out.flush()
                    os.fsync(out.fileno())
            if read_slot(staged)!=choice:
                raise OSError
            os.rename(staged,record)
        if any(pending.iterdir()):
            raise OSError
    else:
        if any(root.glob('.install-*')):
            raise OSError
        choice=read_slot(record)
        folder=slots[choice]
        check_archive(env,folder)
        if hook=='upgrade_init':
            return

    # The distributed project has no services until a validated callback publishes it.
    target=Path(env['TRIM_APPDEST'])
    docker=target/'docker'
    if not target.is_absolute() or docker.resolve(strict=True)!=docker or not private_root(target):
        raise OSError
    template=Path(__file__).with_name('compose.template').read_text()
    if template.count('@ARCHIVE@')!=1:
        raise OSError
    if folder in VOLUME_SLOTS.values():
        if template.count('@SLOT@')!=1:
            raise OSError
        template=template.replace('@SLOT@',choice)
        folder=f'/fixture/{folder}/archive-v1'
    import tempfile
    with tempfile.TemporaryDirectory(dir=docker) as staging:
        project=Path(staging)/'docker-compose.yaml'
        with os.fdopen(os.open(project,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'w') as out:
            out.write(template.replace('@ARCHIVE@',folder))
        os.replace(project,docker/'docker-compose.yaml')
    if hook=='install_callback':
        pending.rmdir()


_SYSTEM_PREFIXES = (
    '/bin', '/sbin', '/usr', '/etc', '/var', '/proc', '/sys', '/dev',
    '/run', '/lib', '/lib64', '/boot', '/root', '/tmp',
)


def _is_safe_accessible(path_str, forbidden_roots, share_roots):
    if not path_str or not path_str.startswith('/') or '\x00' in path_str or '\n' in path_str:
        return None
    raw = Path(path_str)
    if raw.is_symlink():
        return None
    try:
        resolved = raw.resolve(strict=True)
    except OSError:
        return None
    if not resolved.is_dir():
        return None
    text = str(resolved)
    if text == '/':
        return None
    for prefix in _SYSTEM_PREFIXES:
        if text == prefix or text.startswith(prefix + '/'):
            return None
    for share in share_roots:
        if resolved == share or resolved in share.parents or share in resolved.parents:
            return None
    for forb in forbidden_roots:
        if resolved == forb or resolved in forb.parents or forb in resolved.parents:
            return None
    return resolved


def sync_accessible_native(env):
    """Sync fnOS TRIM_DATA_ACCESSIBLE_PATHS directly for native (non-Docker) installs."""
    import fcntl
    if env.get('TRIM_UID') != str(os.getuid()):
        raise RuntimeError('运行身份不匹配')
    appdest = Path(env['TRIM_APPDEST']).resolve(strict=True)
    pkgvar = Path(env['TRIM_PKGVAR']).resolve(strict=True)
    pkgetc = Path(env['TRIM_PKGETC']).resolve(strict=True)
    if not private_root(pkgvar, fnos=True):
        raise RuntimeError('状态根目录权限不安全')
    state_dir = pkgvar / 'state-v1'
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_fd = os.open(state_dir / 'authorized-mounts.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        blocked = state_dir / 'mounts-sync-error.txt'
        forbidden = (appdest, pkgvar, pkgetc)
        share_roots = set()
        for part in env.get('TRIM_DATA_SHARE_PATHS', '').split(':'):
            part = part.strip()
            if part.startswith('/'):
                try:
                    share_roots.add(Path(part).resolve(strict=True))
                except OSError:
                    share_roots.add(Path(part).resolve(strict=False))
        seen = set()
        mounts = []
        for raw_part in env.get('TRIM_DATA_ACCESSIBLE_PATHS', '').split(':'):
            resolved = _is_safe_accessible(raw_part.strip(), forbidden, share_roots)
            if resolved is None or resolved in seen:
                continue
            seen.add(resolved)
            text = str(resolved)
            mount_id = 'ext-' + hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]
            mounts.append({
                'id': mount_id,
                'label': resolved.name or text,
                'host_path': text,
                'container_path': text,
                'native': True,
            })
        mounts.sort(key=lambda m: (m['label'].casefold(), m['id']))
        manifest_path = state_dir / 'authorized-mounts.json'
        payload = json.dumps({'version': 1, 'mounts': mounts}, ensure_ascii=False, indent=2) + '\n'
        with tempfile.NamedTemporaryFile(mode='w', dir=state_dir, delete=False, encoding='utf-8') as f:
            tmp = Path(f.name)
            try:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
                os.chmod(tmp, 0o600)
                os.replace(tmp, manifest_path)
            finally:
                tmp.unlink(missing_ok=True)
        blocked.unlink(missing_ok=True)
        return mounts
    finally:
        os.close(lock_fd)


def sync_accessible(env):
    """Sync fnOS TRIM_DATA_ACCESSIBLE_PATHS into authorized-mounts.json and docker-compose.yaml."""
    import fcntl
    appdest = Path(env['TRIM_APPDEST']).resolve(strict=True)
    pkgvar = Path(env['TRIM_PKGVAR']).resolve(strict=True)
    pkgetc = Path(env['TRIM_PKGETC']).resolve(strict=True)
    state_dir = pkgvar / 'state-v1'
    if not state_dir.is_dir():
        return []
    lock_fd = os.open(state_dir / 'authorized-mounts.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        return _sync_accessible_locked(env, appdest, pkgvar, pkgetc, state_dir)
    finally:
        os.close(lock_fd)


def _sync_accessible_locked(env, appdest, pkgvar, pkgetc, state_dir):
    forbidden = (appdest, pkgvar, pkgetc)
    share_roots = set()
    for part in env.get('TRIM_DATA_SHARE_PATHS', '').split(':'):
        part = part.strip()
        if part.startswith('/'):
            try:
                share_roots.add(Path(part).resolve(strict=True))
            except OSError:
                share_roots.add(Path(part).resolve(strict=False))
    seen = set()
    mounts = []
    for raw_part in env.get('TRIM_DATA_ACCESSIBLE_PATHS', '').split(':'):
        resolved = _is_safe_accessible(raw_part.strip(), forbidden, share_roots)
        if resolved is None or resolved in seen:
            continue
        seen.add(resolved)
        text = str(resolved)
        mount_id = 'ext-' + hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]
        label = resolved.name or text
        mounts.append({
            'id': mount_id,
            'label': label,
            'host_path': text,
            'container_path': f'/mnt/nas/{mount_id}',
        })
    mounts.sort(key=lambda m: (m['label'].casefold(), m['id']))
    # Write manifest atomically inside state-v1 (0600)
    manifest_path = state_dir / 'authorized-mounts.json'
    payload = json.dumps({'version': 1, 'mounts': mounts}, ensure_ascii=False, indent=2) + '\n'
    with tempfile.NamedTemporaryFile(mode='w', dir=state_dir, delete=False, encoding='utf-8') as f:
        tmp = Path(f.name)
        try:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, manifest_path)
        finally:
            tmp.unlink(missing_ok=True)
    # Rewrite docker-compose.yaml from docker-compose.base.yaml if present
    compose_dir = appdest / 'docker'
    base_path = compose_dir / 'docker-compose.base.yaml'
    live_path = compose_dir / 'docker-compose.yaml'
    if base_path.is_file():
        base_text = base_path.read_text(encoding='utf-8')
        extra = ''.join(
            f"      - type: bind\n"
            f"        source: {json.dumps(m['host_path'], ensure_ascii=False)}\n"
            f"        target: {m['container_path']}\n"
            f"        bind:\n"
            f"          create_host_path: false\n"
            for m in mounts
        )
        if extra and '    stop_grace_period: 30s\n' in base_text:
            rendered = base_text.replace('    stop_grace_period: 30s\n', extra + '    stop_grace_period: 30s\n', 1)
        else:
            rendered = base_text
        with tempfile.NamedTemporaryFile(mode='w', dir=compose_dir, delete=False, encoding='utf-8') as f:
            tmp = Path(f.name)
            try:
                f.write(rendered)
                f.flush()
                os.fsync(f.fileno())
                os.chmod(tmp, 0o644)
                os.replace(tmp, live_path)
            finally:
                tmp.unlink(missing_ok=True)
    return mounts


if __name__=='__main__':
    if not os.getuid():
        raise SystemExit('需要非 root 应用身份')
    import sys
    if len(sys.argv)==3 and sys.argv[1] in ('--wizard','--volumes'):
        try:
            wizard_hook(os.environ,sys.argv[2],volumes=sys.argv[1]=='--volumes')
        except (OSError,KeyError,RuntimeError,UnicodeError):
            raise SystemExit('请核对安装选择、原归档位置记录及卷配对') from None
        raise SystemExit(0)
    if sys.argv[1:] == ['--bind-isolated']:
        root = Path(os.environ['TRIM_PKGVAR'])
        state, archive = root/'state-v1', root/'archive-v1'
        if (os.environ.get('TRIM_APP_STATUS') != 'INSTALL' or os.environ.get('TRIM_OLD_APPVER')
                or os.environ.get('TRIM_UID') != str(os.getuid())
                or root.resolve(strict=True) != root or not private_root(root, fnos=True)
                or any(not private_root(d) or any(d.iterdir()) for d in (state, archive))):
            raise SystemExit('首次登记要求空白私有目录')
        bind_install(Path(os.environ['TRIM_APPDEST']), state, archive.lstat(), published=False)
        raise SystemExit(0)
    if sys.argv[1:] == ['--prepare-shared-state']:
        root = Path(os.environ['TRIM_PKGVAR'])
        if (os.environ.get('TRIM_APP_STATUS') != 'INSTALL' or os.environ.get('TRIM_OLD_APPVER')
                or os.environ.get('TRIM_UID') != str(os.getuid()) or not root.is_absolute()
                or root.resolve(strict=True) != root or not private_root(root, fnos=True)
                or any(root.iterdir())):
            raise SystemExit('仅限首次安装的空白私有状态目录')
        (root/'state-v1').mkdir(mode=0o700)
        raise SystemExit(0)
    if sys.argv[1:] == ['--bind-shared']:
        try:
            root = Path(os.environ['TRIM_PKGVAR'])
            state = root/'state-v1'
            share = _shared_root(os.environ)
            if (os.environ.get('TRIM_APP_STATUS') != 'INSTALL' or os.environ.get('TRIM_OLD_APPVER')
                    or os.environ.get('TRIM_UID') != str(os.getuid())
                    or root.resolve(strict=True) != root or not private_root(root, fnos=True)
                    or not private_root(state) or any(state.iterdir()) or any(share.iterdir())):
                raise OSError('not empty')
            bind_install(Path(os.environ['TRIM_APPDEST']), state, share.lstat(), published=False)
        except (OSError, KeyError, RuntimeError):
            raise SystemExit('首次登记要求空白私有状态目录和空白共享归档目录') from None
        raise SystemExit(0)
    if sys.argv[1:] == ['--check-shared']:
        try:
            check_shared(os.environ)
        except (OSError, KeyError, RuntimeError):
            raise SystemExit('升级已停止，请恢复原私有状态卷和共享归档目录并检查权限') from None
        raise SystemExit(0)
    if sys.argv[1:] == ['--sync-accessible']:
        try:
            sync_accessible(os.environ)
        except (OSError, KeyError, RuntimeError, ValueError):
            raise SystemExit('授权目录同步失败，请检查目录权限与挂载状态') from None
        raise SystemExit(0)
    if sys.argv[1:] == ['--sync-accessible-native']:
        try:
            sync_accessible_native(os.environ)
        except (OSError, KeyError, RuntimeError, ValueError):
            raise SystemExit('授权目录同步失败，请检查目录权限与路径状态') from None
        raise SystemExit(0)
    action=sys.argv[1] if len(sys.argv)>1 else None
    if sys.argv[1:]==['--verify-share'] or sys.argv[1:]==['--prepare-archive','share']:
        try:
            fixture_share(os.environ,empty=True)
        except (OSError,RuntimeError):
            raise SystemExit('需要已授权、独立挂载的空白测试归档目录') from None
        if action=='--verify-share':
            raise SystemExit(0)
    if action in ('--check-archive','--prepare-archive'):
        folder=sys.argv[2] if len(sys.argv)>2 else 'archive-v1'
        if len(sys.argv)>3 or folder not in ('archive-v1','archive-b-v1','share'):
            raise SystemExit('无效的归档位置')
    if action=='--check-archive':
        try:
            check_archive(os.environ,folder)
        except (OSError,KeyError,RuntimeError):
            raise SystemExit('升级已停止，请恢复原状态卷和归档卷并检查权限') from None
        raise SystemExit(0)
    if action=='--prepare-archive':
        root=Path(os.environ['TRIM_PKGVAR'])
        if (os.environ.get('TRIM_APP_STATUS')!='INSTALL' or os.environ.get('TRIM_OLD_APPVER')
                or os.environ.get('TRIM_UID')!=str(os.getuid()) or not root.is_absolute()
                or root.resolve(strict=True)!=root or not private_root(root,fnos=True) or any(root.iterdir())):
            raise SystemExit('仅限首次安装的空白私有目录')
        (root/'state-v1').mkdir(mode=0o700)
        if folder!='share':
            (root/folder).mkdir(mode=0o700)
        raise SystemExit(0)
    if sys.argv[1:]==['--fnos-install']:
        try:
            install(os.environ)
        except (OSError,KeyError,RuntimeError):
            raise SystemExit('邮件密钥初始化未完成，请核对应用目录和权限') from None
        raise SystemExit(0)
    if sys.argv[1:]:
        raise SystemExit('未知安装模式')
    mounts={line.split()[4] for line in Path('/proc/self/mountinfo').read_text().splitlines()}
    if not {'/state','/run/secrets'} <= mounts:
        raise SystemExit('缺少独立挂载')
    try:
        provision(Path('/state'),Path('/run/secrets'))
    except OSError:
        raise SystemExit('未初始化密钥，请检查空卷条件或恢复原密钥') from None
