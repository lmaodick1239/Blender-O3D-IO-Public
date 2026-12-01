"""Lossless, Blender-independent editing of OMSI cabin and walking-path CFGs.

Records are in file order; only editable blocks get IDs. State directives and
bare flags are exposed on the records they affect, not as additional records.
"""
from collections import defaultdict
import math
import re
from typing import NamedTuple


_XYZ = dict.fromkeys(('x', 'y', 'z'), 0.0)
_POINT = {'point': 0}
_SEAT = dict(_XYZ, height=0.0, heading=0.0)
_LIGHTS = {'light1': 0, 'light2': 1, 'light3': 2, 'light4': 3}
_VARS = {'switch_var': '', 'taken_var': ''}
_VAR_POINT = dict(_XYZ, var1=0.0, var2=0.0)
_LINK = {'start': 0, 'end': 0}
_PATH_STATE = {'step_sound': -1, 'room_height': 2.0}
_SETTINGS = {'next_stepsound': 'step_sound', 'next_roomheight': 'room_height'}
_FLAGS = {'{noticketsale}': 'no_ticket_sale', '{withbutton}': 'with_button'}
_SEATS = ('passpos', 'drivpos')
_LINKS = ('pathlink', 'pathlink_oneway')
_ILLUMINATION = 'illumination_interior'

# Mandatory fields only, in on-disk order. stepsoundpack has a variable body.
_CABIN = {
    'entry': _POINT, 'exit': _POINT, 'linktonextveh': _POINT, 'linktoprevveh': _POINT,
    'stamper': {**_POINT, **_XYZ}, 'ticket_sale': {**_POINT, **_XYZ},
    'ticket_sale_money_point': _VAR_POINT,
    'ticket_sale_money_point_2': dict(_VAR_POINT, parent=''),
    'ticket_sale_change_point': _VAR_POINT,
    'ticket_sale_change_point_2': dict(_VAR_POINT, parent=''),
    'passpos': _SEAT, 'drivpos': _SEAT,
}
_PATHS = {'pathpnt': _XYZ, 'pathlink': _LINK, 'pathlink_oneway': _LINK, 'stepsoundpack': {}}
_BODY = {'cabin': _CABIN, 'paths': _PATHS}
SCHEMAS = {tag: defaults.copy() for tag, defaults in {**_CABIN, **_PATHS}.items()}
SCHEMAS['entry'].update(no_ticket_sale=False, with_button=False)
for _seat in _SEATS:
    SCHEMAS[_seat].update(illumination_explicit=False, **_LIGHTS)
SCHEMAS['passpos'].update(_VARS)
for _link in _LINKS:
    SCHEMAS[_link].update(_PATH_STATE)
SCHEMAS['stepsoundpack']['files'] = ''

_KEYWORD = re.compile(r'\[([^\[\]]+)\]')
_EOL = re.compile(r'(\r\n|\r|\n)')
_WORD = re.compile(r'\S+')
_NUMERIC_CHARS = re.compile(r'[0-9.,+eE-]+')
_INTEGER = re.compile(r'[+-]?[0-9]+')
_I32_MIN, _I32_MAX = -(2**31), 2**31 - 1
_F32_MAX = 3.4028235677973366e38  # values at or above this round to infinity in f32


class _Block(NamedTuple):
    start: int  # keyword (or bare token) line
    stop: int   # after the last consumed parameter


class _Source(NamedTuple):
    block: _Block
    record: dict
    attachments: dict  # tokens and illumination blocks owned by this editable record


def new_record(tag: str) -> dict:
    """Return an independent editable record with ID -1 and schema defaults."""
    return {'id': -1, 'tag': tag, 'values': SCHEMAS[tag].copy()}


