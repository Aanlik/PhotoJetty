"""Runtime allowlist matching the 66 official icloudpd v1.36.2 long options."""
from __future__ import annotations

SAFE_USER_OPTIONS: frozenset[str] = frozenset({
    '--directory',
    '--size',
    '--live-photo-size',
    '--until-found',
    '--album',
    '--library',
    '--skip-videos',
    '--skip-screenshots',
    '--skip-live-photos',
    '--live-photo-directory',
    '--screenshot-directory',
    '--video-directory',
    '--xmp-sidecar',
    '--xmp-sidecar-only',
    '--force-size',
    '--folder-structure',
    '--set-exif-datetime',
    '--keep-unicode-in-filenames',
    '--live-photo-mov-filename-policy',
    '--align-raw',
    '--file-match-policy',
    '--skip-created-before',
    '--skip-created-after',
    '--skip-photos',
    '--exclude-filename',
    '--temp-suffix',
    '--username',
    '--use-os-locale',
    '--only-print-filenames',
    '--domain',
    '--mfa-no-auto-push',
})

DESTRUCTIVE_USER_OPTIONS: frozenset[str] = frozenset({
    '--auto-delete',
    '--prune-orphans',
    '--prune-orphans-adopt-existing',
    '--delete-after-download',
    '--keep-icloud-recent-days',
    '--delete-list',
    '--delete-list-allow-undated',
    '--delete-list-max',
})

USER_OPTIONS: frozenset[str] = SAFE_USER_OPTIONS | DESTRUCTIVE_USER_OPTIONS

BACKEND_OPTIONS: frozenset[str] = frozenset({
    '--auth-only',
    '--adp-web-access',
    '--cookie-directory',
    '--recent',
    '--list-albums',
    '--list-libraries',
    '--help',
    '--version',
    '--log-level',
    '--no-progress-bar',
    '--password-provider',
    '--mfa-provider',
    '--webui-host',
})

FORBIDDEN_OPTIONS: frozenset[str] = frozenset({
    '--smtp-username',
    '--smtp-password',
    '--smtp-host',
    '--smtp-port',
    '--smtp-no-tls',
    '--notification-email',
    '--notification-email-from',
    '--notification-script',
    '--ignore-indexing-state',
    '--password',
    '--threads-num',
    '--watch-with-interval',
    '--webui-api',
})

ALL_OFFICIAL_OPTIONS: frozenset[str] = USER_OPTIONS | BACKEND_OPTIONS | FORBIDDEN_OPTIONS

FORK_OPTIONS: frozenset[str] = frozenset({
    '--preserve-original-jpeg-extension',
})

FLAG_OPTIONS: frozenset[str] = frozenset({
    '--adp-web-access',
    '--auth-only',
    '--auto-delete',
    '--delete-after-download',
    '--delete-list-allow-undated',
    '--force-size',
    '--help',
    '--ignore-indexing-state',
    '--keep-unicode-in-filenames',
    '--list-albums',
    '--list-libraries',
    '--mfa-no-auto-push',
    '--no-progress-bar',
    '--only-print-filenames',
    '--prune-orphans',
    '--prune-orphans-adopt-existing',
    '--set-exif-datetime',
    '--skip-live-photos',
    '--skip-photos',
    '--skip-screenshots',
    '--skip-videos',
    '--smtp-no-tls',
    '--use-os-locale',
    '--version',
    '--webui-api',
    '--xmp-sidecar',
    '--xmp-sidecar-only',
})

VALUED_OPTIONS: frozenset[str] = ALL_OFFICIAL_OPTIONS - FLAG_OPTIONS

_COMMON_BACKEND = frozenset({
    '--cookie-directory',
    '--log-level',
    '--no-progress-bar',
    '--password-provider',
    '--mfa-provider',
})

_MEDIA_USER = (SAFE_USER_OPTIONS - frozenset({
    '--mfa-no-auto-push',
    '--only-print-filenames',
    '--xmp-sidecar-only',
})) | FORK_OPTIONS | frozenset({'--adp-web-access'})

