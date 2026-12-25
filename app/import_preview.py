"""Read-only projection of PhotoJetty and documented policy shapes."""
from collections import defaultdict
from dataclasses import dataclass, field
import re
import tomllib
import unicodedata

from app.config import Invalid, Task, UnsupportedRetry, folder_key
from .scheduler import ScheduledTask

CURRENT = {key: key for key, field in Task.model_fields.items() if field.is_required()}
OPTIONAL = Task.model_fields.keys() - CURRENT.keys()
LEGACY = dict(username='email', domain='region', directory='folder', skip_videos='videos')
BLOCKED = re.compile(
    'pass|secret|token|cookie|session|auth|code|otp|mfa|smtp|notification|script|'
    'delete|move|rename|takeover|purge|quarantine|cron|schedule|enabled|watch'
)
DESTRUCTIVE_ADV = frozenset({
    'auto_delete',
    'prune_orphans',
    'prune_orphans_adopt_existing',
    'delete_after_download',
    'keep_icloud_recent_days',
    'delete_list',
    'delete_list_allow_undated',
    'delete_list_max',
})


@dataclass
class Row:
    mapping: dict
    values: dict
    unknown: tuple
    disabled: tuple
    issues: set = field(default_factory=set)
    review: tuple = ()
    enabled: bool = field(default=False, init=False)
    guided: bool = field(default=False, init=False)


@dataclass
class Preview:
    rows: tuple = ()
    error: str = ''
    candidate: dict | None = None


def label(key):
    return key if re.fullmatch('[a-zA-Z_][a-zA-Z0-9_-]{0,63}', key) else '<field>'


def project(raw, mapping):
    unknown, disabled = [], []
    for key in raw.keys() - mapping.keys():
        names = disabled if BLOCKED.search(key.casefold()) else unknown
        names.append(label(key))
    adv = raw.get('advanced')
    if isinstance(adv, dict):
        for key in sorted(adv.keys()):
            if key in DESTRUCTIVE_ADV:
                disabled.append('advanced.' + label(key))
    row = Row(dict(mapping), {}, tuple(sorted(unknown)), tuple(sorted(disabled)))
    if unknown:
        row.issues.add('unknown')
    if disabled:
        row.issues.add('blocked_fields')
    values = {target:raw[key] for key, target in mapping.items()}
    if mapping == LEGACY:
        if type(values['videos']) is bool:
            values['videos'] = not values['videos']
        folder = values['folder']
        if isinstance(folder, str) and folder.startswith('/'):
            row.issues.add('choose_folder')
            # Validate the remaining fields without exposing a legacy absolute path.
            values['folder'] = 'placeholder'
    try:
        row.values = Task.parse(values).model_dump()
    except UnsupportedRetry:
        row.issues.add('unsupported_retry')
    except Invalid:
        row.issues.add('invalid_task')
    if 'choose_folder' in row.issues:
        row.values.pop('folder', None)
    return row


def conflicts(rows, existing):
    def keys(values):
        if 'email' in values:
            yield 'account', (values['email'].casefold(), values['region'])
        folders = set()
        if 'folder' in values:
            folders.add(values['folder'])
        adv = values.get('advanced')
        if isinstance(adv, dict):
            for k in ('live_photo_directory', 'screenshot_directory', 'video_directory'):
                v = adv.get(k)
                if isinstance(v, str):
                    folders.add(v)
        for f in folders:
            yield 'directory', folder_key(f)

    occupied = {key for task in existing for key in keys(task)}
    groups = defaultdict(list)
    for row in rows:
        for key in keys(row.values):
            groups[key].append(row)
    for key, group in groups.items():
        for row in group:
            if key in occupied:
                row.issues.add('existing_' + key[0])
            if len(group) > 1:
                row.issues.add(key[0] + '_conflict')