def _decode(data):
    # Use reversible decoding so unrecognized text does not get normalized.
    if data.startswith(b'\xff\xfe'):
        end = len(data) & ~1
        return data[2:end].decode('utf-16-le', 'surrogatepass'), data[:2], 'utf-16-le', 'surrogatepass', data[end:]
    if data.startswith(b'\xef\xbb\xbf'):
        return data[3:].decode('utf-8', 'surrogateescape'), data[:3], 'utf-8', 'surrogateescape', b''
    # ponytail: no locale-specific codepage guessing. Stock ANSI is cp1252;
    # other legacy codepages stay byte-identical but may display as mojibake.
    if not data.isascii():
        try:
            return data.decode('utf-8'), b'', 'utf-8', 'strict', b''
        except UnicodeDecodeError:
            pass
    return data.decode('cp1252', 'surrogateescape'), b'', 'cp1252', 'surrogateescape', b''


def _numeric_prefix(word):
    match = _NUMERIC_CHARS.match(word)
    return match.group() if match else ''


def _float(word):
    try:
        value = float(_numeric_prefix(word).replace(',', '.'))
    except ValueError:
        return 0.0
    return value if math.isfinite(value) else 0.0


def _int(line):
    match = _WORD.search(line)
    if not match:
        return 0
    word = match.group()
    if _INTEGER.fullmatch(word):
        try:
            return int(word)
        except ValueError:  # Python's limit on enormous decimal integer strings
            pass
    return int(_float(word))


def _value(line, default):
    if isinstance(default, str):
        return line.rstrip()
    if isinstance(default, int):
        return min(_I32_MAX, max(_I32_MIN, _int(line)))
    match = _WORD.search(line)
    value = _float(match.group()) if match else 0.0
    return value if abs(value) < _F32_MAX else 0.0


def _optional_var(line):
    word = line.strip()
    return word if word and not word.startswith(('[', '{')) else ''


class _Document:
    def __init__(self, kind, data):
        if kind not in _BODY:
            raise ValueError(f'Unknown CFG kind: {kind!r}')
        self.kind = kind
        self.body = _BODY[kind]
        text, self.bom, self.encoding, self.errors, self.tail = _decode(data)
        parts = _EOL.split(text)
        self.lines = list(zip(parts[::2], parts[1::2]))
        if parts[-1]:
            self.lines.append((parts[-1], ''))
        self.newline = next((ending for _, ending in self.lines if ending), '\r\n')
        self.sources = []
        self.settings = []
        self.trailing_orphan_light = None
        self.append_at = len(self.lines)
        self.pos = 0
        self._scan()

    def _line(self):
        if self.pos >= len(self.lines):
            return ''
        text, _ = self.lines[self.pos]
        self.pos += 1
        return text

    def _fields(self, schema):
        return {field: _value(self._line(), default) for field, default in schema.items()}

    def _scan(self):
        entry = seat = None
        path_state = _PATH_STATE.copy()
        while self.pos < len(self.lines):
            start = self.pos
            text = self._line()
            if text == '-<DISABLED>-':
                while self.pos < len(self.lines):
                    if self._line() == '-<ENABLED>-':
                        break
                else:
                    self.append_at = start
                continue
            if self.kind == 'cabin' and text in _FLAGS:
                if entry is not None:
                    entry.record['values'][_FLAGS[text]] = True
                    entry.attachments[text].append(_Block(start, self.pos))
                continue
            match = _KEYWORD.fullmatch(text)
            if not match:
                continue
            tag = match.group(1)
            # openOMSI's exact spelling table does not contain these two names;
            # its general keyword scanner returns such names in lower case.
            if tag.lower() in ('linktonextveh', 'linktoprevveh'):
                tag = tag.lower()
            if self.kind == 'paths' and tag in _SETTINGS:
                field = _SETTINGS[tag]
                path_state[field] = _value(self._line(), path_state[field])
                self.settings.append((_Block(start, self.pos), field, path_state[field]))
            elif self.kind == 'cabin' and tag == _ILLUMINATION:
                lights = self._fields(_LIGHTS)
                if seat is not None:
                    seat.record['values'].update(illumination_explicit=True, **lights)
                    seat.attachments[tag].append(_Block(start, self.pos))
                elif self.pos - start <= len(_LIGHTS):
                    self.trailing_orphan_light = _Block(start, self.pos)
            elif tag in self.body:
                record = new_record(tag)
                record['id'] = len(self.sources)
                values = record['values']
                values.update(self._fields(self.body[tag]))
                if tag == 'stepsoundpack':
                    count = max(0, min(_int(self._line()), len(self.lines) - self.pos))
                    values['files'] = '\n'.join(self._line().rstrip() for _ in range(count))
                elif tag in _LINKS:
                    values.update(path_state)
                elif tag in _SEATS:
                    if seat is not None:
                        values.update({field: seat.record['values'][field] for field in _LIGHTS})
                    if tag == 'passpos':
                        for field in _VARS:
                            word = _optional_var(self.lines[self.pos][0]) if self.pos < len(self.lines) else ''
                            if not word:
                                break
                            values[field] = word
                            self._line()
                source = _Source(_Block(start, self.pos), record, defaultdict(list))
                self.sources.append(source)
                if tag == 'entry':
                    entry = source
                elif tag in _SEATS:
                    seat = source


