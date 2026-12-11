"""AES-CBC in pure Python for pdfminer when the compiled 'cryptography' package is absent (kit patch).

Only the part of the cryptography API pdfminer calls is provided:
    Cipher(algorithms.AES(key), modes.CBC(iv), backend=default_backend()).decryptor().update(data)
    Cipher(...).encryptor().update(data) + .finalize()
Like cryptography, update() returns whole 16-byte blocks and keeps a partial block for the next call.
Keys of 16, 24 or 32 bytes (AES-128/192/256). Written for the closed-network kit; checked against
cryptography in tests/test_portable_runtime_16d.py.
"""
from __future__ import annotations


def _xtime(a: int) -> int:
    a <<= 1
    return (a ^ 0x11B) & 0xFF if a & 0x100 else a


def _mul(a: int, b: int) -> int:
    out = 0
    while b:
        if b & 1:
            out ^= a
        a = _xtime(a)
        b >>= 1
    return out


def _tables():
    sbox, inv = [0] * 256, [0] * 256
    p = q = 1
    while True:  # walk the multiplicative group with generator 3, the inverse of p is q
        p = p ^ ((p << 1) & 0xFF) ^ (0x1B if p & 0x80 else 0)
        q ^= q << 1
        q ^= q << 2
        q ^= q << 4
        q &= 0xFF
        if q & 0x80:
            q ^= 0x09
        x = q ^ ((q << 1) | (q >> 7)) & 0xFF ^ ((q << 2) | (q >> 6)) & 0xFF ^ ((q << 3) | (q >> 5)) & 0xFF \
            ^ ((q << 4) | (q >> 4)) & 0xFF ^ 0x63
        sbox[p] = x & 0xFF
        inv[x & 0xFF] = p
        if p == 1:
            break
    sbox[0], inv[0x63] = 0x63, 0
    te = [[0] * 256 for _ in range(4)]
    td = [[0] * 256 for _ in range(4)]
    for i in range(256):
        s, si = sbox[i], inv[i]
        e = (_mul(s, 2) << 24) | (s << 16) | (s << 8) | _mul(s, 3)
        d = (_mul(si, 14) << 24) | (_mul(si, 9) << 16) | (_mul(si, 13) << 8) | _mul(si, 11)
        for k in range(4):
            te[k][i] = ((e >> (8 * k)) | (e << (32 - 8 * k))) & 0xFFFFFFFF
            td[k][i] = ((d >> (8 * k)) | (d << (32 - 8 * k))) & 0xFFFFFFFF
    return sbox, inv, te, td


_S, _SI, _TE, _TD = _tables()


def _expand(key: bytes):
    if len(key) not in (16, 24, 32):
        raise ValueError(f"Invalid key size ({len(key) * 8}) for AES.")
    nk = len(key) // 4
    rounds = nk + 6
    w = [int.from_bytes(key[4 * i:4 * i + 4], "big") for i in range(nk)]
    rcon = 1
    for i in range(nk, 4 * (rounds + 1)):
        t = w[i - 1]
        if i % nk == 0:
            t = ((t << 8) | (t >> 24)) & 0xFFFFFFFF
            t = (_S[t >> 24] << 24) | (_S[(t >> 16) & 255] << 16) | (_S[(t >> 8) & 255] << 8) | _S[t & 255]
            t ^= rcon << 24
            rcon = _xtime(rcon)
        elif nk > 6 and i % nk == 4:
            t = (_S[t >> 24] << 24) | (_S[(t >> 16) & 255] << 16) | (_S[(t >> 8) & 255] << 8) | _S[t & 255]
        w.append(w[i - nk] ^ t)
    enc = [w[4 * r:4 * r + 4] for r in range(rounds + 1)]
    td0, td1, td2, td3 = _TD
    dec = [enc[rounds]]
    for r in range(rounds - 1, 0, -1):
        dec.append([td0[_S[x >> 24]] ^ td1[_S[(x >> 16) & 255]] ^ td2[_S[(x >> 8) & 255]] ^ td3[_S[x & 255]]
                    for x in enc[r]])
    dec.append(enc[0])
    return rounds, enc, dec