def policy_row(record, bundle):
    required = ('name','username','directory')
    if not all(type(record.get(k)) is str and record[k].strip() for k in required):
        raise Invalid
    if Task.model_fields.keys() & record.keys() or 'tasks' in record or 'policy' in record:
        raise Invalid
    # Validate only the email constraint; don't manufacture missing task settings.
    from pydantic import TypeAdapter, ValidationError
    try:
        email = TypeAdapter(Task.model_fields['email'].rebuild_annotation()).validate_python(
            record['username'], strict=True)
    except ValidationError:
        raise Invalid from None
    if email.startswith('-'):
        raise Invalid
    row = Row({'username':'email','name':'name','directory':'choose_folder'},
              {'email':email, 'name':record['name']}, (), (),
              {'choose_folder','choose_region','choose_media'})
    review, disabled, unknown = [], [], []
    fields = {k:v for k,v in record.items() if k not in required}
    if not bundle:
        section = fields.pop('icloudpd', {})
        if not isinstance(section,dict):
            raise Invalid
        fields.update({'icloudpd.' + k:v for k,v in section.items()})
    scope = {'album','library'} if bundle else {'icloudpd.album','icloudpd.size','icloudpd.recent'}
    for key in fields:
        if key in scope:
            review.append(key)
        else:
            target = disabled if BLOCKED.search(key.casefold()) or key in {
                'aws','notifications','timezone'} else unknown
            target.append('.'.join(label(part) for part in key.split('.')))
    row.review = tuple(sorted(review))
    row.disabled = tuple(sorted(disabled))
    row.unknown = tuple(sorted(unknown))
    if review:
        row.issues.add('review_scope')
    if disabled:
        row.issues.add('blocked_fields')
    if unknown:
        row.issues.add('unknown')
    return row


def sensitive(value, *, in_advanced=False):
    if isinstance(value,dict):
        for k, v in value.items():
            if in_advanced and k == 'mfa_no_auto_push' and type(v) is bool:
                continue
            if re.search(r'pass|pwd|secret|token|cookie|session|credential|otp|auth|verification|2fa|mfa|code|api.?key|密码|验证码|会话',k,re.I):
                return True
            if sensitive(v, in_advanced=(not in_advanced and k == 'advanced')):
                return True
        return False
    return isinstance(value,list) and any(sensitive(v) for v in value)


def preview(text, *, existing=(), reject_secrets=False):
    """Only M1 flat fields or versioned document shapes; never infer CLI defaults."""
    try:
        data = tomllib.loads(text)
        if reject_secrets and sensitive(data):
            return Preview(error='credentials')
        if CURRENT.keys() <= data.keys():
            if {'policy','tasks','username','directory','name'} & data.keys():
                raise Invalid
            mapping = CURRENT | {key:key for key in OPTIONAL & data.keys()}
            rows = (project(data, mapping),)
            conflicts(rows, existing)
            result = Preview(rows)
            # Only a complete native task may cross the editable boundary.
            # Validate its schedule but never copy activation or frequency.
            if (not data.keys() - mapping.keys() - {'schedule'}
                    and 'unsupported_retry' not in rows[0].issues
                    and not any(d.startswith('advanced.') for d in rows[0].disabled)):
                try:
                    task = ScheduledTask.parse(data)
                except Invalid:
                    rows[0].issues.add('invalid_task')
                else:
                    if task.advanced and task.advanced.has_destructive():
                        rows[0].issues.add('blocked_fields')
                    else:
                        result.candidate = task.model_dump(exclude={'schedule'})
            return result
        bundle = 'policy' in data
        if bundle and set(data) != {'policy'}:
            raise Invalid
        records = data['policy'] if bundle else [data]
        if not isinstance(records,list) or not records or not all(isinstance(r,dict) for r in records):
            raise Invalid
        rows = tuple(policy_row(r, bundle) for r in records)
        accounts = {item['email'].casefold() for item in existing if 'email' in item}
        for row in rows:
            if row.values['email'].casefold() in accounts:
                row.issues.add('possible_existing_account')
        for field in ('name','directory'):
            seen = {}
            for record, row in zip(records, rows):
                key = unicodedata.normalize('NFC',record[field]).casefold()
                if key in seen:
                    for item in (seen[key],row):
                        item.issues.add(field + '_conflict')
                seen[key] = row
        for row in rows:
            row.guided = row.issues == {'choose_folder','choose_region','choose_media'}
        return Preview(rows)
    except (ValueError, RecursionError):
        return Preview(error='invalid_or_unsupported')