def parse(kind: str, data: bytes) -> list[dict]:
    """Parse a ``cabin`` or ``paths`` CFG; return ordered, contiguous source IDs."""
    return [source.record for source in _Document(kind, data).sources]


def _format(value):
    return str(value)


def _replace(text, old_type, value, *, trimmed=False):
    replacement = _format(value)
    if isinstance(old_type, str):
        left = len(text) - len(text.lstrip()) if trimmed else 0
        return text[:left] + replacement + text[max(left, len(text.rstrip())):]
    word = _WORD.search(text)
    if not word:
        return text + replacement
    prefix = _numeric_prefix(word.group())
    end = word.start() + len(prefix) if prefix else word.end()
    return text[:word.start()] + replacement + text[end:]


def _sound_files(value):
    return value.split('\n') if value else []


def _validate(tag, values):
    for field, default in SCHEMAS[tag].items():
        value = values[field]
        if isinstance(default, float):
            valid = type(value) in (float, int) and -_F32_MAX < value < _F32_MAX
        elif type(default) is int:
            valid = type(value) is int and _I32_MIN <= value <= _I32_MAX
        elif type(default) is bool:
            valid = type(value) is bool
        else:
            valid = isinstance(value, str) and '\r' not in value and (field == 'files' or '\n' not in value)
        if not valid:
            raise ValueError(f'Invalid {tag}.{field}: {value!r}')
    if tag == 'passpos':
        switch, taken = (values[field] for field in _VARS)
        if (taken and not switch) or any(word and not _optional_var(word) for word in (switch, taken)):
            raise ValueError('Passenger variables cannot be blank or start with [ or {; taken_var requires switch_var')


