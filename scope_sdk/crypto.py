_SBOX = _INV = None

def _init_tables():
    global _SBOX, _INV
    if _SBOX: return
    exp = [0]*512; log = [0]*256
    p = 1
    for i in range(255):
        exp[i] = p; log[p] = i
        p ^= (p << 1) ^ (0x1B if p & 0x80 else 0); p &= 0xFF
    for i in range(255, 512): exp[i] = exp[i-255]
    sbox = [0]*256
    for a in range(1, 256):
        s = exp[255 - log[a]]
        r = s
        for _ in range(4):
            r = ((r << 1) | (r >> 7)) & 0xFF
            s ^= r
        sbox[a] = s ^ 0x63
    sbox[0] = 0x63
    inv = [0]*256
    for i, v in enumerate(sbox): inv[v] = i
    _SBOX, _INV = sbox, inv

def _xt(a):
    a <<= 1
    return (a ^ 0x1B) & 0xFF if a & 0x100 else a

def _expand(key):
    _init_tables()
    nk = len(key)//4; nr = nk + 6
    w = [list(key[4*i:4*i+4]) for i in range(nk)]
    rcon = 1
    for i in range(nk, 4*(nr+1)):
        t = list(w[i-1])
        if i % nk == 0:
            t = t[1:] + t[:1]; t = [_SBOX[b] for b in t]; t[0] ^= rcon; rcon = _xt(rcon)
        elif nk > 6 and i % nk == 4:
            t = [_SBOX[b] for b in t]
        w.append([w[i-nk][j] ^ t[j] for j in range(4)])
    return w, nr

def _enc_block(w, nr, blk):
    s = [[blk[r+4*c] for c in range(4)] for r in range(4)]
    def ark(rd):
        for c in range(4):
            for r in range(4): s[r][c] ^= w[rd*4+c][r]
    def sb():
        for c in range(4):
            for r in range(4): s[r][c] = _SBOX[s[r][c]]
        for r in range(1, 4): s[r] = s[r][r:] + s[r][:r]
    def mc():
        for c in range(4):
            a = [s[r][c] for r in range(4)]
            s[0][c] = _xt(a[0]) ^ (_xt(a[1])^a[1]) ^ a[2] ^ a[3]
            s[1][c] = a[0] ^ _xt(a[1]) ^ (_xt(a[2])^a[2]) ^ a[3]
            s[2][c] = a[0] ^ a[1] ^ _xt(a[2]) ^ (_xt(a[3])^a[3])
            s[3][c] = (_xt(a[0])^a[0]) ^ a[1] ^ a[2] ^ _xt(a[3])
    ark(0)
    for rd in range(1, nr):
        sb(); mc(); ark(rd)
    sb(); ark(nr)
    return bytes(s[r][c] for c in range(4) for r in range(4))

def _gmul(a, b):
    r = 0
    for _ in range(8):
        if b & 1: r ^= a
        a = ((a << 1) ^ 0x1B) & 0xFF if a & 0x80 else (a << 1)
        b >>= 1
    return r

def _dec_block(w, nr, blk):
    s = [[blk[r+4*c] for c in range(4)] for r in range(4)]
    def ark(rd):
        for c in range(4):
            for r in range(4): s[r][c] ^= w[rd*4+c][r]
    def isb():
        for c in range(4):
            for r in range(4): s[r][c] = _INV[s[r][c]]
        for r in range(1, 4): s[r] = s[r][-r:] + s[r][:-r]
    def imc():
        for c in range(4):
            a = [s[r][c] for r in range(4)]
            s[0][c] = _gmul(a[0],14) ^ _gmul(a[1],11) ^ _gmul(a[2],13) ^ _gmul(a[3],9)
            s[1][c] = _gmul(a[0],9) ^ _gmul(a[1],14) ^ _gmul(a[2],11) ^ _gmul(a[3],13)
            s[2][c] = _gmul(a[0],13) ^ _gmul(a[1],9) ^ _gmul(a[2],14) ^ _gmul(a[3],11)
            s[3][c] = _gmul(a[0],11) ^ _gmul(a[1],13) ^ _gmul(a[2],9) ^ _gmul(a[3],14)
    ark(nr)
    for rd in range(nr-1, 0, -1):
        isb(); ark(rd); imc()
    isb(); ark(0)
    return bytes(s[r][c] for c in range(4) for r in range(4))

def pad7(b, bs=16):
    n = bs - len(b) % bs
    return b + bytes([n])*n

def unpad7(b, bs=16):
    if not b or len(b) % bs or not 1 <= b[-1] <= bs:
        raise ValueError("bad PKCS7 padding")
    n = b[-1]
    if b[-n:] != bytes([n]) * n:
        raise ValueError("bad PKCS7 padding")
    return b[:-n]

def _ctr(k, iv, d, dec=False):
    out = bytearray(); ctr = int.from_bytes(iv, "big"); w, nr = _expand(k)
    for i in range(0, len(d), 16):
        ks = _enc_block(w, nr, ctr.to_bytes(16, "big"))
        chunk = d[i:i+16]
        out += bytes(a ^ b for a, b in zip(chunk, ks))
        ctr = (ctr + 1) % (1 << 128)
    return bytes(out)