_ACTION_SPECS: dict[str, dict[str, frozenset[str] | bool | str]] = {
    'verify': {
        'module': 'icloudpd.photojetty_session',
        'allow_scheduled': False,
        'required': frozenset(),
        'allowed': frozenset({'--domain', '--cookie-directory'}),
    },
    'auth': {
        'module': 'starters.icloudpd',
        'allow_scheduled': False,
        'required': frozenset({'--auth-only'}),
        'allowed': _COMMON_BACKEND | frozenset({
            '--auth-only',
            '--username',
            '--domain',
            '--mfa-no-auto-push',
            '--adp-web-access',
        }),
    },
    'sample': {
        'module': 'starters.icloudpd',
        'allow_scheduled': False,
        'required': frozenset({'--recent'}),
        'allowed': _COMMON_BACKEND | _MEDIA_USER | frozenset({'--recent'}),
    },
    'backup': {
        'module': 'starters.icloudpd',
        'allow_scheduled': True,
        'required': frozenset(),
        'allowed': _COMMON_BACKEND | _MEDIA_USER | frozenset({'--recent'}),
    },
    'xmp_only': {
        'module': 'starters.icloudpd',
        'allow_scheduled': False,
        'required': frozenset({'--xmp-sidecar-only'}),
        'allowed': _COMMON_BACKEND | (
            _MEDIA_USER - frozenset({'--until-found', '--set-exif-datetime'})
        ) | frozenset({'--xmp-sidecar-only'}),
    },
    'list_names': {
        'module': 'starters.icloudpd',
        'allow_scheduled': False,
        'required': frozenset({'--only-print-filenames'}),
        'allowed': _COMMON_BACKEND | (
            _MEDIA_USER - frozenset({'--until-found', '--set-exif-datetime'})
        ) | frozenset({'--only-print-filenames'}),
    },
    'rebuild_baseline': {
        'module': 'starters.icloudpd',
        'allow_scheduled': False,
        'required': frozenset({'--auto-delete'}),
        'allowed': _COMMON_BACKEND | (
            _MEDIA_USER - frozenset({'--until-found', '--set-exif-datetime'})
        ) | frozenset({'--auto-delete'}),
    },
}


def validate_argv(
    action: str,
    argv: list[str],
    *,
    scheduled: bool = False,
    allow_destructive: bool = False,
) -> list[str]:
    """Validate an icloudpd subprocess argv against the V1 CLI allowlist policy."""
    spec = _ACTION_SPECS.get(action)
    if spec is None:
        raise ValueError(f'unsupported action: {action}')
    if scheduled and not spec['allow_scheduled']:
        raise ValueError(f'action cannot be scheduled: {action}')
    if (len(argv) < 4 or argv[1] != '-P' or argv[2] != '-m'
            or argv[3] != spec['module']):
        raise ValueError(f'unexpected entrypoint for action: {action}')

    destructive_ok = bool(allow_destructive and action == 'backup')
    allowed: frozenset[str] = spec['allowed']  # type: ignore[assignment]
    if destructive_ok:
        allowed = allowed | DESTRUCTIVE_USER_OPTIONS
    required: frozenset[str] = spec['required']  # type: ignore[assignment]
    seen: set[str] = set()
    i = 4
    while i < len(argv):
        token = argv[i]
        if not isinstance(token, str) or not token.startswith('--') or token == '--':
            raise ValueError(f'disallowed argument syntax: {token!r}')
        if '=' in token:
            raise ValueError(f'inline option assignment forbidden: {token!r}')
        if token in FORBIDDEN_OPTIONS:
            raise ValueError(f'forbidden option: {token}')
        if (
            token in DESTRUCTIVE_USER_OPTIONS
            and not destructive_ok
            and not (action == 'rebuild_baseline' and token == '--auto-delete')
        ):
            raise ValueError(f'destructive option not enabled: {token}')
        if token not in ALL_OFFICIAL_OPTIONS and token not in FORK_OPTIONS:
            raise ValueError(f'unknown option: {token}')
        if token not in allowed:
            raise ValueError(f'option {token} not allowed for action {action}')
        seen.add(token)
        if token in VALUED_OPTIONS:
            if i + 1 >= len(argv) or not isinstance(argv[i + 1], str):
                raise ValueError(f'missing value for option: {token}')
            i += 2
        else:
            i += 1

    missing = required - seen
    if missing:
        raise ValueError(f'missing required option(s) for {action}: {sorted(missing)}')
    return argv
