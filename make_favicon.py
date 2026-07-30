import zlib
import struct
import os

def create_png(width, height, draw_func):
    raw_data = bytearray()
    for y in range(height):
        raw_data.append(0)  # filter type 0 (None)
        for x in range(width):
            r, g, b, a = draw_func(x, y, width, height)
            raw_data.extend([r, g, b, a])
    
    compressed = zlib.compress(raw_data, 9)
    
    def make_chunk(chunk_type, data):
        length = struct.pack(">I", len(data))
        crc = struct.pack(">I", zlib.crc32(chunk_type + data) & 0xffffffff)
        return length + chunk_type + data + crc

    png_bytes = bytearray(b"\x89PNG\r\n\x1a\n")
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    png_bytes.extend(make_chunk(b"IHDR", ihdr_data))
    png_bytes.extend(make_chunk(b"IDAT", compressed))
    png_bytes.extend(make_chunk(b"IEND", b""))
    return bytes(png_bytes)

def draw_pixel(x, y, w, h):
    # Rounded corners radius ~ 14
    dx = max(0, max(14 - x, x - (w - 15)))
    dy = max(0, max(14 - y, y - (h - 15)))
    if dx * dx + dy * dy > 14 * 14:
        return (0, 0, 0, 0) # transparent
    
    # Border check (1.5 px border #2a2f3a)
    if x <= 1 or x >= w - 2 or y <= 1 or y >= h - 2:
        return (42, 47, 58, 255) # #2a2f3a
    
    # Draw › : chevron pointing right
    is_chevron = False
    for tx in range(-1, 2):
        for ty in range(-1, 2):
            px = x + tx
            py = y + ty
            if 16 <= px <= 28:
                if abs((py - 31) - (px - 28)) <= 1.5 and 24 <= py <= 31:
                    is_chevron = True
                if abs((py - 31) + (px - 28)) <= 1.5 and 31 <= py <= 38:
                    is_chevron = True

    # Draw _ : underscore line
    is_underscore = (32 <= x <= 46) and (37 <= y <= 41)

    if is_chevron or is_underscore:
        return (242, 169, 60, 255) # #f2a93c
    
    return (20, 23, 28, 255) # #14171c

png_data = create_png(64, 64, draw_pixel)

os.makedirs("static", exist_ok=True)
with open("static/favicon.png", "wb") as f:
    f.write(png_data)

ico_header = struct.pack("<HHH", 0, 1, 1)
ico_entry = struct.pack("<BBBBHHII", 64, 64, 0, 0, 1, 32, len(png_data), 6 + 16)
with open("static/favicon.ico", "wb") as f:
    f.write(ico_header + ico_entry + png_data)

with open("favicon.ico", "wb") as f:
    f.write(ico_header + ico_entry + png_data)

print("Favicon PNG and ICO generated successfully!")