class _Edits:
    def __init__(self, document):
        self.doc = document
        self.changed = {}
        self.added = defaultdict(list)
        self.separators = {}  # insertion boundary and offset after existing optional variables

    def remove(self, block):
        self.changed.update(dict.fromkeys(range(block.start, block.stop)))

    def replace(self, index, default, value, *, trimmed=False):
        self.changed[index] = _replace(self.doc.lines[index][0], default, value, trimmed=trimmed)

    def fields(self, block, schema, old, values, *, complete=False):
        missing = []
        for index, (field, default) in enumerate(schema.items(), block.start + 1):
            value = values[field]
            if index >= block.stop:
                missing.append(_format(value))
                if complete or value != old[field]:
                    self.added[block.stop].extend(missing)
                    missing.clear()
            elif value != old[field]:
                self.replace(index, default, value)

    def finish(self, original):
        if not (self.changed or self.added):
            return original
        doc = self.doc
        lines = []
        guards = []
        for index in range(len(doc.lines) + 1):
            ending = (doc.lines[index - 1][1] if index else '') or doc.newline
            added = self.added.get(index, ())
            if added and lines and not lines[-1][1]:
                lines[-1] = (lines[-1][0], ending)
            if index in self.separators:
                guards.append((len(lines) + self.separators[index], ending))
            lines.extend((text, ending) for text in added)
            if index < len(doc.lines):
                text, ending = doc.lines[index]
                text = self.changed.get(index, text)
                if text is not None:
                    lines.append((text, ending))
        # When a removed optional variable/block exposes unrelated text, a blank
        # prevents the openOMSI reader from treating the text as another variable.
        for index, ending in reversed(guards):
            if index < len(lines) and _optional_var(lines[index][0]):
                lines.insert(index, ('', ending))
        pieces = []
        previous = ''
        for text, ending in lines:
            # Joining formerly separate lines must not fuse bare CR + empty LF.
            if previous == '\r' and not text and ending == '\n':
                pieces.append('\r')
            pieces.extend((text, ending))
            previous = ending
        payload = ''.join(pieces)
        try:
            return doc.bom + payload.encode(doc.encoding, doc.errors) + doc.tail
        except UnicodeEncodeError:
            if original:
                raise  # A localized edit must not transcode an existing document.
            return payload.encode('utf-8-sig')


def _source_pack(edits, block, old, values, *, complete):
    if values['files'] == old['files']:
        if complete:
            available = block.stop - block.start - 2
            if available < 0:
                edits.added[block.stop].append('0')
            elif _int(edits.doc.lines[block.start + 1][0]) > available:
                # Rust caps the count to available lines at EOF. Keep that
                # effective count when there will be appended lines to read.
                edits.replace(block.start + 1, 0, available)
        return
    files = _sound_files(values['files'])
    start = block.start + 2
    if block.stop < start:
        edits.added[block.stop].extend([str(len(files)), *files])
        return
    if len(files) != block.stop - start:
        edits.replace(start - 1, 0, len(files))
    for index, name in enumerate(files, start):
        if index >= block.stop:
            edits.added[block.stop].append(name)
        elif name != edits.doc.lines[index][0].rstrip():
            edits.replace(index, '', name)
    edits.remove(_Block(start + len(files), block.stop))


def _source_cabin(edits, source, old, values, tag, *, appending):
    block, _, attachments = source
    if tag == 'entry':
        for token, field in _FLAGS.items():
            if values[field] and not old[field]:
                edits.added[block.stop].append(token)
            elif not values[field]:
                for owned in attachments.get(token, ()):
                    edits.remove(owned)
    if tag == 'passpos':
        var_count = 0
        for offset, field in enumerate(_VARS, block.start + 1 + len(_SEAT)):
            value = values[field]
            if value:
                var_count += 1
                if offset >= block.stop:
                    edits.added[block.stop].append(value.strip())
                elif value != old[field]:
                    edits.replace(offset, '', value.strip(), trimmed=True)
            elif offset < block.stop:
                edits.changed[offset] = None
        if var_count < len(_VARS):
            edits.separators[block.stop] = len(edits.added.get(block.stop, ()))
    if tag in _SEATS:
        lights = attachments.get(_ILLUMINATION, ())
        if values['illumination_explicit']:
            if lights:
                edits.fields(lights[-1], _LIGHTS, old, values, complete=appending)
            else:
                edits.added[block.stop].extend(
                    [f'[{_ILLUMINATION}]', *(_format(values[field]) for field in _LIGHTS)])
        else:
            for owned in lights:
                edits.remove(owned)


def _new_lines(tag, schema, values):
    yield f'[{tag}]'
    if tag == 'stepsoundpack':
        files = _sound_files(values['files'])
        yield str(len(files))
        yield from files
    else:
        yield from (_format(values[field]) for field in schema)
    if tag == 'passpos':
        yield from (values[field].strip() for field in _VARS if values[field])
    if tag in _SEATS and values['illumination_explicit']:
        yield f'[{_ILLUMINATION}]'
        yield from (_format(values[field]) for field in _LIGHTS)
    if tag == 'entry':
        yield from (token for token, field in _FLAGS.items() if values[field])


