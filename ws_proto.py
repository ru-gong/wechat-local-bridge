"""Minimal WebSocket helpers (RFC 6455), stdlib only."""
import base64, hashlib, json, os, struct

WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

def accept_key(sec_key: str) -> str:
    return base64.b64encode(hashlib.sha1((sec_key + WS_MAGIC).encode()).digest()).decode()

def encode_frame(payload: bytes, opcode: int = 0x1, mask: bool = False) -> bytes:
    """Server-to-client frames must not be masked."""
    fin_op = 0x80 | (opcode & 0x0F)
    ln = len(payload)
    if ln < 126:
        header = bytes([fin_op, ln | (0x80 if mask else 0)])
    elif ln < 65536:
        header = bytes([fin_op, 126 | (0x80 if mask else 0)]) + struct.pack("!H", ln)
    else:
        header = bytes([fin_op, 127 | (0x80 if mask else 0)]) + struct.pack("!Q", ln)
    if mask:
        m = os.urandom(4)
        payload = bytes(b ^ m[i % 4] for i, b in enumerate(payload))
        return header + m + payload
    return header + payload

def encode_text(s: str) -> bytes:
    return encode_frame(s.encode("utf-8"), 0x1)

def encode_json(obj) -> bytes:
    return encode_text(json.dumps(obj, ensure_ascii=False))

def encode_pong(data: bytes = b"") -> bytes:
    return encode_frame(data, 0xA)

def encode_ping(data: bytes = b"") -> bytes:
    return encode_frame(data, 0x9)

def encode_close(code: int = 1000, reason: str = "") -> bytes:
    return encode_frame(struct.pack("!H", code) + reason.encode("utf-8"), 0x8)

def read_frame(rfile):
    """Read one WebSocket frame from a buffered reader. Returns (opcode, payload) or None on EOF."""
    hdr = rfile.read(2)
    if not hdr or len(hdr) < 2:
        return None
    b0, b1 = hdr[0], hdr[1]
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    ln = b1 & 0x7F
    if ln == 126:
        ext = rfile.read(2)
        if len(ext) < 2: return None
        ln = struct.unpack("!H", ext)[0]
    elif ln == 127:
        ext = rfile.read(8)
        if len(ext) < 8: return None
        ln = struct.unpack("!Q", ext)[0]
    mask = rfile.read(4) if masked else b""
    if masked and len(mask) < 4: return None
    data = rfile.read(ln) if ln else b""
    if len(data) < ln: return None
    if masked:
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    return opcode, data
