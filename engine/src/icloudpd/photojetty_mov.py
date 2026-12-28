"""Locate only the creation/modification fields in a QuickTime movie."""
import struct


def timestamp_fields(source, size):
    # The cloud copy must match byte-for-byte outside these offsets, including
    # every box header, timescale, duration, sample table and media payload.
    containers = {(): {b'moov'}, (b'moov',): {b'trak'},
                  (b'moov', b'trak'): {b'mdia'}}
    headers = {(b'moov',): b'mvhd', (b'moov', b'trak'): b'tkhd',
               (b'moov', b'trak', b'mdia'): b'mdhd'}

    def walk(start, end, path):
        pos = start
        while pos < end:
            source.seek(pos)
            if end - pos < 8:
                raise ValueError
            length, kind = struct.unpack('>I4s', source.read(8))
            header = 8
            if length == 1:
                length, = struct.unpack('>Q', source.read(8))
                header = 16
            elif length == 0:
                length = end - pos
            if not header <= length <= end - pos:
                raise ValueError
            body = pos + header
            if kind in containers.get(path, ()):
                yield from walk(body, pos + length, (*path, kind))
            elif kind == headers.get(path):
                version = source.read(1)
                if version not in (b'\0', b'\1'):
                    raise ValueError
                width = 8 if version == b'\1' else 4
                # Require full header body, not a truncated pseudo-header.
                minimum = {b'mvhd': 100, b'tkhd': 84, b'mdhd': 24}[kind]
                if length - header < minimum + (12 if width == 8 else 0):
                    raise ValueError
                yield body + 4, body + 4 + 2 * width
            pos += length

    try:
        return tuple(walk(0, size, ()))
    except (ValueError, struct.error):
        return ()
    finally:
        source.seek(0)
