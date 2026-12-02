"""Match photos: what the server accepts and what it keeps. The browser shrinks the picture first
(app.js); the server still checks everything, because the browser is not to be trusted."""
MAX_BYTES = 1_500_000        # per picture, after the browser has shrunk it
MAX_PER_MATCH = 4
KEEP_MARKERS = {0xE0}        # APP0 (JFIF) stays; APP1-APP15 (EXIF with GPS position, camera...) and comments go


class Bad(ValueError):
    pass


def clean(data):
    """The same JPEG without metadata (location, camera, time), or Bad. Only baseline/progressive JPEG is accepted."""
    if len(data) > MAX_BYTES:
        raise Bad("That picture is too big (limit 1.5 MB).")
    if data[:3] != b"\xff\xd8\xff":
        raise Bad("Only JPEG pictures can be added.")
    out, i, n = bytearray(b"\xff\xd8"), 2, len(data)
    while i < n:
        if data[i] != 0xFF:
            raise Bad("That picture is damaged.")
        while i < n and data[i] == 0xFF:           # fill bytes
            i += 1
        if i >= n:
            break
        marker = data[i]
        i += 1
        if marker == 0xD9:                         # end of image
            out += b"\xff\xd9"
            return bytes(out)
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            out += bytes([0xFF, marker])
            continue
        if i + 2 > n:
            raise Bad("That picture is damaged.")
        size = int.from_bytes(data[i:i + 2], "big")
        if size < 2 or i + size > n:
            raise Bad("That picture is damaged.")
        segment = data[i - 2:i + size]
        if marker == 0xDA:                         # start of scan: the picture data follows to the end
            out += segment + data[i + size:]
            if not out.endswith(b"\xff\xd9"):
                raise Bad("That picture is damaged.")
            return bytes(out)
        if not (0xE1 <= marker <= 0xEF or marker == 0xFE):
            out += segment
        i += size
    raise Bad("That picture is damaged.")