def aes(key, iv, data, mode, dec=False):
    """data padded for block modes; raw for stream modes. Returns ciphertext."""
    if len(key) not in (16, 24, 32): raise ValueError("bad key len")
    w, nr = _expand(key)
    if mode == "ECB":
        f = _dec_block if dec else _enc_block
        return b"".join(f(w, nr, data[i:i+16]) for i in range(0, len(data), 16))
    if mode == "CBC":
        out = bytearray(); prev = iv
        blocks = [data[i:i+16] for i in range(0, len(data), 16)]
        for blk in blocks:
            if dec:
                decb = _dec_block(w, nr, blk)
                out += bytes(a ^ b for a, b in zip(decb, prev)); prev = blk
            else:
                x = bytes(a ^ b for a, b in zip(blk, prev)); prev = _enc_block(w, nr, x); out += prev
        return bytes(out)
    if mode in ("SIC", "SIC32"):
        return _ctr(key, iv, data, dec)
    if mode == "CFB128":
        out = bytearray(); prev = iv
        for blk in [data[i:i+16] for i in range(0, len(data), 16)]:
            ks = _enc_block(w, nr, prev)
            c = bytes(a ^ b for a, b in zip(blk, ks))
            if dec: out += c; prev = blk
            else: out += c; prev = c
        return bytes(out)
    if mode == "CFB8":
        out = bytearray(); reg = iv
        for byte in data:
            ks = _enc_block(w, nr, reg)
            c = byte ^ ks[0]
            out.append(c)
            reg = (reg + bytes([c if not dec else byte]))[-16:] if False else reg[1:] + bytes([c if not dec else byte])
        return bytes(out)
    if mode == "OFB":
        out = bytearray(); prev = iv
        for blk in [data[i:i+16] for i in range(0, len(data), 16)]:
            ks = _enc_block(w, nr, prev)
            out += bytes(a ^ b for a, b in zip(blk, ks)); prev = ks
        return bytes(out)
    if mode == "GCM":
        # GCM: CTR with H-derived tweak; simplified via pycryptodome if available
        from Crypto.Cipher import AES as _A
        c = _A.new(key, _A.MODE_GCM, nonce=iv)
        if dec: return c.decrypt_and_verify(data[:-16], data[-16:]) if len(data) > 16 else b""
        ct, tag = c.encrypt_and_digest(data); return ct + tag
    raise ValueError(f"unknown mode {mode}")


# ------------------------------------------------------------------ keys
# Source: SRMIST SCOPE 14.6.3 Dart AOT, still valid for 14.6.7 responses
# (verified 2026-12-03: POST {} -> 96 hex -> single AES decrypt below).
KEY_A = b"am_82Eh.8_dJ)aa/srsud9k6>?SN/m@1"
IV_A  = b"s<it<4PSLDharJ1>"
KEY_B = b"bkk5%OcK8^srar!r6RN1B7T@U8sKSud1"
IV_B  = b"sbgmK4321%aXSEU1"


def encrypt_single(plaintext: bytes, key: bytes = KEY_A, iv: bytes = IV_A) -> str:
    """Single-layer AES-256-CBC, returns UPPER hex (new-protocol shape)."""
    return aes(key, iv, pad7(plaintext), "CBC").hex().upper()


def decrypt_single(hextext: str, key: bytes = KEY_A, iv: bytes = IV_A) -> bytes:
    """Single-layer AES-256-CBC decrypt of a raw hex body."""
    return unpad7(aes(key, iv, bytes.fromhex(hextext.strip()), "CBC", dec=True))


def encrypt_double(inner: bytes) -> str:
    """Old SOAP envelope: hex(AES(kA, pad(hex(AES(kB, pad(plain))))))."""
    stage1 = aes(KEY_B, IV_B, pad7(inner), "CBC")
    stage2 = aes(KEY_A, IV_A, pad7(stage1.hex().encode()), "CBC")
    return stage2.hex().lower()


def decrypt_double(hextext: str) -> bytes:
    """Old SOAP response: reverse of encrypt_double."""
    p1 = unpad7(aes(KEY_A, IV_A, bytes.fromhex(hextext.strip()), "CBC", dec=True))
    return unpad7(aes(KEY_B, IV_B, bytes.fromhex(p1.decode("ascii")), "CBC", dec=True))


def selfcheck() -> None:
    # Verified live 2026-12-03: accessendpoint POST {} returns this body.
    wire = ("866F63C165E1880FFCA517D4B41D331B0717957FF58D28DE3B1106E37B04"
            "0586CFF7A49C63FFF5034CFC10C994C580FF")
    out = decrypt_single(wire)
    assert out == b"08F99AFAC62D553A10DE4F34DB0C0182", out
    # Old double scheme round-trip (known-good against 14.6.3 captures).
    assert decrypt_double(encrypt_double(b"<studentid>x</studentid>")) == b"<studentid>x</studentid>"
    # AES-256 known-answer vector (FIPS-197 / NIST SP800-38A CBC first block).
    k = bytes.fromhex("603deb1015ca71be2b73aef0857d77811f352c073b6108d72d9810a30914dff4")
    iv = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    ct = bytes.fromhex("f58c4c04d6e5f1ba779eabfb5f7bfbd6")
    pt = bytes.fromhex("6bc1bee22e409f96e93d7e117393172a")
    assert aes(k, iv, pt, "CBC") == ct
    print("crypto selfcheck OK")


if __name__ == "__main__":
    selfcheck()
