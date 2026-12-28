"""Opaque key shared by verified backup history and run notifications."""
import json
import uuid


def coverage(task, volume_identity):
    # Operational preferences (name, schedule, retry) do not change what was backed up.
    settings = task.model_dump(exclude={'display_name','schedule','bounded_retry'})
    material = json.dumps([settings,volume_identity], sort_keys=True, separators=(',',':'))
    return uuid.uuid5(uuid.UUID(task.identity), material).hex