def _encrypt_block(rounds, rk, block: bytes) -> bytes:
    te0, te1, te2, te3 = _TE
    s0, s1, s2, s3 = (int.from_bytes(block[i:i + 4], "big") ^ rk[0][i // 4] for i in (0, 4, 8, 12))
    for r in range(1, rounds):
        k = rk[r]
        s0, s1, s2, s3 = (
            te0[s0 >> 24] ^ te1[(s1 >> 16) & 255] ^ te2[(s2 >> 8) & 255] ^ te3[s3 & 255] ^ k[0],
            te0[s1 >> 24] ^ te1[(s2 >> 16) & 255] ^ te2[(s3 >> 8) & 255] ^ te3[s0 & 255] ^ k[1],
            te0[s2 >> 24] ^ te1[(s3 >> 16) & 255] ^ te2[(s0 >> 8) & 255] ^ te3[s1 & 255] ^ k[2],
            te0[s3 >> 24] ^ te1[(s0 >> 16) & 255] ^ te2[(s1 >> 8) & 255] ^ te3[s2 & 255] ^ k[3])
    k, S = rk[rounds], _S
    out = (
        ((S[s0 >> 24] << 24) | (S[(s1 >> 16) & 255] << 16) | (S[(s2 >> 8) & 255] << 8) | S[s3 & 255]) ^ k[0],
        ((S[s1 >> 24] << 24) | (S[(s2 >> 16) & 255] << 16) | (S[(s3 >> 8) & 255] << 8) | S[s0 & 255]) ^ k[1],
        ((S[s2 >> 24] << 24) | (S[(s3 >> 16) & 255] << 16) | (S[(s0 >> 8) & 255] << 8) | S[s1 & 255]) ^ k[2],
        ((S[s3 >> 24] << 24) | (S[(s0 >> 16) & 255] << 16) | (S[(s1 >> 8) & 255] << 8) | S[s2 & 255]) ^ k[3])
    return b"".join(x.to_bytes(4, "big") for x in out)


def _decrypt_block(rounds, rk, block: bytes) -> bytes:
    td0, td1, td2, td3 = _TD
    s0, s1, s2, s3 = (int.from_bytes(block[i:i + 4], "big") ^ rk[0][i // 4] for i in (0, 4, 8, 12))
    for r in range(1, rounds):
        k = rk[r]
        s0, s1, s2, s3 = (
            td0[s0 >> 24] ^ td1[(s3 >> 16) & 255] ^ td2[(s2 >> 8) & 255] ^ td3[s1 & 255] ^ k[0],
            td0[s1 >> 24] ^ td1[(s0 >> 16) & 255] ^ td2[(s3 >> 8) & 255] ^ td3[s2 & 255] ^ k[1],
            td0[s2 >> 24] ^ td1[(s1 >> 16) & 255] ^ td2[(s0 >> 8) & 255] ^ td3[s3 & 255] ^ k[2],
            td0[s3 >> 24] ^ td1[(s2 >> 16) & 255] ^ td2[(s1 >> 8) & 255] ^ td3[s0 & 255] ^ k[3])
    k, S = rk[rounds], _SI
    out = (
        ((S[s0 >> 24] << 24) | (S[(s3 >> 16) & 255] << 16) | (S[(s2 >> 8) & 255] << 8) | S[s1 & 255]) ^ k[0],
        ((S[s1 >> 24] << 24) | (S[(s0 >> 16) & 255] << 16) | (S[(s3 >> 8) & 255] << 8) | S[s2 & 255]) ^ k[1],
        ((S[s2 >> 24] << 24) | (S[(s1 >> 16) & 255] << 16) | (S[(s0 >> 8) & 255] << 8) | S[s3 & 255]) ^ k[2],
        ((S[s3 >> 24] << 24) | (S[(s2 >> 16) & 255] << 16) | (S[(s1 >> 8) & 255] << 8) | S[s0 & 255]) ^ k[3])
    return b"".join(x.to_bytes(4, "big") for x in out)


class _CBC:
    def __init__(self, key: bytes, iv: bytes, decrypt: bool):
        if len(iv) != 16:
            raise ValueError(f"Invalid IV size ({len(iv)}) for CBC.")
        self.rounds, enc, dec = _expand(bytes(key))
        self.keys = dec if decrypt else enc
        self.decrypt = decrypt
        self.previous = bytes(iv)
        self.pending = b""

    def update(self, data: bytes) -> bytes:
        data = self.pending + bytes(data)
        whole = len(data) - len(data) % 16
        self.pending = data[whole:]
        out = []
        prev = self.previous
        for i in range(0, whole, 16):
            block = data[i:i + 16]
            if self.decrypt:
                plain = _decrypt_block(self.rounds, self.keys, block)
                out.append(bytes(a ^ b for a, b in zip(plain, prev)))
                prev = block
            else:
                prev = _encrypt_block(self.rounds, self.keys, bytes(a ^ b for a, b in zip(block, prev)))
                out.append(prev)
        self.previous = prev
        return b"".join(out)

    def finalize(self) -> bytes:
        if self.pending:
            raise ValueError("The length of the provided data is not a multiple of the block length.")
        return b""


class _AES:
    def __init__(self, key: bytes):
        self.key = bytes(key)


class _Mode:
    def __init__(self, iv: bytes):
        self.initialization_vector = bytes(iv)


class algorithms:  # noqa: N801 - mirrors cryptography's module name
    AES = _AES


class modes:  # noqa: N801
    CBC = _Mode


class Cipher:
    def __init__(self, algorithm: _AES, mode: _Mode, backend=None):
        self.algorithm, self.mode = algorithm, mode

    def decryptor(self) -> _CBC:
        return _CBC(self.algorithm.key, self.mode.initialization_vector, True)

    def encryptor(self) -> _CBC:
        return _CBC(self.algorithm.key, self.mode.initialization_vector, False)


def default_backend():
    return None
