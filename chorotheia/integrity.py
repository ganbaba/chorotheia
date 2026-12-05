"""Bounded reader for the original, sorted JSON integrity baseline."""
import json
import os
import stat
from .guard import SafetyError


class Reader:
    def __init__(self, stream):
        self.stream, self.buffer, self.eof = stream, '', False
        self.decoder = json.JSONDecoder()

    def fill(self):
        chunk = self.stream.read(65536)
        if not chunk:
            self.eof = True
        self.buffer += chunk
        if len(self.buffer) > 1048576:
            raise SafetyError('Integrity baseline value exceeds 1 MiB')

    def whitespace(self):
        while True:
            self.buffer = self.buffer.lstrip()
            if self.buffer or self.eof:
                return
            self.fill()

    def take(self, char):
        self.whitespace()
        if not self.buffer.startswith(char):
            raise ValueError('Invalid integrity baseline JSON')
        self.buffer = self.buffer[1:]

    def value(self):
        self.whitespace()
        while True:
            try:
                value, end = self.decoder.raw_decode(self.buffer)
                self.buffer = self.buffer[end:]
                return value
            except ValueError:
                if self.eof:
                    raise ValueError('Invalid integrity baseline JSON')
                self.fill()


def compare(home, rel, current):
    """Compare legacy sorted entries without retaining the baseline in memory."""
    with home.parent(rel) as (parent, name):
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, 'r', encoding='utf-8') as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise SafetyError('Unsafe integrity baseline')
            if before.st_size > 512 * 1024 * 1024:
                raise SafetyError('Integrity baseline exceeds 512 MiB')
            reader = Reader(stream)
            reader.take('{')
            top, changes, entries = set(), [], False
            while True:
                reader.whitespace()
                if reader.buffer.startswith('}'):
                    reader.take('}')
                    break
                if top:
                    reader.take(',')
                key = reader.value()
                if not isinstance(key, str) or key in top:
                    raise ValueError('Invalid integrity baseline key')
                top.add(key)
                reader.take(':')
                if key != 'entries':
                    reader.value()
                    continue
                entries = True
                reader.take('{')
                previous = None
                while True:
                    reader.whitespace()
                    if reader.buffer.startswith('}'):
                        reader.take('}')
                        break
                    if previous is not None:
                        reader.take(',')
                    path = reader.value()
                    if not isinstance(path, str) or (previous is not None and path <= previous):
                        raise ValueError('Invalid or unsorted baseline paths')
                    previous = path
                    reader.take(':')
                    signature = reader.value()
                    if not isinstance(signature, list):
                        raise ValueError('Invalid baseline signature')
                    if current.get(path) != signature:
                        changes.append(path)
            reader.whitespace()
            if not entries or reader.buffer or not reader.eof:
                raise ValueError('Incomplete or trailing baseline data')
            after = os.fstat(stream.fileno())
            if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise SafetyError('Integrity baseline changed during audit')
            return changes