def render(kind: str, original_bytes: bytes, records: list[dict]) -> bytes:
    """Patch original CFG bytes using retained source IDs and append new records.

    Omit a source ID to delete its block. Keep retained records in source order
    and list ID -1 records last, in authoring order. Inherited lighting values
    are read-only unless the seat's ``illumination_explicit`` is set.
    """
    doc = _Document(kind, original_bytes)
    edits = _Edits(doc)
    retained = {}
    new = []
    last = -1
    for record in records:
        index, tag, values = record['id'], record['tag'], record['values']
        if tag not in doc.body:
            raise ValueError(f'Invalid {kind} record tag: {tag!r}')
        _validate(tag, values)
        if index == -1:
            new.append(record)
        elif new or type(index) is not int or not last < index < len(doc.sources):
            raise ValueError('Source IDs must be valid and increasing, followed by new (ID -1) records')
        else:
            original_tag = doc.sources[index].record['tag']
            if tag != original_tag and not (tag in _LINKS and original_tag in _LINKS):
                raise ValueError(f'Cannot change {original_tag} source record to {tag}')
            retained[index] = record
            last = index

    state = _PATH_STATE.copy()
    settings = iter(doc.settings)
    current = next(settings, None)
    available = {}

    def advance(before):
        nonlocal current
        while current and current[0].start < before:
            block, field, value = current
            state[field] = value
            available[field] = block
            current = next(settings, None)

    def link_settings(at, values):
        for setting, field in _SETTINGS.items():
            value = values[field]
            if value != state[field]:
                if field in available:
                    edits.replace(available[field].start + 1, _PATH_STATE[field], value)
                else:
                    edits.added[at].extend([f'[{setting}]', _format(value)])
                state[field] = value
        available.clear()

    for source in doc.sources:
        block, old_record, attachments = source
        advance(block.start)
        record = retained.get(old_record['id'])
        if record is None:
            edits.remove(block)
            for owned in attachments.values():
                for part in owned:
                    edits.remove(part)
            continue
        tag, values = record['tag'], record['values']
        old = old_record['values']
        if tag != old_record['tag']:
            edits.changed[block.start] = f'[{tag}]'
        if tag in _LINKS:
            link_settings(block.start, values)
        complete = bool(new) or (tag == 'entry' and any(values[field] for field in _FLAGS.values()))
        if tag in _SEATS:
            complete = complete or values['illumination_explicit'] or any(values.get(field) for field in _VARS)
        if tag == 'stepsoundpack':
            _source_pack(edits, block, old, values, complete=complete)
        else:
            edits.fields(block, doc.body[tag], old, values, complete=complete)
            _source_cabin(edits, source, old, values, tag, appending=bool(new))

    if new:
        if (orphan := doc.trailing_orphan_light) is not None:
            missing = len(_LIGHTS) + 1 - (orphan.stop - orphan.start)
            edits.added[orphan.stop].extend(['0'] * missing)
        advance(doc.append_at)
        # A trailing setting with a missing parameter would otherwise consume
        # the first appended keyword. Its missing value was read as zero.
        for block in available.values():
            if block.stop == block.start + 1:
                edits.added[block.stop].append('0')
        available.clear()  # Appending must not rewrite existing, unused settings.
        for record in new:
            tag, values = record['tag'], record['values']
            if tag in _LINKS:
                link_settings(doc.append_at, values)
            edits.added[doc.append_at].extend(_new_lines(tag, doc.body[tag], values))
        if (doc.append_at < len(doc.lines) and tag == 'passpos'
                and not values['taken_var'] and not values['illumination_explicit']):
            edits.added[doc.append_at].append('')  # Keep the disabled marker out of optional vars.
    return edits.finish(original_bytes)
