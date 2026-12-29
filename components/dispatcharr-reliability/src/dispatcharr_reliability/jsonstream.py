"""Reading a large JSON array from a binary stream one item at a time, with the standard library only."""

import codecs
import json

CHUNK = 65536
_WHITESPACE = " \t\r\n"


def json_items(stream, key=None, chunk=CHUNK):
    """Each item of the JSON array in a binary `stream`, decoded one at a time.

    The array is the whole document, or with `key` the value of that key in a top-level object (no items if it is
    absent). Only one item and one chunk are held at once. A truncated or malformed body raises ValueError.
    """
    decoder, text = json.JSONDecoder(), codecs.getincrementaldecoder("utf-8")()
    buf, pos, eof = "", 0, False

    def more():
        nonlocal buf, pos, eof
        data = stream.read(chunk)
        eof = not data
        buf, pos = buf[pos:] + text.decode(data, final=eof), 0

    def peek():
        nonlocal pos
        while True:
            while pos < len(buf) and buf[pos] in _WHITESPACE:
                pos += 1
            if pos < len(buf) or eof:
                return buf[pos : pos + 1]
            more()

    def expect(char):
        nonlocal pos
        if peek() != char:
            raise ValueError(f"expected {char!r} at {pos}")
        pos += 1

    def value():
        nonlocal pos
        peek()
        while True:
            try:
                item, end = decoder.raw_decode(buf, pos)
            except ValueError:
                if eof:
                    raise
                more()
                continue
            if end == len(buf) and not eof:  # a number may continue in the next chunk
                more()
                continue
            pos = end
            return item

    if key is not None:
        expect("{")
        while True:
            if peek() == "}":
                return
            name = value()
            expect(":")
            if name == key:
                break
            value()
            if peek() == ",":
                pos += 1
    expect("[")
    if peek() == "]":
        return
    while True:
        yield value()
        if peek() == ",":
            pos += 1
        else:
            expect("]")
            return
