"""Admin-only notice operations; the caller authenticates the current session."""
from fastapi import HTTPException

FIELDS = {
    'notice-list': set(),
    'notice-detail': {'id'},
    'notice-review': {'id'},
    'notice-cancel': {'id','nonce'},
    'notice-resend': {'id','nonce','confirmed'},
    'notice-clear': set(),
}


def notice_response(notices, op, data, token, account_target=None):
    if not isinstance(data,dict):
        raise ValueError
    if op == 'notice-clear':
        if data != {}:
            raise ValueError
        return dict(cleared=notices.clear())
    if op == 'notice-list' and set(data) == {'before'}:
        key = data['before']
    else:
        if set(data) != FIELDS.get(op):
            raise ValueError
        key = data.get('id')
    if data and (type(key) is not int or not 0 < key < 2**53):
        raise ValueError
    if op == 'notice-list':
        rows = notices.records(before=key)
        return dict(enabled=notices.enabled,rows=rows[:30],more=len(rows)>30)
    if op == 'notice-detail':
        rows = notices.records(event=key,account_target=account_target)
        if not rows:
            raise HTTPException(404)
        return rows[0]
    try:
        if op == 'notice-review':
            return notices.review(key,token)
        nonce = data['nonce']
        if not isinstance(nonce,str) or len(nonce) != 32:
            raise ValueError
        if op == 'notice-cancel':
            notices.ledger.cancel(key,token,nonce)
            return {}
        result = notices.resend(key,token,nonce,confirmed=data['confirmed'])
        return dict(delivery=result)
    except PermissionError:
        raise HTTPException(409) from None
