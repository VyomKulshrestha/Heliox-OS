var Er = Object.defineProperty;
var br = (t, e, n) => e in t ? Er(t, e, { enumerable: !0, configurable: !0, writable: !0, value: n }) : t[e] = n;
var A = (t, e, n) => br(t, typeof e != "symbol" ? e + "" : e, n);
/*! noble-ciphers - MIT License (c) 2023 Paul Miller (paulmillr.com) */
function Ue(t) {
  return t instanceof Uint8Array || ArrayBuffer.isView(t) && t.constructor.name === "Uint8Array" && "BYTES_PER_ELEMENT" in t && t.BYTES_PER_ELEMENT === 1;
}
const $e = (t) => t ? `"${t}" ` : "";
function qn(t, e = "") {
  if (typeof t != "number")
    throw new TypeError($e(e) + "expected number, got " + typeof t);
  if (!Number.isSafeInteger(t) || t < 0)
    throw new RangeError($e(e) + "expected integer >= 0, got " + t);
  return t;
}
function yt(t, e, n = "") {
  if (Ue(t) && (e === void 0 || t.length === e))
    return t;
  e !== void 0 && qn(e, "length");
  const o = Ue(t), r = e !== void 0 ? ` of length ${e}` : "", i = o ? `length=${t.length}` : `type=${typeof t}`, s = $e(n) + "expected Uint8Array" + r + ", got " + i;
  throw o ? new RangeError(s) : new TypeError(s);
}
function Br(...t) {
  for (let e = 0; e < t.length; e++)
    t[e].fill(0);
}
const Rr = new Uint8Array(new Uint32Array([287454020]).buffer)[0] === 68;
function st(t) {
  return t << 24 & 4278190080 | t << 8 & 16711680 | t >>> 8 & 65280 | t >>> 24 & 255;
}
function _r(t, e) {
  if (t = yt(t), e = yt(e), t.length !== e.length)
    return !1;
  let n = 0;
  for (let o = 0; o < t.length; o++)
    n |= t[o] ^ e[o];
  return n === 0;
}
function Un(t, e, n = 0) {
  for (let o = n; o < t.length; o++)
    if (Ue(t[o]))
      throw new TypeError(e ? "AAD expected as a single argument" : "AAD not supported");
}
function Or(t) {
  if (!t)
    return !0;
  const e = new Error("cannot encrypt() twice with same key + nonce");
  throw Object.defineProperty(e, "code", { value: "ERR_CIPHER_ENCRYPT_TWICE" }), e;
}
const Tr = /* @__NO_SIDE_EFFECTS__ */ (t, e) => {
  function n(o, ...r) {
    if (yt(o, void 0, "key"), t.nonceLength !== void 0) {
      const d = r[0];
      yt(d, t.varSizeNonce ? void 0 : t.nonceLength, "nonce"), r[0] = Ar(d);
    }
    const i = t.tagLength, s = t.nonceLength !== void 0 ? 1 : 0;
    t.withAAD || Un(r, !1, s), t.withAAD && r[s] !== void 0 && yt(r[s], void 0, "AAD");
    const f = e(o, ...r), a = (d, u) => {
      if (u !== void 0) {
        if (d !== 2)
          throw new TypeError("cipher output not supported");
        yt(u, void 0, "output");
      }
    };
    let l = !1;
    return {
      encrypt(d, u) {
        return l = Or(l), yt(d, void 0, "data"), a(f.encrypt.length, u), f.encrypt(d, u);
      },
      decrypt(d, u) {
        if (yt(d, void 0, "data"), i && d.length < i)
          throw new Error('"ciphertext" expected length >= tagLength=' + i);
        return a(f.decrypt.length, u), f.decrypt(d, u);
      }
    };
  }
  return Object.assign(n, t), n;
};
function Ar(t) {
  yt(t);
  const e = new Uint8Array(t.length);
  return e.set(t), e;
}
function $n(t = 32) {
  qn(t, "bytesLength");
  const e = typeof globalThis == "object" ? globalThis.crypto : null;
  if (typeof (e == null ? void 0 : e.getRandomValues) != "function")
    throw new Error("crypto.getRandomValues must be defined");
  if (t > 65536)
    throw new RangeError(`"bytesLength" expected <= 65536, got ${t}`);
  return e.getRandomValues(new Uint8Array(t));
}
const ye = 16, Ir = 512, vr = /* @__PURE__ */ (() => {
  const t = new Int32Array(256);
  for (let e = 0; e < 256; e++) {
    let n = 0;
    for (let o = 0; o < 8; o++)
      e & 1 << o && (n ^= 3774873600 >>> 7 - o);
    t[e] = n;
  }
  return t;
})(), nt = /* @__PURE__ */ new Int32Array(1024), rt = /* @__PURE__ */ new Int32Array(1024), ot = /* @__PURE__ */ new Int32Array(1024), it = /* @__PURE__ */ new Int32Array(1024), k = /* @__PURE__ */ new Int32Array(4), bt = /* @__PURE__ */ new Uint8Array(ye), Rt = (t, e) => t[e] << 24 | t[e + 1] << 16 | t[e + 2] << 8 | t[e + 3];
const he = (t, e, n) => {
  t[e] = n >>> 24, t[e + 1] = n >>> 16, t[e + 2] = n >>> 8, t[e + 3] = n;
};
function Sr(t, e, n, o, r, i, s, f, a, l) {
  const c = 1 << i;
  for (let d = 0; d < r; d++) {
    const u = d * c;
    t[u] = 0, e[u] = 0, n[u] = 0, o[u] = 0;
    for (let h = c >>> 1; h >= 1; h >>>= 1) {
      const p = u + h;
      t[p] = s, e[p] = f, n[p] = a, o[p] = l;
      const g = -(l & 1);
      l = l >>> 1 | a << 31, a = a >>> 1 | f << 31, f = f >>> 1 | s << 31, s = s >>> 1 ^ 3774873600 & g;
    }
    for (let h = 2; h < c; h <<= 1) {
      const p = u + h, g = t[p], w = e[p], I = n[p], R = o[p];
      for (let S = 1; S < h; S++) {
        const N = u + S, B = p + S;
        t[B] = g ^ t[N], e[B] = w ^ e[N], n[B] = I ^ n[N], o[B] = R ^ o[N];
      }
    }
  }
}
function je(t, e, n, o, r, i, s, f, a) {
  let l = 0, c = 0, d = 0, u = 0;
  for (let h = 3; h >= 0; h--) {
    let p = h === 3 ? a : h === 2 ? f : h === 1 ? s : i;
    if (r) {
      if (h < 3) {
        const S = u;
        u = d, d = c, c = l ^ S << 31 ^ S << 30 ^ S << 25, l = S ^ S >>> 1 ^ S >>> 2 ^ S >>> 7;
      }
      const g = p >>> 24, w = (p >>> 16 & 255) + 256, I = (p >>> 8 & 255) + 512, R = (p & 255) + 768;
      l ^= t[g] ^ t[w] ^ t[I] ^ t[R], c ^= e[g] ^ e[w] ^ e[I] ^ e[R], d ^= n[g] ^ n[w] ^ n[I] ^ n[R], u ^= o[g] ^ o[w] ^ o[I] ^ o[R];
    } else
      for (let g = 0; g < 4; g++) {
        const w = vr[u & 255];
        u = u >>> 8 | d << 24, d = d >>> 8 | c << 24, c = c >>> 8 | l << 24, l = l >>> 8 ^ w;
        const I = p >>> 4 & 15, R = (p & 15) + 16;
        l ^= t[I] ^ t[R], c ^= e[I] ^ e[R], d ^= n[I] ^ n[R], u ^= o[I] ^ o[R], p >>>= 8;
      }
  }
  k[0] = l, k[1] = c, k[2] = d, k[3] = u;
}
function en(t, e, n) {
  let o = k[0], r = k[1], i = k[2], s = k[3];
  for (let f = 0; f < e; f += 16) {
    let a = s >>> 24 ^ t[f + 12], l = ((s >>> 16 ^ t[f + 13]) & 255) + 256, c = ((s >>> 8 ^ t[f + 14]) & 255) + 512, d = ((s ^ t[f + 15]) & 255) + 768, u = nt[a] ^ nt[l] ^ nt[c] ^ nt[d], h = rt[a] ^ rt[l] ^ rt[c] ^ rt[d], p = ot[a] ^ ot[l] ^ ot[c] ^ ot[d], g = it[a] ^ it[l] ^ it[c] ^ it[d], w = g;
    g = p, p = h, h = u ^ w << 31 ^ w << 30 ^ w << 25, u = w ^ w >>> 1 ^ w >>> 2 ^ w >>> 7, a = i >>> 24 ^ t[f + 8], l = ((i >>> 16 ^ t[f + 9]) & 255) + 256, c = ((i >>> 8 ^ t[f + 10]) & 255) + 512, d = ((i ^ t[f + 11]) & 255) + 768, u ^= nt[a] ^ nt[l] ^ nt[c] ^ nt[d], h ^= rt[a] ^ rt[l] ^ rt[c] ^ rt[d], p ^= ot[a] ^ ot[l] ^ ot[c] ^ ot[d], g ^= it[a] ^ it[l] ^ it[c] ^ it[d], w = g, g = p, p = h, h = u ^ w << 31 ^ w << 30 ^ w << 25, u = w ^ w >>> 1 ^ w >>> 2 ^ w >>> 7, a = r >>> 24 ^ t[f + 4], l = ((r >>> 16 ^ t[f + 5]) & 255) + 256, c = ((r >>> 8 ^ t[f + 6]) & 255) + 512, d = ((r ^ t[f + 7]) & 255) + 768, u ^= nt[a] ^ nt[l] ^ nt[c] ^ nt[d], h ^= rt[a] ^ rt[l] ^ rt[c] ^ rt[d], p ^= ot[a] ^ ot[l] ^ ot[c] ^ ot[d], g ^= it[a] ^ it[l] ^ it[c] ^ it[d], w = g, g = p, p = h, h = u ^ w << 31 ^ w << 30 ^ w << 25, u = w ^ w >>> 1 ^ w >>> 2 ^ w >>> 7, a = o >>> 24 ^ t[f], l = ((o >>> 16 ^ t[f + 1]) & 255) + 256, c = ((o >>> 8 ^ t[f + 2]) & 255) + 512, d = ((o ^ t[f + 3]) & 255) + 768, o = u ^ nt[a] ^ nt[l] ^ nt[c] ^ nt[d], r = h ^ rt[a] ^ rt[l] ^ rt[c] ^ rt[d], i = p ^ ot[a] ^ ot[l] ^ ot[c] ^ ot[d], s = g ^ it[a] ^ it[l] ^ it[c] ^ it[d];
  }
  k[0] = o, k[1] = r, k[2] = i, k[3] = s;
}
function Lr(t, e, n, o, r) {
  k[0] = 0, k[1] = 0, k[2] = 0, k[3] = 0;
  const i = r > Ir;
  return Sr(nt, rt, ot, it, i ? 4 : 2, i ? 8 : 4, t, e, n, o), i ? 1024 : 32;
}
function kr() {
  k[0] = 0, k[1] = 0, k[2] = 0, k[3] = 0;
}
function Pt(t, e, n) {
  const o = e.length, r = o - o % ye;
  if (r > 0)
    if (t === 1024)
      en(e, r);
    else
      for (let i = 0; i < r; i += ye)
        je(nt, rt, ot, it, !1, k[0] ^ Rt(e, i), k[1] ^ Rt(e, i + 4), k[2] ^ Rt(e, i + 8), k[3] ^ Rt(e, i + 12));
  if (r < o) {
    bt.fill(0), bt.set(e.subarray(r));
    try {
      t === 1024 ? en(bt, ye, n) : n || je(nt, rt, ot, it, !1, k[0] ^ Rt(bt, 0), k[1] ^ Rt(bt, 4), k[2] ^ Rt(bt, 8), k[3] ^ Rt(bt, 12));
    } finally {
      bt.fill(0);
    }
  }
}
function jn(t, e, n, o, r) {
  je(nt, rt, ot, it, t === 1024, k[0] ^ e, k[1] ^ n, k[2] ^ o, k[3] ^ r);
}
function Cr() {
  return k;
}
function nn(t, e, n, o, r, i, s) {
  he(t, e, k[0] ^ n), he(t, e + 4, k[1] ^ o), he(t, e + 8, k[2] ^ r), he(t, e + 12, k[3] ^ i);
}
function rn(t) {
  k.fill(0), bt.fill(0), nt.fill(0, 0, t), rt.fill(0, 0, t), ot.fill(0, 0, t), it.fill(0, 0, t);
}
const Fe = 16, Nr = 283;
function qr(t) {
  if (![16, 24, 32].includes(t.length))
    throw new Error('"aes key" expected Uint8Array of length 16/24/32, got length=' + t.length);
}
function Me(t) {
  return t << 1 ^ Nr & -(t >> 7);
}
function on(t, e) {
  let n = 0;
  for (; e > 0; e >>= 1)
    n ^= t & -(e & 1), t = Me(t);
  return n;
}
const C = /* @__PURE__ */ (() => {
  const t = new Uint8Array(256);
  for (let n = 0, o = 1; n < 256; n++, o ^= Me(o))
    t[n] = o;
  const e = new Uint8Array(256);
  e[0] = 99;
  for (let n = 0; n < 255; n++) {
    let o = t[255 - n];
    o |= o << 8, e[t[n]] = (o ^ o >> 4 ^ o >> 5 ^ o >> 6 ^ o >> 7 ^ 99) & 255;
  }
  return Br(t), e;
})(), Ur = (t) => t << 24 | t >>> 8, $r = (t) => t << 8 | t >>> 24, Oe = (t) => {
  const e = new Int32Array(256);
  for (let n = 0; n < 256; n++) {
    const o = C[n];
    let r = on(o, 3) << 24 | o << 16 | o << 8 | on(o, 2);
    for (let i = 0; i < t; i++)
      r = $r(r);
    e[n] = r;
  }
  return e;
}, m = /* @__PURE__ */ Oe(0), E = /* @__PURE__ */ Oe(1), b = /* @__PURE__ */ Oe(2), y = /* @__PURE__ */ Oe(3), jr = /* @__PURE__ */ (() => {
  const t = new Uint8Array(16);
  for (let e = 0, n = 1; e < 16; e++, n = Me(n))
    t[e] = n;
  return t;
})(), x = /* @__PURE__ */ new Int32Array(60), v = /* @__PURE__ */ new Int32Array(4), Ft = /* @__PURE__ */ new Int32Array(1024), St = /* @__PURE__ */ new Uint8Array(Fe), ke = /* @__PURE__ */ new Uint8Array(Fe), Xt = (t, e) => t[e] | t[e + 1] << 8 | t[e + 2] << 16 | t[e + 3] << 24, Mt = (t, e, n) => {
  t[e] = n, t[e + 1] = n >>> 8, t[e + 2] = n >>> 16, t[e + 3] = n >>> 24;
}, sn = (t) => C[t & 255] | C[t >>> 8 & 255] << 8 | C[t >>> 16 & 255] << 16 | C[t >>> 24] << 24;
function fn(t, e) {
  yt(t, void 0, "aes key"), qr(t);
  const n = t.length, o = n >>> 2, r = n + 28;
  for (let i = 0, s = 0; i < o; i++, s += 4)
    e[i] = Xt(t, s);
  for (let i = o; i < r; i++) {
    let s = e[i - 1];
    i % o === 0 ? s = sn(Ur(s)) ^ jr[i / o - 1] : o > 6 && (i & 7) === 4 && (s = sn(s)), e[i] = e[i - o] ^ s;
  }
  return r;
}
function Ee(t, e, n, o, r) {
  const i = r - 4;
  t ^= x[0], e ^= x[1], n ^= x[2], o ^= x[3];
  let s = 0, f = 0, a = 0, l = 0;
  for (let c = 4; c < i - 4; c += 8)
    s = m[t & 255] ^ E[e >>> 8 & 255] ^ b[n >>> 16 & 255] ^ y[o >>> 24] ^ x[c], f = m[e & 255] ^ E[n >>> 8 & 255] ^ b[o >>> 16 & 255] ^ y[t >>> 24] ^ x[c + 1], a = m[n & 255] ^ E[o >>> 8 & 255] ^ b[t >>> 16 & 255] ^ y[e >>> 24] ^ x[c + 2], l = m[o & 255] ^ E[t >>> 8 & 255] ^ b[e >>> 16 & 255] ^ y[n >>> 24] ^ x[c + 3], t = m[s & 255] ^ E[f >>> 8 & 255] ^ b[a >>> 16 & 255] ^ y[l >>> 24] ^ x[c + 4], e = m[f & 255] ^ E[a >>> 8 & 255] ^ b[l >>> 16 & 255] ^ y[s >>> 24] ^ x[c + 5], n = m[a & 255] ^ E[l >>> 8 & 255] ^ b[s >>> 16 & 255] ^ y[f >>> 24] ^ x[c + 6], o = m[l & 255] ^ E[s >>> 8 & 255] ^ b[f >>> 16 & 255] ^ y[a >>> 24] ^ x[c + 7];
  s = m[t & 255] ^ E[e >>> 8 & 255] ^ b[n >>> 16 & 255] ^ y[o >>> 24] ^ x[i - 4], f = m[e & 255] ^ E[n >>> 8 & 255] ^ b[o >>> 16 & 255] ^ y[t >>> 24] ^ x[i - 3], a = m[n & 255] ^ E[o >>> 8 & 255] ^ b[t >>> 16 & 255] ^ y[e >>> 24] ^ x[i - 2], l = m[o & 255] ^ E[t >>> 8 & 255] ^ b[e >>> 16 & 255] ^ y[n >>> 24] ^ x[i - 1], v[0] = (C[s & 255] | C[f >>> 8 & 255] << 8 | C[a >>> 16 & 255] << 16 | C[l >>> 24] << 24) ^ x[i], v[1] = (C[f & 255] | C[a >>> 8 & 255] << 8 | C[l >>> 16 & 255] << 16 | C[s >>> 24] << 24) ^ x[i + 1], v[2] = (C[a & 255] | C[l >>> 8 & 255] << 8 | C[s >>> 16 & 255] << 16 | C[f >>> 24] << 24) ^ x[i + 2], v[3] = (C[l & 255] | C[s >>> 8 & 255] << 8 | C[f >>> 16 & 255] << 16 | C[a >>> 24] << 24) ^ x[i + 3];
}
function Hr(t, e, n, o, r, i, s, f, a, l, c, d, u) {
  const h = x[u], p = x[u + 1], g = x[u + 2], w = x[u + 3], I = x[u + 4], R = x[u + 5], S = x[u + 6], N = x[u + 7], B = x[u + 8], O = x[u + 9], _ = x[u + 10], Y = x[u + 11], J = x[u + 12], Q = x[u + 13], W = x[u + 14], G = x[u + 15], z = x[u + 16], L = x[u + 17], X = x[u + 18], T = x[u + 19], Z = x[u + 20], q = x[u + 21], et = x[u + 22], tt = x[u + 23], ct = x[u + 24], lt = x[u + 25], ht = x[u + 26], _t = x[u + 27], Ot = x[u + 28], Et = x[u + 29], $t = x[u + 30], ie = x[u + 31], jt = x[12], Ht = x[13], Dt = x[14], se = x[15], fe = x[16], Se = x[17], Le = x[18], ce = x[19], ae = x[20], le = x[21], ue = x[22], xr = x[23], wr = x[24], gr = x[25], yr = x[26], mr = x[27];
  for (; c < d; c += 4, i++) {
    const de = t ^ y[i ^ s];
    let D = e ^ m[de & 255], P = n ^ y[de >>> 24], F = o ^ b[de >>> 16 & 255], M = r ^ E[de >>> 8 & 255], U = 0, $ = 0, j = 0, H = 0;
    u > 12 && (U = m[D & 255] ^ E[P >>> 8 & 255] ^ b[F >>> 16 & 255] ^ y[M >>> 24] ^ jt, $ = m[P & 255] ^ E[F >>> 8 & 255] ^ b[M >>> 16 & 255] ^ y[D >>> 24] ^ Ht, j = m[F & 255] ^ E[M >>> 8 & 255] ^ b[D >>> 16 & 255] ^ y[P >>> 24] ^ Dt, H = m[M & 255] ^ E[D >>> 8 & 255] ^ b[P >>> 16 & 255] ^ y[F >>> 24] ^ se, D = m[U & 255] ^ E[$ >>> 8 & 255] ^ b[j >>> 16 & 255] ^ y[H >>> 24] ^ fe, P = m[$ & 255] ^ E[j >>> 8 & 255] ^ b[H >>> 16 & 255] ^ y[U >>> 24] ^ Se, F = m[j & 255] ^ E[H >>> 8 & 255] ^ b[U >>> 16 & 255] ^ y[$ >>> 24] ^ Le, M = m[H & 255] ^ E[U >>> 8 & 255] ^ b[$ >>> 16 & 255] ^ y[j >>> 24] ^ ce, u > 20 && (U = m[D & 255] ^ E[P >>> 8 & 255] ^ b[F >>> 16 & 255] ^ y[M >>> 24] ^ ae, $ = m[P & 255] ^ E[F >>> 8 & 255] ^ b[M >>> 16 & 255] ^ y[D >>> 24] ^ le, j = m[F & 255] ^ E[M >>> 8 & 255] ^ b[D >>> 16 & 255] ^ y[P >>> 24] ^ ue, H = m[M & 255] ^ E[D >>> 8 & 255] ^ b[P >>> 16 & 255] ^ y[F >>> 24] ^ xr, D = m[U & 255] ^ E[$ >>> 8 & 255] ^ b[j >>> 16 & 255] ^ y[H >>> 24] ^ wr, P = m[$ & 255] ^ E[j >>> 8 & 255] ^ b[H >>> 16 & 255] ^ y[U >>> 24] ^ gr, F = m[j & 255] ^ E[H >>> 8 & 255] ^ b[U >>> 16 & 255] ^ y[$ >>> 24] ^ yr, M = m[H & 255] ^ E[U >>> 8 & 255] ^ b[$ >>> 16 & 255] ^ y[j >>> 24] ^ mr)), U = m[D & 255] ^ E[P >>> 8 & 255] ^ b[F >>> 16 & 255] ^ y[M >>> 24] ^ h, $ = m[P & 255] ^ E[F >>> 8 & 255] ^ b[M >>> 16 & 255] ^ y[D >>> 24] ^ p, j = m[F & 255] ^ E[M >>> 8 & 255] ^ b[D >>> 16 & 255] ^ y[P >>> 24] ^ g, H = m[M & 255] ^ E[D >>> 8 & 255] ^ b[P >>> 16 & 255] ^ y[F >>> 24] ^ w, D = m[U & 255] ^ E[$ >>> 8 & 255] ^ b[j >>> 16 & 255] ^ y[H >>> 24] ^ I, P = m[$ & 255] ^ E[j >>> 8 & 255] ^ b[H >>> 16 & 255] ^ y[U >>> 24] ^ R, F = m[j & 255] ^ E[H >>> 8 & 255] ^ b[U >>> 16 & 255] ^ y[$ >>> 24] ^ S, M = m[H & 255] ^ E[U >>> 8 & 255] ^ b[$ >>> 16 & 255] ^ y[j >>> 24] ^ N, U = m[D & 255] ^ E[P >>> 8 & 255] ^ b[F >>> 16 & 255] ^ y[M >>> 24] ^ B, $ = m[P & 255] ^ E[F >>> 8 & 255] ^ b[M >>> 16 & 255] ^ y[D >>> 24] ^ O, j = m[F & 255] ^ E[M >>> 8 & 255] ^ b[D >>> 16 & 255] ^ y[P >>> 24] ^ _, H = m[M & 255] ^ E[D >>> 8 & 255] ^ b[P >>> 16 & 255] ^ y[F >>> 24] ^ Y, D = m[U & 255] ^ E[$ >>> 8 & 255] ^ b[j >>> 16 & 255] ^ y[H >>> 24] ^ J, P = m[$ & 255] ^ E[j >>> 8 & 255] ^ b[H >>> 16 & 255] ^ y[U >>> 24] ^ Q, F = m[j & 255] ^ E[H >>> 8 & 255] ^ b[U >>> 16 & 255] ^ y[$ >>> 24] ^ W, M = m[H & 255] ^ E[U >>> 8 & 255] ^ b[$ >>> 16 & 255] ^ y[j >>> 24] ^ G, U = m[D & 255] ^ E[P >>> 8 & 255] ^ b[F >>> 16 & 255] ^ y[M >>> 24] ^ z, $ = m[P & 255] ^ E[F >>> 8 & 255] ^ b[M >>> 16 & 255] ^ y[D >>> 24] ^ L, j = m[F & 255] ^ E[M >>> 8 & 255] ^ b[D >>> 16 & 255] ^ y[P >>> 24] ^ X, H = m[M & 255] ^ E[D >>> 8 & 255] ^ b[P >>> 16 & 255] ^ y[F >>> 24] ^ T, D = m[U & 255] ^ E[$ >>> 8 & 255] ^ b[j >>> 16 & 255] ^ y[H >>> 24] ^ Z, P = m[$ & 255] ^ E[j >>> 8 & 255] ^ b[H >>> 16 & 255] ^ y[U >>> 24] ^ q, F = m[j & 255] ^ E[H >>> 8 & 255] ^ b[U >>> 16 & 255] ^ y[$ >>> 24] ^ et, M = m[H & 255] ^ E[U >>> 8 & 255] ^ b[$ >>> 16 & 255] ^ y[j >>> 24] ^ tt, U = m[D & 255] ^ E[P >>> 8 & 255] ^ b[F >>> 16 & 255] ^ y[M >>> 24] ^ ct, $ = m[P & 255] ^ E[F >>> 8 & 255] ^ b[M >>> 16 & 255] ^ y[D >>> 24] ^ lt, j = m[F & 255] ^ E[M >>> 8 & 255] ^ b[D >>> 16 & 255] ^ y[P >>> 24] ^ ht, H = m[M & 255] ^ E[D >>> 8 & 255] ^ b[P >>> 16 & 255] ^ y[F >>> 24] ^ _t, l[c] = a[c] ^ (C[U & 255] | C[$ >>> 8 & 255] << 8 | C[j >>> 16 & 255] << 16 | C[H >>> 24] << 24) ^ Ot, l[c + 1] = a[c + 1] ^ (C[$ & 255] | C[j >>> 8 & 255] << 8 | C[H >>> 16 & 255] << 16 | C[U >>> 24] << 24) ^ Et, l[c + 2] = a[c + 2] ^ (C[j & 255] | C[H >>> 8 & 255] << 8 | C[U >>> 16 & 255] << 16 | C[$ >>> 24] << 24) ^ $t, l[c + 3] = a[c + 3] ^ (C[H & 255] | C[U >>> 8 & 255] << 8 | C[$ >>> 16 & 255] << 16 | C[j >>> 24] << 24) ^ ie;
  }
}
function cn(t, e, n, o, r, i, s, f, a, l) {
  let c = st(s) >>> 0;
  if (l <= 8) {
    for (let L = 0; L < l; L += 4)
      s = st(c), Ee(o, r, i, s, t), a[L] = f[L] ^ v[0], a[L + 1] = f[L + 1] ^ v[1], a[L + 2] = f[L + 2] ^ v[2], a[L + 3] = f[L + 3] ^ v[3], c = c + 1 >>> 0;
    s = st(c), v[0] = o, v[1] = r, v[2] = i, v[3] = s;
    return;
  }
  const d = x[0], u = x[1], h = x[2], p = x[3], g = x[4], w = x[5], I = x[6], R = x[7], S = x[8], N = x[9], B = x[10], O = x[11], _ = t - 32, Y = p >>> 24;
  let J, Q, W, G;
  {
    const L = o ^ d, X = r ^ u, T = i ^ h;
    J = m[L & 255] ^ E[X >>> 8 & 255] ^ b[T >>> 16 & 255] ^ g, Q = m[X & 255] ^ E[T >>> 8 & 255] ^ y[L >>> 24] ^ w, W = m[T & 255] ^ b[L >>> 16 & 255] ^ y[X >>> 24] ^ I, G = E[L >>> 8 & 255] ^ b[X >>> 16 & 255] ^ y[T >>> 24] ^ R;
  }
  let z = 0;
  for (; z < l; ) {
    const L = c & 255, X = 256 - L << 2, T = z + X < l ? z + X : l;
    let Z, q, et;
    {
      const Et = st(c) ^ p;
      Z = Q ^ b[Et >>> 16 & 255], q = W ^ E[Et >>> 8 & 255], et = G ^ m[Et & 255];
    }
    const tt = E[Z >>> 8 & 255] ^ b[q >>> 16 & 255] ^ y[et >>> 24] ^ S, ct = m[Z & 255] ^ E[q >>> 8 & 255] ^ b[et >>> 16 & 255] ^ N, lt = m[q & 255] ^ E[et >>> 8 & 255] ^ y[Z >>> 24] ^ B, ht = m[et & 255] ^ b[Z >>> 16 & 255] ^ y[q >>> 24] ^ O;
    Hr(J, tt, ct, lt, ht, L, Y, e, f, a, z, T, _);
    const _t = T - z >>> 2;
    c = c + _t >>> 0, z = T;
  }
  s = st(c), v[0] = o, v[1] = r, v[2] = i, v[3] = s;
}
const an = 1073741824;
function ln(t, e, n, o, r, i, s, f, a) {
  const l = f.length, c = l - l % Fe;
  if (c > 0)
    if (Rr && ((f.byteOffset | a.byteOffset) & 3) === 0) {
      let d = 0;
      for (; d < c; ) {
        const u = c - d > an ? an : c - d, h = u >>> 2, p = new Int32Array(f.buffer, f.byteOffset + d, h), g = new Int32Array(a.buffer, a.byteOffset + d, h);
        cn(t, e, n, o, r, i, s, p, g, h), o = v[0], r = v[1], i = v[2], s = v[3], d += u;
      }
    } else
      try {
        let d = 0;
        for (; d < c; ) {
          const u = c - d > 4096 ? 4096 : c - d, h = u >>> 2;
          for (let p = 0, g = d; p < h; p++, g += 4)
            Ft[p] = Xt(f, g);
          cn(t, e, n, o, r, i, s, Ft, Ft, h), o = v[0], r = v[1], i = v[2], s = v[3];
          for (let p = 0, g = d; p < h; p++, g += 4)
            Mt(a, g, Ft[p]);
          d += u;
        }
      } finally {
        Ft.fill(0);
      }
  if (c < l) {
    Ee(o, r, i, s, t);
    try {
      Mt(St, 0, v[0]), Mt(St, 4, v[1]), Mt(St, 8, v[2]), Mt(St, 12, v[3]);
      for (let d = c, u = 0; d < l; d++, u++)
        a[d] = f[d] ^ St[u];
    } finally {
      St.fill(0);
    }
  }
  v[0] = o, v[1] = r, v[2] = i, v[3] = s;
}
function un(t, e, n, o) {
  const r = e * 8, i = n * 8, s = Math.floor(r / 4294967296) | 0, f = r | 0, a = Math.floor(i / 4294967296) | 0, l = i | 0;
  jn(t, s, f, a, l);
}
const Te = /* @__PURE__ */ Tr({ blockSize: 16, nonceLength: 12, tagLength: 16, withAAD: !0, varSizeNonce: !0 }, function(e, n, o, ...r) {
  if (Un(r, !0), n.length < 8)
    throw new Error("aes/gcm: invalid nonce length");
  const i = 16, s = n.length === 12;
  function f(a, l) {
    const c = o ? o.length : 0;
    Ee(0, 0, 0, 0, a);
    const d = s ? l + c : l + c + n.length, u = Lr(st(v[0]), st(v[1]), st(v[2]), st(v[3]), d);
    let h, p, g, w;
    if (s)
      h = Xt(n, 0), p = Xt(n, 4), g = Xt(n, 8), w = 16777216;
    else {
      Pt(u, n, !1);
      const O = n.length * 8;
      jn(u, 0, 0, Math.floor(O / 4294967296) | 0, O | 0);
      const _ = Cr();
      h = st(_[0]), p = st(_[1]), g = st(_[2]), w = st(_[3]), kr();
    }
    Ee(h, p, g, w, a);
    const I = st(v[0]), R = st(v[1]), S = st(v[2]), N = st(v[3]), B = st(st(w) + 1 >>> 0);
    return { wipeLen: u, aadLen: c, j0: h, j1: p, j2: g, c3: B, tm0: I, tm1: R, tm2: S, tm3: N };
  }
  return {
    encrypt(a) {
      const l = a.length;
      let c = 0;
      try {
        const d = fn(e, x), u = new Uint8Array(l + i), h = f(d, l);
        c = h.wipeLen;
        const p = u.subarray(0, l);
        return ln(d, !1, !0, h.j0, h.j1, h.j2, h.c3, a, p), o && h.aadLen && Pt(c, o, !1), l && Pt(c, p, !1), un(c, h.aadLen, l, !1), nn(u, l, h.tm0, h.tm1, h.tm2, h.tm3, !1), u;
      } finally {
        x.fill(0), v.fill(0), c && rn(c);
      }
    },
    decrypt(a) {
      const l = a.subarray(0, -i), c = a.subarray(-i), d = l.length;
      let u = 0;
      try {
        const h = fn(e, x), p = f(h, d);
        if (u = p.wipeLen, o && p.aadLen && Pt(u, o, !1), d && Pt(u, l, !1), un(u, p.aadLen, d, !1), nn(ke, 0, p.tm0, p.tm1, p.tm2, p.tm3, !1), !_r(ke, c))
          throw new Error("aes-gcm: invalid tag");
        const g = new Uint8Array(d);
        return ln(h, !1, !0, p.j0, p.j1, p.j2, p.c3, l, g), g;
      } finally {
        x.fill(0), v.fill(0), ke.fill(0), u && rn(u);
      }
    }
  };
}), Dr = (t) => t / 2 ** 32 | 0, Pr = (t) => t >>> 0;
function Fr(t, e, n, o) {
  const r = Dr(n), i = Pr(n);
  t.setUint32(e, o ? i : r, o), t.setUint32(e + 4, o ? r : i, o);
}
function He(t) {
  return t instanceof Uint8Array || ArrayBuffer.isView(t) && t.constructor.name === "Uint8Array" && "BYTES_PER_ELEMENT" in t && t.BYTES_PER_ELEMENT === 1;
}
const Jt = (t) => t ? `"${t}" ` : "";
function xt(t, e = "") {
  if (typeof t != "number")
    throw new TypeError(Jt(e) + "expected number, got " + typeof t);
  if (!Number.isSafeInteger(t) || t < 0)
    throw new RangeError(Jt(e) + "expected integer >= 0, got " + t);
  return t;
}
function Ze(t, e = "outputLen") {
  if (xt(t, e), t >= 2 ** 29)
    throw new RangeError(Jt(e) + "expected fewer than 2^29 bytes");
  return t;
}
function Mr(t, e = "") {
  if (typeof t != "boolean")
    throw new TypeError(Jt(e) + "expected boolean, got type=" + typeof t);
  return t;
}
function Bt(t, e, n = "") {
  if (He(t) && (e === void 0 || t.length === e))
    return t;
  e !== void 0 && xt(e, "length");
  const o = He(t), r = e !== void 0 ? ` of length ${e}` : "", i = o ? `length=${t.length}` : `type=${typeof t}`, s = Jt(n) + "expected Uint8Array" + r + ", got " + i;
  throw o ? new RangeError(s) : new TypeError(s);
}
function ze(t) {
  if (typeof t != "function" || typeof t.create != "function")
    throw new TypeError("expected hash wrapped by utils.createHasher");
  if (Object.prototype.hasOwnProperty.call(t, "tupleMode") && t.tupleMode)
    throw new TypeError("expected a byte-stream hash");
  if (xt(t.outputLen), xt(t.blockLen), t.outputLen < 1 || t.blockLen < 1)
    throw new Error("hash blockLen / outputLen must be >= 1");
}
function Vt(t, e = !0) {
  if (e !== !0 && e !== !1)
    throw new TypeError('"checkFinished" expected boolean, got type=' + typeof e);
  if (t.destroyed)
    throw new Error("hash was destroyed");
  if (e && t.finished)
    throw new Error("digest() was already called");
}
function Hn(t, e) {
  Bt(t, void 0, "output");
  const n = e.outputLen;
  if (!(t.length >= n))
    throw new RangeError('"output" expected length >= ' + n);
}
function At(...t) {
  for (let e = 0; e < t.length; e++)
    t[e].fill(0);
}
function dn(t) {
  return new DataView(t.buffer, t.byteOffset, t.byteLength);
}
const Dn = /* @ts-ignore */ typeof Uint8Array.from([]).toHex == "function" && typeof Uint8Array.fromHex == "function", Zr = /* @__PURE__ */ Array.from({ length: 256 }, (t, e) => e.toString(16).padStart(2, "0"));
function Ae(t) {
  if (Bt(t), Dn)
    return t.toHex();
  const e = [];
  let n = "";
  for (const o of t)
    e.push(Zr[o]), e.length === 4096 && (n += e.join(""), e.length = 0);
  return n + e.join("");
}
function hn(t) {
  return t >= 48 && t <= 57 ? t - 48 : t >= 65 && t <= 70 ? t - 55 : t >= 97 && t <= 102 ? t - 87 : void 0;
}
function Pn(t) {
  if (typeof t != "string")
    throw new TypeError("hex string expected, got " + typeof t);
  if (Dn)
    try {
      return Uint8Array.fromHex(t);
    } catch (r) {
      throw r instanceof SyntaxError ? new RangeError(r.message) : r;
    }
  const e = t.length, n = e / 2;
  if (e % 2)
    throw new RangeError("hex string expected, got unpadded hex of length " + e);
  const o = new Uint8Array(n);
  for (let r = 0, i = 0; r < n; r++, i += 2) {
    const s = hn(t.charCodeAt(i)), f = hn(t.charCodeAt(i + 1));
    if (s === void 0 || f === void 0) {
      const a = t[i] + t[i + 1];
      throw new RangeError('hex string expected, got non-hex character "' + a + '" at index ' + i);
    }
    o[r] = s * 16 + f;
  }
  return o;
}
function pn(...t) {
  let e = 0;
  for (let o = 0; o < t.length; o++) {
    const r = t[o];
    Bt(r), e += r.length;
  }
  const n = new Uint8Array(e);
  for (let o = 0, r = 0; o < t.length; o++) {
    const i = t[o];
    n.set(i, r), r += i.length;
  }
  return n;
}
function zr(t, e) {
  try {
    return Ze(t.outputLen), t.update(e).digest();
  } catch (n) {
    throw t.destroy(), n;
  }
}
function Yr(t) {
  let e;
  try {
    return e = new Uint8Array(Ze(t.outputLen)), t.digestInto(e), e;
  } catch (n) {
    throw e && At(e), t.destroy(), n;
  }
}
function Xr(t, e, n, o = !1) {
  const r = Uint8Array.prototype, i = Object.getPrototypeOf, s = ArrayBuffer.isView, f = Object.prototype.hasOwnProperty, a = Object.getOwnPropertyDescriptor(i(r), Symbol.toStringTag).get;
  return Object.freeze(Object.assign((c, d) => (
    // These intrinsic checks cannot invoke input-controlled code: Proxies fail isView before
    // getPrototypeOf, while subclasses, Buffer, cross-realm views, and forged metadata stay on the
    // stateful path. Passing all checks guarantees a plain Uint8Array, so abytes(msg) is skipped.
    o && d !== void 0 || !s(c) || i(c) !== r || a.call(c) !== "Uint8Array" || f.call(c, "length") || f.call(c, "buffer") || f.call(c, "byteOffset") || f.call(c, "byteLength") || c.length > e ? t(c, d) : n(c, c.length)
  ), t));
}
function Vr(t, e, n) {
  const o = e(void 0);
  return t.outputLen = o.outputLen, t.blockLen = o.blockLen, t.canXOF = o.canXOF, t.create = (r) => e(r), n && Object.assign(t, n), Object.freeze(t);
}
function Kr(t, e) {
  return Vr((o, r) => {
    const i = t(r);
    try {
      return i.update(o).digest();
    } catch (s) {
      throw i.destroy(), s;
    }
  }, t, e);
}
function Wr(t = 32) {
  xt(t, "bytesLength");
  const e = typeof globalThis == "object" ? globalThis.crypto : null;
  if (typeof (e == null ? void 0 : e.getRandomValues) != "function")
    throw new Error("crypto.getRandomValues must be defined");
  if (t > 65536)
    throw new RangeError(`"bytesLength" expected <= 65536, got ${t}`);
  return e.getRandomValues(new Uint8Array(t));
}
const Gr = (t) => ({
  // Current NIST hashAlgs suffixes used here fit in one DER subidentifier octet.
  // Larger suffix values would need base-128 OID encoding and a different length byte.
  oid: Uint8Array.from([6, 9, 96, 134, 72, 1, 101, 3, 4, 2, t])
});
class Jr {
  constructor(e, n, o, r) {
    A(this, "blockLen");
    A(this, "outputLen");
    A(this, "canXOF", !1);
    A(this, "padOffset");
    A(this, "isLE");
    // For partial updates less than block size
    A(this, "buffer");
    A(this, "view");
    A(this, "finished", !1);
    A(this, "length", 0);
    A(this, "pos", 0);
    A(this, "destroyed", !1);
    xt(e, "blockLen"), xt(n, "outputLen"), xt(o, "padOffset"), Mr(r, "isLE"), this.blockLen = e, this.outputLen = n, this.padOffset = o, this.isLE = r, this.buffer = new Uint8Array(e), this.view = dn(this.buffer);
  }
  update(e) {
    Vt(this), Bt(e);
    const { view: n, buffer: o, blockLen: r } = this, i = e.length;
    let s = !1;
    for (let f = 0; f < i; ) {
      const a = Math.min(r - this.pos, i - f);
      if (a === r) {
        if (i - f < 2 * r && e.byteLength - f >= r) {
          o.set(i === r ? e : e.subarray(f, f + r)), this.process(n, 0), o.fill(0), f += r, s = !0;
          continue;
        }
        const l = dn(e);
        for (; r <= i - f; f += r)
          this.process(l, f);
        s = !0;
        continue;
      }
      o.set(f === 0 && a === i ? e : e.subarray(f, f + a), this.pos), this.pos += a, f += a, this.pos === r && (this.process(n, 0), this.pos = 0, s = !0);
    }
    return this.length += e.length, s && this.roundClean(), this;
  }
  digestInto(e) {
    Vt(this), Hn(e, this), this.finished = !0;
    const { buffer: n, view: o, blockLen: r, isLE: i } = this;
    let { pos: s } = this;
    n[s++] = 128, n.fill(0, s), this.padOffset > r - s && (this.process(o, 0), n.fill(0)), Fr(o, r - 8, this.length * 8, i), this.process(o, 0), this.roundClean();
    const f = this.outputLen, a = f / 4, l = this.get();
    if (f % 4 || a > l.length)
      throw new Error("invalid outputLen");
    for (let c = 0, d = 0; c < a; c++, d += 4) {
      const u = l[c];
      i ? (e[d] = u, e[d + 1] = u >>> 8, e[d + 2] = u >>> 16, e[d + 3] = u >>> 24) : (e[d] = u >>> 24, e[d + 1] = u >>> 16, e[d + 2] = u >>> 8, e[d + 3] = u);
    }
  }
  digest() {
    const { buffer: e, outputLen: n } = this;
    this.digestInto(e);
    const o = e.slice(0, n);
    return this.destroy(), o;
  }
  _cloneIntoMeta(e) {
    const { buffer: n, length: o, finished: r, destroyed: i, pos: s } = this;
    return e.destroyed = i, e.finished = r, e.length = o, e.pos = s, s && e.buffer.set(n), e;
  }
  clone() {
    return this._cloneInto();
  }
}
function Fn(t, e, n) {
  let o = 0;
  for (let r = 2, i = 0; i < t.length; r++) {
    let s = 2;
    for (; r % s; )
      s++;
    if (s === r) {
      const f = e(r) % 1 * 4294967296 | 0;
      t[i++] = f, o = (o << 5) - o + f | 0;
    }
  }
  if (o !== n)
    throw new Error("invalid SHA2 constants");
  return t;
}
const Mn = /* @__PURE__ */ Fn(
  /* @__PURE__ */ new Uint32Array(8),
  Math.sqrt,
  -1516613119
), xn = /* @__PURE__ */ Fn(
  /* @__PURE__ */ new Int32Array(64),
  Math.cbrt,
  -366505483
), me = /* @__PURE__ */ new Int32Array(/* @__PURE__ */ new ArrayBuffer(64));
let Ce = !1;
function Qr(t, e, n) {
  t[e] = n >>> 24, t[e + 1] = n >>> 16, t[e + 2] = n >>> 8, t[e + 3] = n;
}
const to = /* @__PURE__ */ new Int32Array(8);
function Zn(t, e) {
  let n = t[0], o = t[1], r = t[2], i = t[3], s = t[4], f = t[5], a = t[6], l = t[7], c = 0, d = 0;
  for (let u = 0; u < 64; u += 2) {
    const h = u & 15;
    let p = e[h];
    if (u >= 16) {
      const I = e[h + 1 & 15], R = e[h + 14 & 15];
      p = (p + ((I >>> 7 | I << 25) ^ (I >>> 18 | I << 14) ^ I >>> 3) | 0) + (e[h + 9 & 15] + ((R >>> 17 | R << 15) ^ (R >>> 19 | R << 13) ^ R >>> 10) | 0) | 0, e[h] = p;
    }
    c = ((l + xn[u] | 0) + p | 0) + (a ^ s & (f ^ a)) | 0, c = c + ((s >>> 6 | s << 26) ^ (s >>> 11 | s << 21) ^ (s >>> 25 | s << 7)) | 0, d = ((n >>> 2 | n << 30) ^ (n >>> 13 | n << 19) ^ (n >>> 22 | n << 10)) + (n & o ^ r & (n ^ o)) | 0, l = a, a = f, f = s, s = i + c | 0, i = r, r = o, o = n, n = c + d | 0;
    const g = u + 1 & 15;
    let w = e[g];
    if (u >= 16) {
      const I = e[g + 1 & 15], R = e[g + 14 & 15];
      w = (w + ((I >>> 7 | I << 25) ^ (I >>> 18 | I << 14) ^ I >>> 3) | 0) + (e[g + 9 & 15] + ((R >>> 17 | R << 15) ^ (R >>> 19 | R << 13) ^ R >>> 10) | 0) | 0, e[g] = w;
    }
    c = ((l + xn[u + 1] | 0) + w | 0) + (a ^ s & (f ^ a)) | 0, c = c + ((s >>> 6 | s << 26) ^ (s >>> 11 | s << 21) ^ (s >>> 25 | s << 7)) | 0, d = ((n >>> 2 | n << 30) ^ (n >>> 13 | n << 19) ^ (n >>> 22 | n << 10)) + (n & o ^ r & (n ^ o)) | 0, l = a, a = f, f = s, s = i + c | 0, i = r, r = o, o = n, n = c + d | 0;
  }
  t[0] = n + t[0] | 0, t[1] = o + t[1] | 0, t[2] = r + t[2] | 0, t[3] = i + t[3] | 0, t[4] = s + t[4] | 0, t[5] = f + t[5] | 0, t[6] = a + t[6] | 0, t[7] = l + t[7] | 0;
}
function eo(t, e, n, o, r, i) {
  i.set(n);
  for (let f = 0; ; f += 64) {
    const a = Math.min(64, Math.max(0, e - f));
    let l = 0;
    for (; l + 4 <= a; l += 4) {
      const h = f + l;
      r[l >>> 2] = t[h] << 24 | t[h + 1] << 16 | t[h + 2] << 8 | t[h + 3];
    }
    for (let h = l >>> 2; h < 16; h++)
      r[h] = 0;
    let c = 0, d = 24;
    for (; l < a; l++, d -= 8)
      c |= t[f + l] << d;
    e >= f && a < 64 && (r[l >>> 2] = c | 128 << d);
    const u = e - f < 56;
    if (u && (r[15] = e * 8), Zn(i, r), u)
      break;
  }
  const s = new Uint8Array(o);
  for (let f = 0; f < o; f += 4)
    Qr(s, f, i[f >>> 2]);
  return s;
}
function no(t, e, n, o) {
  const r = !Ce, i = r ? me : new Int32Array(16), s = r ? to : new Int32Array(8);
  r && (Ce = !0);
  try {
    return eo(t, e, n, o, i, s);
  } finally {
    for (let f = 0; f < 16; f++)
      i[f] = 0;
    for (let f = 0; f < 8; f++)
      s[f] = 0;
    r && (Ce = !1);
  }
}
function ro(t, e) {
  const n = t.outputLen;
  return Xr(t, 119, (o, r) => no(o, r, e, n));
}
class oo extends Jr {
  constructor(n, o) {
    super(64, n, 8, !1);
    // Chaining value in one Int32Array(8), updated in place by the shared sha256Compress().
    A(this, "S");
    const r = new Int32Array(8);
    r.set(o), this.S = r;
  }
  get() {
    return this.S;
  }
  _cloneInto(n) {
    return (n || (n = new this.constructor())).S.set(this.S), this._cloneIntoMeta(n);
  }
  process(n, o) {
    for (let r = 0; r < 16; r++, o += 4)
      me[r] = n.getInt32(o, !1);
    Zn(this.S, me);
  }
  roundClean() {
    for (let n = 0; n < 16; n++)
      me[n] = 0;
  }
  destroy() {
    this.destroyed = !0, this.buffer.fill(0);
    for (let n = 0; n < 8; n++)
      this.S[n] = 0;
  }
}
class io extends oo {
  constructor() {
    super(32, Mn);
  }
}
const Kt = /* @__PURE__ */ ro(
  /* @__PURE__ */ Kr(() => new io(), /* @__PURE__ */ Gr(1)),
  Mn
);
/*! noble-curves - MIT License (c) 2022 Paul Miller (paulmillr.com) */
function zn(t, e, n = () => {
}) {
  if (!Array.isArray(t))
    throw new TypeError(`"${e}" expected array, got type=${typeof t}`);
  for (let o = 0; o < t.length; o++)
    n(t[o], `${e}[${o}]`);
  return t;
}
const Lt = (t, e, n) => Bt(t, e, n), Ie = xt;
function kt(t, e = "object") {
  if (t === null || typeof t != "object" || Array.isArray(t) || ArrayBuffer.isView(t) || Object.prototype.toString.call(t) !== "[object Object]")
    throw new TypeError(e === "object" ? "expected valid options object" : `"${e}" expected object, got type=${typeof t}`);
  return t;
}
const wn = (t, e) => Object.prototype.hasOwnProperty.call(t, e);
function ut(t, e) {
  const n = t;
  if (wn(n, e))
    return t[e];
  if (e in n) {
    for (let o = Object.getPrototypeOf(n); o !== null; o = Object.getPrototypeOf(o))
      if (wn(o, e)) {
        if (o === Object.prototype)
          return;
        throw new TypeError(`param "${String(e)}" is invalid: expected own property`);
      }
  }
}
function Wt(t, e) {
  if (typeof t != "function")
    throw new TypeError(`"${e}" is invalid: expected function, got ${typeof t}`);
  return t;
}
const so = Ae, fo = (t) => Pn(t), Yn = He, Xn = (t) => Wr(t), be = /* @__PURE__ */ BigInt(0), gn = /* @__PURE__ */ BigInt(1), co = (t) => t ? `"${t}" ` : "";
function Nt(t, e = "") {
  if (typeof t != "boolean")
    throw new TypeError(co(e) + "expected boolean, got type=" + typeof t);
  return t;
}
function ao(t) {
  if (typeof t == "bigint") {
    if (!vt(t))
      throw new RangeError("positive bigint expected, got " + t);
  } else
    Ie(t);
  return t;
}
function yn(t, e = "") {
  if (typeof t != "number") {
    const n = e && `"${e}" `;
    throw new TypeError(n + "expected number, got type=" + typeof t);
  }
  if (!Number.isSafeInteger(t)) {
    const n = e && `"${e}" `;
    throw new RangeError(n + "expected safe integer, got " + t);
  }
}
function Vn(t) {
  if (typeof t != "string")
    throw new TypeError("hex string expected, got " + typeof t);
  return t === "" ? be : BigInt("0x" + t);
}
function Kn(t) {
  return Vn(Ae(t));
}
function Be(t) {
  return Vn(Ae(Qt(Bt(t)).reverse()));
}
function Wn(t, e) {
  if (xt(e), e === 0)
    throw new Error("zero output length is invalid");
  t = ao(t);
  const n = e * 2, o = t.toString(16);
  if (o.length > n)
    throw new RangeError("number is too large");
  return Pn(o.padStart(n, "0"));
}
function Gn(t, e) {
  return Wn(t, e).reverse();
}
function Qt(t) {
  return Uint8Array.from(Lt(t));
}
function vt(t) {
  return typeof t == "bigint" && be <= t;
}
function Jn(t, e, n) {
  return vt(t) && vt(e) && vt(n) && e <= t && t < n;
}
function Gt(t, e, n, o) {
  if (!Jn(e, n, o))
    throw new RangeError("expected valid " + t + ": " + n + " <= n < " + o + ", got " + e);
}
function lo(t) {
  if (t < be)
    throw new Error("expected non-negative bigint, got " + t);
  return t === be ? 0 : t.toString(2).length;
}
const uo = (t) => (Ie(t, "n"), (gn << BigInt(t)) - gn);
function te(t, e = {}, n = {}, o = "object") {
  kt(t, o), kt(e, "fields"), kt(n, "optFields");
  function r(s, f, a) {
    const l = o === "object" ? `param "${String(s)}"` : `"${o}.${String(s)}"`;
    let c;
    if (!a && f === "function")
      c = t[s];
    else
      try {
        c = ut(t, s);
      } catch {
        throw new TypeError(`${l} is invalid: expected own property`);
      }
    if (a && c === void 0)
      return;
    const d = typeof c;
    if (d !== f || c === null)
      throw new TypeError(`${l} is invalid: expected ${f}, got ${d}`);
  }
  const i = (s, f) => Object.entries(s).forEach(([a, l]) => r(a, l, f));
  i(e, !1), i(n, !0);
}
/*! noble-curves - MIT License (c) 2022 Paul Miller (paulmillr.com) */
const ft = /* @__PURE__ */ BigInt(0), K = /* @__PURE__ */ BigInt(1), It = /* @__PURE__ */ BigInt(2), Qn = /* @__PURE__ */ BigInt(3), Ye = /* @__PURE__ */ BigInt(4), tr = /* @__PURE__ */ BigInt(5), ho = /* @__PURE__ */ BigInt(7), er = /* @__PURE__ */ BigInt(8), po = /* @__PURE__ */ BigInt(9), xo = /* @__PURE__ */ BigInt(15), nr = /* @__PURE__ */ BigInt(16), wo = /* @__PURE__ */ BigInt("0x10000000000000000");
function V(t, e) {
  if (e <= ft)
    throw new Error("mod: expected positive modulus, got " + e);
  const n = t % e;
  return n >= ft ? n : e + n;
}
function go(t, e, n) {
  if (n <= K)
    throw new Error("pow: expected modulus > 1, got " + n);
  if (typeof e != "bigint")
    throw new TypeError("invalid exponent: expected bigint, got " + typeof e);
  if (e < ft)
    throw new Error("invalid exponent, negatives unsupported");
  if (e === ft)
    return K;
  if (e === K)
    return t;
  let o = t % n;
  if (o < ft && (o += n), e < wo) {
    let f = K;
    for (; e > ft; )
      e & K && (f = f * o % n), o = o * o % n, e >>= K;
    return f;
  }
  const r = [];
  for (; e > ft; )
    r.push(Number(e & xo)), e >>= Ye;
  const i = new Array(16);
  i[0] = K, i[1] = o;
  for (let f = 2; f < 16; f++)
    i[f] = i[f - 1] * o % n;
  let s = i[r[r.length - 1]];
  for (let f = r.length - 2; f >= 0; f--) {
    s = s * s % n, s = s * s % n, s = s * s % n, s = s * s % n;
    const a = r[f];
    a !== 0 && (s = s * i[a] % n);
  }
  return s;
}
function wt(t, e, n) {
  if (n <= K)
    throw new Error("pow2: expected modulus > 1, got " + n);
  if (e < ft)
    throw new Error("pow2: expected non-negative exponent, got " + e);
  let o = t;
  for (; e-- > ft; )
    o *= o, o %= n;
  return o;
}
function mn(t, e) {
  if (t === ft)
    throw new Error("invert: expected non-zero number");
  if (e <= K)
    throw new Error("invert: expected modulus > 1, got " + e);
  let n = V(t, e), o = e, r = ft, i = K;
  for (; n !== ft; ) {
    const f = o / n, a = o - n * f, l = r - i * f;
    o = n, n = a, r = i, i = l;
  }
  if (o !== K)
    throw new Error("invert: does not exist");
  return V(r, e);
}
function Xe(t, e, n) {
  const o = t;
  if (!o.eql(o.sqr(e), n))
    throw new Error("Cannot find square root");
}
function Ve(t, e) {
  if ((t & K) === ft)
    throw new Error(e + ": expected odd modulus, got " + t);
}
function rr(t, e) {
  const n = t, o = (n.ORDER + K) / Ye, r = n.pow(e, o);
  return Xe(n, r, e), r;
}
function yo(t, e) {
  const n = t, o = (n.ORDER - tr) / er, r = n.mul(e, It), i = n.pow(r, o), s = n.mul(e, i), f = n.mul(n.mul(s, It), i), a = n.mul(s, n.sub(f, n.ONE));
  return Xe(n, a, e), a;
}
function mo(t) {
  const e = Ke(t), n = or(t), o = n(e, e.neg(e.ONE)), r = n(e, o), i = n(e, e.neg(o)), s = (t + ho) / nr;
  return ((f, a) => {
    const l = f;
    let c = l.pow(a, s), d = l.mul(c, o);
    const u = l.mul(c, r), h = l.mul(c, i), p = l.eql(l.sqr(d), a), g = l.eql(l.sqr(u), a);
    c = l.cmov(c, d, p), d = l.cmov(h, u, g);
    const w = l.eql(l.sqr(d), a), I = l.cmov(c, d, w);
    return Xe(l, I, a), I;
  });
}
function or(t) {
  if (t < Qn)
    throw new Error("sqrt is not defined for small field");
  Ve(t, "tonelliShanks");
  let e = t - K, n = 0;
  for (; e % It === ft; )
    e /= It, n++;
  let o = It;
  const r = Ke(t);
  for (; Re(r, o) === 1; )
    if (o++ > 1e3)
      throw new Error("Cannot find square root: probably non-prime P");
  if (n === 1)
    return rr;
  let i = r.pow(o, e);
  const s = (e + K) / It;
  return function(a, l) {
    const c = a;
    if (c.is0(l))
      return l;
    if (Re(c, l) !== 1)
      throw new Error("Cannot find square root");
    let d = n, u = c.mul(c.ONE, i), h = c.pow(l, e), p = c.pow(l, s);
    for (; !c.eql(h, c.ONE); ) {
      if (c.is0(h))
        throw new Error("Cannot find square root: probably non-prime P");
      let g = 1, w = c.sqr(h);
      for (; !c.eql(w, c.ONE); )
        if (g++, w = c.sqr(w), g === d)
          throw new Error("Cannot find square root");
      const I = K << BigInt(d - g - 1), R = c.pow(u, I);
      d = g, u = c.sqr(R), h = c.mul(h, u), p = c.mul(p, R);
    }
    return p;
  };
}
function Eo(t) {
  return Ve(t, "Fp.sqrt"), t % Ye === Qn ? rr : t % er === tr ? yo : t % nr === po ? mo(t) : or(t);
}
const bo = (t, e) => (V(t, e) & K) === K, Bo = [
  "create",
  "isValid",
  "is0",
  "neg",
  "inv",
  "sqrt",
  "sqr",
  "eql",
  "add",
  "sub",
  "mul",
  "pow",
  "div",
  "addN",
  "subN",
  "mulN",
  "sqrN"
];
function ee(t) {
  if (kt(t, "field"), typeof t.ORDER != "bigint")
    throw new TypeError('param "ORDER" is invalid: expected bigint, got ' + typeof t.ORDER);
  yn(t.BYTES, "BYTES"), yn(t.BITS, "BITS");
  for (const e of Bo)
    Wt(t[e], "field." + e);
  if (t.BYTES < 1 || t.BITS < 1)
    throw new Error("invalid field: expected BYTES/BITS > 0");
  if (t.ORDER <= K)
    throw new Error("invalid field: expected ORDER > 1, got " + t.ORDER);
  return t;
}
function ir(t, e, n = !1) {
  ee(t), zn(e, "nums"), Nt(n, "passZero");
  const o = t, r = new Array(e.length).fill(n ? o.ZERO : void 0), i = e.reduce((f, a, l) => o.is0(a) ? f : (r[l] = f, o.mul(f, a)), o.ONE), s = o.inv(i);
  return e.reduceRight((f, a, l) => o.is0(a) ? f : (r[l] = o.mul(f, r[l]), o.mul(f, a)), s), r;
}
function Re(t, e) {
  ee(t);
  const n = t;
  Ve(n.ORDER, "FpLegendre");
  const o = (n.ORDER - K) / It, r = n.pow(e, o), i = n.eql(r, n.ONE), s = n.eql(r, n.ZERO), f = n.eql(r, n.neg(n.ONE));
  if (!i && !s && !f)
    throw new Error("invalid Legendre symbol result");
  return i ? 1 : s ? 0 : -1;
}
function Ro(t, e) {
  if (e !== void 0 && Ie(e), t <= ft)
    throw new Error("invalid n length: expected positive n, got " + t);
  if (e !== void 0 && e < 1)
    throw new Error("invalid n length: expected positive bit length, got " + e);
  const n = lo(t);
  if (e !== void 0 && e < n)
    throw new Error(`invalid n length: expected nBitLength (${e}) >= bitLen(n) (${n})`);
  const o = e !== void 0 ? e : n, r = Math.ceil(o / 8);
  return { nBitLength: o, nByteLength: r };
}
const En = /* @__PURE__ */ new WeakMap();
class bn {
  constructor(e, n = {}) {
    A(this, "ORDER");
    A(this, "BITS");
    A(this, "BYTES");
    A(this, "isLE");
    A(this, "ZERO", ft);
    A(this, "ONE", K);
    A(this, "_lengths");
    A(this, "_mod");
    if (e <= K)
      throw new Error("invalid field: expected ORDER > 1, got " + e);
    let o;
    this.isLE = !1, te(n, {}, {
      BITS: "number",
      sqrt: "function",
      isLE: "boolean",
      allowedLengths: "object",
      modFromBytes: "boolean"
    });
    const r = ut(n, "BITS"), i = ut(n, "sqrt"), s = ut(n, "isLE"), f = ut(n, "allowedLengths"), a = ut(n, "modFromBytes");
    typeof r == "number" && (o = r), typeof i == "function" && Object.defineProperty(this, "sqrt", { value: i, enumerable: !0 }), typeof s == "boolean" && (this.isLE = s), f && (this._lengths = Object.freeze(f.slice())), typeof a == "boolean" && (this._mod = a);
    const { nBitLength: l, nByteLength: c } = Ro(e, o);
    if (c > 2048)
      throw new Error("invalid field: expected ORDER of <= 2048 bytes");
    this.ORDER = e, this.BITS = l, this.BYTES = c, Object.freeze(this);
  }
  create(e) {
    return V(e, this.ORDER);
  }
  isValid(e) {
    if (typeof e != "bigint")
      throw new TypeError("invalid field element: expected bigint, got " + typeof e);
    return ft <= e && e < this.ORDER;
  }
  is0(e) {
    return e === ft;
  }
  // is valid and invertible
  isValidNot0(e) {
    return !this.is0(e) && this.isValid(e);
  }
  isOdd(e) {
    return (e & K) === K;
  }
  neg(e) {
    return V(-e, this.ORDER);
  }
  eql(e, n) {
    return e === n;
  }
  sqr(e) {
    return V(e * e, this.ORDER);
  }
  add(e, n) {
    return V(e + n, this.ORDER);
  }
  sub(e, n) {
    return V(e - n, this.ORDER);
  }
  mul(e, n) {
    return V(e * n, this.ORDER);
  }
  pow(e, n) {
    return go(e, n, this.ORDER);
  }
  div(e, n) {
    return V(e * mn(n, this.ORDER), this.ORDER);
  }
  // Same as above, but doesn't normalize
  sqrN(e) {
    return e * e;
  }
  addN(e, n) {
    return e + n;
  }
  subN(e, n) {
    return e - n;
  }
  mulN(e, n) {
    return e * n;
  }
  inv(e) {
    return mn(e, this.ORDER);
  }
  sqrt(e) {
    let n = En.get(this);
    return n || En.set(this, n = Eo(this.ORDER)), n(this, e);
  }
  toBytes(e) {
    return this.isLE ? Gn(e, this.BYTES) : Wn(e, this.BYTES);
  }
  fromBytes(e, n = !1) {
    Lt(e), Nt(n, "skipValidation");
    const { _lengths: o, BYTES: r, isLE: i, ORDER: s, _mod: f } = this;
    if (o) {
      if (e.length < 1 || !o.includes(e.length) || e.length > r)
        throw new Error("Field.fromBytes: expected " + o + " bytes, got " + e.length);
      const l = new Uint8Array(r);
      l.set(e, i ? 0 : l.length - e.length), e = l;
    }
    if (e.length !== r)
      throw new Error("Field.fromBytes: expected " + r + " bytes, got " + e.length);
    let a = i ? Be(e) : Kn(e);
    if (f && (a = V(a, s)), !n && !this.isValid(a))
      throw new Error("invalid field element: outside of range 0..ORDER");
    return a;
  }
  // TODO: we don't need it here, move out to separate fn
  invertBatch(e) {
    return ir(this, e, !0);
  }
  // We can't move this out because Fp6, Fp12 implement it
  // and it's unclear what to return in there.
  cmov(e, n, o) {
    return Nt(o, "condition"), o ? n : e;
  }
}
function Ke(t, e = {}) {
  return Object.freeze(bn.prototype), new bn(t, e);
}
/*! noble-curves - MIT License (c) 2022 Paul Miller (paulmillr.com) */
const We = /* @__PURE__ */ BigInt(0), ne = /* @__PURE__ */ BigInt(1), _o = /* @__PURE__ */ BigInt(4), Ne = 16, Bn = 128, Oo = 5, Rn = 2 ** 31;
function Ge(t) {
  const e = t;
  if (typeof e != "function")
    throw new TypeError('"Point" expected constructor, got type=' + typeof t);
  Wt(e.fromAffine, "Point.fromAffine"), Wt(e.fromBytes, "Point.fromBytes"), Wt(e.fromHex, "Point.fromHex"), kt(e.BASE, "Point.BASE"), kt(e.ZERO, "Point.ZERO"), ee(e.Fp), ee(e.Fn);
}
function To(t, e) {
  Ge(t), sr(e, t);
  const n = ir(t.Fp, e.map((o) => o.Z));
  return e.map((o, r) => t.fromAffine(o.toAffine(n[r])));
}
function Ao(t, e, n = 1) {
  if (Ie(t, "windowSize"), t < n || t > e)
    throw new RangeError("invalid window size, expected [" + n + ".." + e + "], got W=" + t);
}
function Io(t, e) {
  const n = t * (4 * e + 128);
  if (n > Rn)
    throw new RangeError("invalid window size: table would need ~" + Math.ceil(n / 2 ** 20) + " MiB, max " + Rn / 2 ** 20 + " MiB");
}
function vo(t, e) {
  if (t !== void 0) {
    Wt(t, "randomBytes");
    try {
      const n = t(e);
      if (!Yn(n) || n.length !== e)
        return;
    } catch {
      return;
    }
    return t;
  }
}
function sr(t, e) {
  zn(t, "points"), t.forEach((n, o) => {
    if (!(n instanceof e))
      throw new Error("invalid point at index " + o);
  });
}
function So(t, e, n) {
  if (!Array.isArray(t))
    throw new Error("array of scalars expected");
  t.forEach((o, r) => {
    if (!(n === void 0 ? e.isValid(o) : vt(o) && o < n))
      throw new Error("invalid scalar at index " + r);
  });
}
const fr = /* @__PURE__ */ new WeakMap();
function qe(t) {
  return fr.get(t) || 1;
}
function Lo(t, e) {
  const n = t.double(), o = [t];
  for (let r = 1; r < e; r++)
    o.push(o[r - 1].add(n));
  return o;
}
function ko(t, e) {
  const n = 2 ** e, o = n / 2, r = BigInt(n - 1), i = [];
  for (; t > We; ) {
    let s = 0;
    t & ne && (s = Number(t & r), s >= o && (s -= n), t -= BigInt(s)), i.push(s), t >>= ne;
  }
  return i;
}
function Co(t, e, n) {
  const o = 2 ** e, r = o / 2, i = BigInt(o - 1), s = BigInt(e), f = [];
  for (let a = 0; a < n; a++) {
    let l = Number(t & i);
    t >>= s, l > r && (l -= o, t += ne), f.push(l);
  }
  if (t !== We)
    throw new Error("invalid wnaf");
  return f;
}
function No(t, e, n) {
  let o = 0;
  for (const i of n)
    o = Math.max(o, i.length);
  let r = t;
  for (let i = o - 1; i >= 0; i--) {
    i !== o - 1 && (r = r.double());
    for (let s = 0; s < n.length; s++) {
      const f = n[s][i];
      if (f) {
        const a = e[s][Math.abs(f) - 1 >> 1];
        r = r.add(f < 0 ? a.negate() : a);
      }
    }
  }
  return r;
}
class qo {
  // Parametrized with a given Point class (not individual point)
  constructor(e, n) {
    A(this, "Point");
    A(this, "BASE");
    A(this, "ZERO");
    A(this, "randomBytes");
    A(this, "wnafPrecomputes", /* @__PURE__ */ new WeakMap());
    A(this, "baseCanBeBlinded");
    A(this, "bits");
    Ge(e), this.randomBytes = vo(n, Ne), this.Point = e, this.BASE = e.BASE, this.ZERO = e.ZERO, this.bits = e.Fn.BITS;
  }
  /**
   * Creates a signed fixed-window wNAF precomputation table: for every window w, the
   * multiples `[1..2^(W−1)]⋅2^(w⋅W)⋅P`, flattened. All doublings are baked into the table,
   * so cached multiplication is additions-only. `windows = ceil(bits/W) + 1`: the extra
   * window absorbs the final carry of signed-digit recoding.
   * For a 256-bit curve and W=6, the table is 44⋅32 = 1408 points.
   * @param point - Point instance
   * @param W - window size
   * @param bits - scalar bitlength the table must cover
   */
  buildWnafTable(e, n, o) {
    const r = Math.ceil(o / n) + 1, i = 2 ** (n - 1), s = [];
    let f = e;
    for (let a = 0; a < r; a++) {
      let l = f;
      for (let c = 0; c < i; c++)
        s.push(l), l = l.add(f);
      f = s[s.length - 1].double();
    }
    return { W: n, bits: o, windows: r, comp: s };
  }
  /**
   * Implements ec multiplication using precomputed signed fixed-window wNAF tables.
   * Constant-time: fixed window count with one table addition per window — zero digits feed
   * the fake accumulator — and no doublings; the lookup scans the whole window slice.
   * Scalar bounds are validated by the public entry points ({@link ScalarMultiplier.mulCT},
   * {@link ScalarMultiplier.mulCTBlinded}, {@link ScalarMultiplier.mulUnsafe});
   * signedWindowDigits throws if `n` exceeds the table.
   * @returns real and fake (for const-time) points
   */
  wnafCachedCT(e, n) {
    const { W: o, windows: r, comp: i } = e, s = 2 ** (o - 1), f = Co(n, o, r);
    let a = this.ZERO, l = this.BASE;
    for (let c = 0; c < r; c++) {
      const d = f[c], u = c * s, h = Math.abs(d) - 1;
      let p = i[u];
      for (let w = 1; w < s; w++)
        p = w === h ? i[u + w] : p;
      const g = p.negate();
      d === 0 ? l = l.add(i[u]) : a = a.add(d < 0 ? g : p);
    }
    return { p: a, f: l };
  }
  // Cache key is point identity plus (W, bits); at most two entries exist per point (public-width
  // `Fn.BITS` and blinded `Fn.BITS + BLIND_BITS`). Callers must not reuse the same point with
  // incompatible `transform(...)` layouts and expect a separate cache entry.
  getWnafPrecomputes(e, n, o, r) {
    let i = this.wnafPrecomputes.get(n), s = i == null ? void 0 : i.find((f) => f.W === e && f.bits === o);
    return s || (s = this.buildWnafTable(n, e, o), typeof r == "function" && (s = { ...s, comp: r(s.comp) }), i || (i = [], this.wnafPrecomputes.set(n, i)), i.push(s)), s;
  }
  assertPoint(e) {
    if (!(e instanceof this.Point))
      throw new TypeError('"point" expected Point instance, got type=' + typeof e);
  }
  // Shared prologue of the constant-time entry points. Rejects scalar 0: in key/signature-style
  // callers a zero scalar means broken upstream plumbing, and concrete Points already reject it.
  // Uses inRange instead of Fn.isValidNot0: validateField() only certifies the arithmetic subset.
  validateMulInput(e, n) {
    if (this.assertPoint(e), !Jn(n, ne, this.Point.Fn.ORDER))
      throw new Error("invalid scalar");
  }
  // Constant-time dispatch shared by mulCT / mulCTBlinded. Un-precomputed points (W===1, e.g.
  // ECDH peer keys) skip building a throwaway cached table in favor of a small fixed-window
  // multiply. `n` must be < 2^bits.
  runCT(e, n, o, r) {
    const i = qe(e);
    return i === 1 ? this.fixedWindowCT(e, n, o) : this.wnafCachedCT(this.getWnafPrecomputes(i, e, o, r), n);
  }
  mulCT(e, n, o) {
    return this.validateMulInput(e, n), this.runCT(e, n, this.bits, o);
  }
  mulCTBlinded(e, n, o) {
    if (this.validateMulInput(e, n), this.randomBytes === void 0)
      throw new Error("randomBytes is required for scalar blinding");
    const r = this.Point.Fn.BITS + Bn, i = this.randomBytes(Ne);
    if (!Yn(i) || i.length !== Ne)
      throw new Error("randomBytes returned invalid byte array");
    i[0] = i[0] & 63 | 128;
    const s = n + Kn(i) * this.Point.Fn.ORDER;
    return this.runCT(e, s, r, o);
  }
  /**
   * Constant-time multiplication `n*point` for an un-precomputed point, via a small fixed window.
   * A cached wNAF table only pays off when reused; a flat 2^FW_WINDOW table (`size-1` adds) is
   * far cheaper to build for a single use. The point-operation sequence is independent of `n`:
   * build the table, then per window exactly FW_WINDOW doublings, a data-oblivious scan over
   * every table entry, and one addition (adds the identity when the window digit is 0 — never
   * skipped).
   *
   * `n` must be `< 2^bits`. Assumes complete addition (adding the identity costs the same as any
   * add), which holds for the Weierstrass/Edwards point types used here. The table is left in
   * projective form (no normalizeZ): normalizing this small a table costs more than the
   * mixed-add savings it would buy for a single multiply.
   * @returns real point `p`; `f` duplicates it only to match {@link wnafCachedCT}'s return shape
   * (this path needs no fake accumulator — its op-count is already scalar-independent).
   */
  fixedWindowCT(e, n, o) {
    const r = Oo, i = 1 << r, s = uo(r), f = new Array(i);
    f[0] = this.ZERO;
    for (let c = 1; c < i; c++)
      f[c] = f[c - 1].add(e);
    const a = Math.ceil(o / r);
    let l = this.ZERO;
    for (let c = a - 1; c >= 0; c--) {
      if (c !== a - 1)
        for (let h = 0; h < r; h++)
          l = l.double();
      const d = Number(n >> BigInt(c * r) & s);
      let u = f[0];
      for (let h = 1; h < i; h++)
        u = h === d ? f[h] : u;
      l = l.add(u);
    }
    return { p: l, f: l };
  }
  shouldBlind(e, n) {
    return this.randomBytes === void 0 ? !1 : n === ne ? !0 : e !== this.BASE ? !1 : (this.baseCanBeBlinded === void 0 && (this.baseCanBeBlinded = this.mulUnsafe(this.BASE, this.Point.Fn.ORDER).is0()), this.baseCanBeBlinded);
  }
  mulSecret(e, n, o, r) {
    return this.shouldBlind(e, o) ? this.mulCTBlinded(e, n, r) : this.mulCT(e, n, r);
  }
  mulUnsafe(e, n, o) {
    if (this.assertPoint(e), !vt(n))
      throw new Error("invalid scalar");
    const r = qe(e);
    if (r === 1 || n >= this.Point.Fn.ORDER)
      return Uo(this.Point, [e], [n], !0);
    const i = this.getWnafPrecomputes(r, e, this.bits, o);
    return this.wnafCachedCT(i, n).p;
  }
  // Remembers the window size used for precomputed wNAF multiplication of the given point
  // and drops any previously built tables. Usually only the base point is precomputed.
  // W=1 resets the point to the un-precomputed (table-less) paths.
  // W is additionally capped so tables stay under ~2 GiB ({@link TABLE_BYTES_MAX}).
  setWindowSize(e, n) {
    this.assertPoint(e), Ao(n, this.bits);
    const o = Math.ceil((this.bits + Bn) / n) + 1;
    Io(o * 2 ** (n - 1), this.Point.Fp.BYTES), fr.set(e, n), this.wnafPrecomputes.delete(e);
  }
  // True when a window size is set: tables themselves are built lazily on first multiply.
  hasWindowSize(e) {
    return qe(e) !== 1;
  }
}
function Uo(t, e, n, o = !1) {
  if (Ge(t), sr(e, t), Nt(o, "allowOversized"), So(n, t.Fn, o ? t.Fn.ORDER ** _o : void 0), e.length !== n.length)
    throw new Error("arrays of points and scalars must have equal length");
  const r = e.map((s) => Lo(s, 4)), i = n.map((s) => ko(s, 4));
  return No(t.ZERO, r, i);
}
function _n(t, e, n) {
  if (e) {
    if (e.ORDER !== t)
      throw new Error("Field.ORDER must match order: Fp == p, Fn == n");
    return ee(e), e;
  } else
    return Ke(t, { isLE: n });
}
function $o(t, e, n = {}, o) {
  if (o === void 0 && (o = t === "edwards"), !e || typeof e != "object")
    throw new Error(`expected valid ${t} CURVE object`);
  te(n);
  const r = "d", i = {};
  for (const a of ["p", "n", "h", "Gx", "Gy", "a", r]) {
    const l = ut(e, a);
    l !== void 0 && (i[a] = l);
  }
  for (const a of ["p", "n", "h"]) {
    const l = i[a];
    if (!(vt(l) && l !== We))
      throw new Error(`CURVE.${a} must be positive bigint`);
  }
  const s = _n(i.p, ut(n, "Fp"), o), f = _n(i.n, ut(n, "Fn"), o);
  for (const a of ["Gx", "Gy", "a", r])
    if (!s.isValid(i[a]))
      throw new Error(`CURVE.${a} must be valid field element of CURVE.Fp`);
  return e = Object.freeze({ ...e, ...i }), { CURVE: e, Fp: s, Fn: f };
}
function jo(t, e) {
  return function(o) {
    const r = t(o);
    return { secretKey: r, publicKey: e(r) };
  };
}
/*! noble-curves - MIT License (c) 2022 Paul Miller (paulmillr.com) */
const pe = /* @__PURE__ */ BigInt(0), Zt = /* @__PURE__ */ BigInt(1), xe = /* @__PURE__ */ BigInt(2), Ho = /* @__PURE__ */ BigInt(4), On = /* @__PURE__ */ BigInt(8);
function Do(t, e, n, o) {
  const r = t.sqr(n), i = t.sqr(o), s = t.add(t.mul(e.a, r), i), f = t.add(t.ONE, t.mul(e.d, t.mul(r, i)));
  return t.eql(s, f);
}
function Po(t, e = {}) {
  te(e, {}, { FpFnLE: "boolean" }, "extraOpts");
  const n = e, o = $o("edwards", t, n, ut(n, "FpFnLE")), { Fp: r, Fn: i } = o;
  let s = o.CURVE;
  const { h: f } = s;
  if (Re(r, s.a) !== 1)
    throw new Error("edwards: CURVE.a must be a square in Fp for complete addition formulas");
  if (Re(r, s.d) !== -1)
    throw new Error("edwards: CURVE.d must be a non-square in Fp for complete addition formulas");
  te(n, {}, { uvRatio: "function", randomBytes: "function" });
  const a = ut(n, "randomBytes") ?? Xn, l = ut(n, "uvRatio"), c = xe << BigInt(r.BYTES * 8) - Zt;
  if (!r.isLE)
    throw new RangeError("edwards: Fp must be little-endian");
  if (r.ORDER >= c >> Zt)
    throw new RangeError("edwards: Fp needs a spare top bit for the sign of x, use wider Fp");
  function d(N) {
    if (!r.isOdd)
      throw new Error("Field does not have .isOdd()");
    return r.isOdd(N);
  }
  const u = l === void 0 ? (N, B) => {
    try {
      return { isValid: !0, value: r.sqrt(r.div(N, B)) };
    } catch {
      return { isValid: !1, value: pe };
    }
  } : l;
  if (!Do(r, s, s.Gx, s.Gy))
    throw new Error("bad curve params: generator point");
  const h = r.eql(s.a, r.neg(r.ONE)) ? (N) => r.neg(N) : r.eql(s.a, r.ONE) ? (N) => N : (N) => r.mul(s.a, N);
  function p(N, B, O = !1) {
    const _ = O ? Zt : pe;
    return Gt("coordinate " + N, B, _, r.ORDER), B;
  }
  function g(N) {
    if (!(N instanceof w))
      throw new Error("EdwardsPoint expected");
  }
  const S = class S {
    constructor(B, O, _, Y) {
      A(this, "X");
      A(this, "Y");
      A(this, "Z");
      A(this, "T");
      this.X = p("x", B), this.Y = p("y", O), this.Z = p("z", _, !0), this.T = p("t", Y), Object.freeze(this);
    }
    static CURVE() {
      return s;
    }
    /**
     * Create one extended Edwards point from affine coordinates.
     * Does NOT validate that the point is on-curve or torsion-free.
     * Use `.assertValidity()` on adversarial inputs.
     */
    static fromAffine(B) {
      if (B instanceof S)
        throw new Error("extended point not allowed");
      const { x: O, y: _ } = B || {};
      return p("x", O), p("y", _), new S(O, _, r.ONE, r.mul(O, _));
    }
    // Uses algo from RFC8032 5.1.3.
    static fromBytes(B, O = !1) {
      const _ = r.BYTES, { a: Y, d: J } = s;
      B = Qt(Lt(B, _, "point")), Nt(O, "zip215");
      const Q = Qt(B), W = B[_ - 1];
      Q[_ - 1] = W & -129;
      const G = Be(Q), z = O ? c : r.ORDER;
      Gt("point.y", G, pe, z);
      const L = r.sqr(G), X = r.sub(L, r.ONE), T = r.sub(r.mulN(J, L), Y);
      let { isValid: Z, value: q } = u(X, T);
      if (!Z)
        throw new RangeError("bad point: invalid y coordinate");
      const et = d(q), tt = (W & 128) !== 0;
      if (!O && r.is0(q) && tt)
        throw new RangeError("bad point: x=0 and x_0=1");
      return tt !== et && (q = r.neg(q)), S.fromAffine({ x: q, y: O ? r.create(G) : G });
    }
    static fromHex(B, O = !1) {
      return S.fromBytes(fo(B), O);
    }
    get x() {
      return this.toAffine().x;
    }
    get y() {
      return this.toAffine().y;
    }
    precompute(B = 6, O = !0) {
      return Nt(O, "isLazy"), R.setWindowSize(this, B), O || this.multiply(xe), this;
    }
    // Useful in fromAffine() - not for fromBytes(), which always created valid points.
    assertValidity() {
      const B = this, { a: O, d: _ } = s;
      if (B.is0())
        throw new RangeError("bad point: ZERO");
      const { X: Y, Y: J, Z: Q, T: W } = B, G = r.sqr(Y), z = r.sqr(J), L = r.sqr(Q), X = r.sqr(L), T = r.mul(G, O), Z = r.mul(r.add(T, z), L), q = r.add(X, r.mul(_, r.mul(G, z)));
      if (!r.eql(Z, q))
        throw new RangeError("bad point: equation left != right (1)");
      const et = r.mul(Y, J), tt = r.mul(Q, W);
      if (!r.eql(et, tt))
        throw new RangeError("bad point: equation left != right (2)");
    }
    // Compare one point to another.
    equals(B) {
      g(B);
      const { X: O, Y: _, Z: Y } = this, { X: J, Y: Q, Z: W } = B, G = r.mul(O, W), z = r.mul(J, Y), L = r.mul(_, W), X = r.mul(Q, Y);
      return r.eql(G, z) && r.eql(L, X);
    }
    is0() {
      return this.equals(S.ZERO);
    }
    negate() {
      return new S(r.neg(this.X), this.Y, this.Z, r.neg(this.T));
    }
    // Fast algo for doubling Extended Point.
    // https://hyperelliptic.org/EFD/g1p/auto-twisted-extended.html#doubling-dbl-2008-hwcd
    // Cost: 4M + 4S + 1*a + 6add + 1*2.
    double() {
      const { X: B, Y: O, Z: _ } = this, Y = r.sqr(B), J = r.sqr(O), Q = r.mul(r.sqr(_), xe), W = h(Y), G = r.addN(B, O), z = r.sub(r.subN(r.sqr(G), Y), J), L = r.addN(W, J), X = r.subN(L, Q), T = r.subN(W, J), Z = r.mul(z, X), q = r.mul(L, T), et = r.mul(z, T), tt = r.mul(X, L);
      return new S(Z, q, tt, et);
    }
    // Fast algo for adding 2 Extended Points.
    // https://hyperelliptic.org/EFD/g1p/auto-twisted-extended.html#addition-add-2008-hwcd
    // Cost: 9M + 1*a + 1*d + 7add.
    add(B) {
      g(B);
      const { d: O } = s, { X: _, Y, Z: J, T: Q } = this, { X: W, Y: G, Z: z, T: L } = B, X = r.mul(_, W), T = r.mul(Y, G), Z = r.mul(r.mulN(Q, O), L), q = r.mul(J, z), et = r.sub(r.subN(r.mulN(r.addN(_, Y), r.addN(W, G)), X), T), tt = r.subN(q, Z), ct = r.addN(q, Z), lt = r.sub(T, h(X)), ht = r.mul(et, tt), _t = r.mul(ct, lt), Ot = r.mul(et, lt), Et = r.mul(tt, ct);
      return new S(ht, _t, Et, Ot);
    }
    subtract(B) {
      return g(B), this.add(B.negate());
    }
    // Constant-time multiplication.
    multiply(B) {
      if (!i.isValidNot0(B))
        throw new RangeError("invalid scalar: expected 1 <= sc < curve.n");
      const { p: O, f: _ } = R.mulSecret(this, B, f, I);
      return I([O, _])[0];
    }
    // Non-constant-time multiplication. Uses double-and-add algorithm.
    // It's faster, but should only be used when you don't care about
    // an exposed private key e.g. sig verification.
    // Keeps the same subgroup-scalar contract: 0 is allowed for public-scalar callers, but
    // n and larger values are rejected instead of being reduced mod n to the identity point.
    multiplyUnsafe(B) {
      if (!i.isValid(B))
        throw new RangeError("invalid scalar: expected 0 <= sc < curve.n");
      return B === pe ? S.ZERO : this.is0() || B === Zt ? this : R.mulUnsafe(this, B, I);
    }
    // Checks if point is of small order.
    // If you add something to small order point, you will have "dirty"
    // point with torsion component.
    // Clears cofactor and checks if the result is 0.
    isSmallOrder() {
      return this.clearCofactor().is0();
    }
    // Multiplies point by curve order and checks if the result is 0.
    // Returns `false` is the point is dirty.
    isTorsionFree() {
      return R.mulUnsafe(this, s.n).is0();
    }
    // Converts Extended point to default (x, y) coordinates.
    // Can accept precomputed Z^-1 - for example, from invertBatch.
    toAffine(B) {
      const O = this;
      let _ = B;
      if (_ != null && typeof _ != "bigint")
        throw new TypeError('"invertedZ" expected bigint, got type=' + typeof _);
      const { X: Y, Y: J, Z: Q } = O, W = O.is0();
      _ == null && (_ = W ? r.create(On) : r.inv(Q));
      const G = r.mul(Y, _), z = r.mul(J, _), L = r.mul(Q, _);
      if (W)
        return { x: r.ZERO, y: r.ONE };
      if (!r.eql(L, r.ONE))
        throw new Error("invZ was invalid");
      return { x: G, y: z };
    }
    clearCofactor() {
      return f === Zt ? this : f === xe ? this.double() : f === Ho ? this.double().double() : f === On ? this.double().double().double() : this.multiplyUnsafe(f);
    }
    toBytes() {
      const { x: B, y: O } = this.toAffine(), _ = r.toBytes(O);
      return _[_.length - 1] |= d(B) ? 128 : 0, _;
    }
    toHex() {
      return so(this.toBytes());
    }
    toString() {
      return `<Point ${this.is0() ? "ZERO" : this.toHex()}>`;
    }
  };
  A(S, "BASE", new S(s.Gx, s.Gy, r.ONE, r.mul(s.Gx, s.Gy))), A(S, "ZERO", new S(r.ZERO, r.ONE, r.ONE, r.ZERO)), A(S, "Fp", r), A(S, "Fn", i);
  let w = S;
  const I = (N) => To(w, N), R = new qo(w, a);
  return R.bits >= 6 && w.BASE.precompute(6), Object.freeze(w.prototype), Object.freeze(w), w;
}
/*! noble-curves - MIT License (c) 2022 Paul Miller (paulmillr.com) */
const Tt = /* @__PURE__ */ BigInt(0), pt = /* @__PURE__ */ BigInt(1), we = /* @__PURE__ */ BigInt(2);
function Tn(t, e) {
  return t + e - (e >> pt << pt);
}
function Fo(t) {
  const e = BigInt(6) * t;
  return (n, o, r) => {
    const i = o + r, f = ((e + r - o) * n + o) % t;
    return { x_2: f, x_3: i - f };
  };
}
function Mo(t) {
  te(t, {
    P: "bigint",
    type: "string",
    adjustScalarBytes: "function",
    powPminus2: "function"
  }, {
    randomBytes: "function",
    scalarMultBase: "function"
  });
  const e = t;
  return Object.freeze({
    ...e,
    P: e.P,
    type: e.type,
    adjustScalarBytes: e.adjustScalarBytes,
    powPminus2: e.powPminus2,
    randomBytes: ut(e, "randomBytes"),
    scalarMultBase: ut(e, "scalarMultBase")
  });
}
function Zo(t) {
  const e = Mo(t), { P: n, type: o, adjustScalarBytes: r, powPminus2: i, randomBytes: s } = e, f = e.scalarMultBase, a = o === "x25519";
  if (!a && o !== "x448")
    throw new Error("invalid type");
  const l = s === void 0 ? Xn : s, c = a ? 255 : 448, d = Fo(n), u = a ? 32 : 56, h = BigInt(a ? 9 : 5), p = BigInt(a ? 121665 : 39081), g = a ? we ** BigInt(254) : we ** BigInt(447), w = a ? BigInt(8) * (we ** BigInt(251) - pt) : BigInt(4) * (we ** BigInt(445) - pt), I = g + w + pt, R = (T) => V(T, n), S = N(h);
  function N(T) {
    return Gn(R(T), u);
  }
  function B(T) {
    const Z = Qt(Lt(T, u, "uCoordinate"));
    return a && (Z[31] &= 127), R(Be(Z));
  }
  function O(T) {
    return Be(r(Qt(Lt(T, u, "scalar"))));
  }
  const _ = new Set(a ? [
    Tt,
    pt,
    n - pt,
    BigInt("325606250916557431795983626356110631294008115727848805560023387167927233504"),
    BigInt("39382357235489614581723060781553021112529911719440698176882885853963445705823")
  ] : [Tt, pt, n - pt]);
  function Y(T, Z) {
    const q = B(Z);
    if (_.has(q))
      throw new Error("invalid private or public key received");
    const et = G(q, O(T));
    if (et === Tt)
      throw new Error("invalid private or public key received");
    return N(et);
  }
  function J(T) {
    if (f === void 0)
      return Y(T, S);
    const Z = O(T);
    Gt("scalar", Z, g, I);
    const q = R(f(Z));
    if (q === Tt)
      throw new Error("invalid private or public key received");
    return N(q);
  }
  const Q = J, W = Y;
  function G(T, Z) {
    Gt("u", T, Tt, n), Gt("scalar", Z, g, I);
    const q = Z, et = n + T;
    let tt = pt, ct = Tt, lt = T, ht = pt;
    const _t = q ^ q >> pt;
    for (let $t = BigInt(c - 1); $t >= Tt; $t--) {
      const ie = Tn(n, _t >> $t);
      ({ x_2: tt, x_3: lt } = d(ie, tt, lt)), { x_2: ct, x_3: ht } = d(ie, ct, ht);
      const jt = tt + ct, Ht = R(jt * jt), Dt = tt - ct, se = R(Dt * Dt), fe = Ht - se, Se = lt + ht, Le = lt - ht, ce = R(Le * jt), ae = R(Se * Dt), le = ce + ae, ue = ce - ae;
      lt = R(le * le), ht = R(et * R(ue * ue)), tt = R(Ht * se), ct = R(fe * (Ht + R(p * fe)));
    }
    const Ot = Tn(n, q);
    ({ x_2: tt, x_3: lt } = d(Ot, tt, lt)), { x_2: ct, x_3: ht } = d(Ot, ct, ht);
    const Et = i(ct);
    return R(tt * Et);
  }
  const z = {
    secretKey: u,
    publicKey: u,
    seed: u
  }, L = (T) => (T = T === void 0 ? l(u) : T, Lt(T, z.seed, "seed"), T), X = { randomSecretKey: L };
  return Object.freeze(z), Object.freeze(X), Object.freeze({
    keygen: jo(L, Q),
    getSharedSecret: W,
    getPublicKey: Q,
    scalarMult: Y,
    scalarMultBase: J,
    utils: X,
    GuBytes: S.slice(),
    lengths: z
  });
}
/*! noble-curves - MIT License (c) 2022 Paul Miller (paulmillr.com) */
const An = /* @__PURE__ */ BigInt(0), zo = /* @__PURE__ */ BigInt(1), In = /* @__PURE__ */ BigInt(2), Yo = /* @__PURE__ */ BigInt(3), Xo = /* @__PURE__ */ BigInt(5), Vo = /* @__PURE__ */ BigInt(8), ve = /* @__PURE__ */ BigInt("0x7fffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffed"), Ko = {
  p: ve,
  n: BigInt("0x1000000000000000000000000000000014def9dea2f79cd65812631a5cf5d3ed"),
  h: Vo,
  a: BigInt("0x7fffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffec"),
  d: BigInt("0x52036cee2b6ffe738cc740797779e89800700a4d4141d8ab75eb4dca135978a3"),
  Gx: BigInt("0x216936d3cd6e53fec0a4e231fdd6dc5c692cc7609525a7b2c9562d608f25d51a"),
  Gy: BigInt("0x6666666666666666666666666666666666666666666666666666666666666658")
};
function cr(t) {
  const e = BigInt(10), n = BigInt(20), o = BigInt(40), r = BigInt(80), i = ve, f = t * t % i * t % i, a = wt(f, In, i) * f % i, l = wt(a, zo, i) * t % i, c = wt(l, Xo, i) * l % i, d = wt(c, e, i) * c % i, u = wt(d, n, i) * d % i, h = wt(u, o, i) * u % i, p = wt(h, r, i) * h % i, g = wt(p, r, i) * h % i, w = wt(g, e, i) * c % i;
  return { pow_p_5_8: wt(w, In, i) * t % i, b2: f };
}
function Wo(t) {
  return t[0] &= 248, t[31] &= 127, t[31] |= 64, t;
}
const vn = /* @__PURE__ */ BigInt("19681161376707505956807079304988542015446066515923890162744021073123829784752");
function Go(t, e) {
  const n = ve, o = V(e * e * e, n), r = V(o * o * e, n), i = cr(t * r).pow_p_5_8;
  let s = V(t * o * i, n);
  const f = V(e * s * s, n), a = s, l = V(s * vn, n), c = f === t, d = f === V(-t, n), u = f === V(-t * vn, n);
  return c && (s = a), (d || u) && (s = l), bo(s, n) && (s = V(-s, n)), { isValid: c || d, value: s };
}
const Sn = /* @__PURE__ */ Po(Ko, { uvRatio: Go }), Ln = /* @__PURE__ */ (() => {
  const t = ve, e = (n) => {
    const { pow_p_5_8: o, b2: r } = cr(n);
    return V(wt(o, Yo, t) * r, t);
  };
  return Zo({
    P: t,
    type: "x25519",
    powPminus2: e,
    adjustScalarBytes: Wo,
    // ~3x faster fixed-base: [k]B on the birationally-equivalent Edwards curve using cached
    // base tables, mapped back via u = (1+y)/(1-y) = (Z+Y)/(Z-Y) with one Fermat inversion.
    // Same construction as libsodium's crypto_scalarmult_curve25519_base.
    scalarMultBase: (n) => {
      const o = V(n, Sn.Fn.ORDER);
      if (o === An)
        return An;
      const r = Sn.BASE.multiply(o);
      return V((r.Z + r.Y) * e(V(r.Z - r.Y, t)), t);
    }
  });
})();
class kn {
  constructor(e, n) {
    A(this, "oHash");
    A(this, "iHash");
    A(this, "blockLen");
    A(this, "outputLen");
    A(this, "canXOF", !1);
    A(this, "finished", !1);
    A(this, "destroyed", !1);
    if (ze(e), Bt(n, void 0, "key"), this.iHash = e.create(), typeof this.iHash.update != "function")
      throw new Error("expected Hash instance");
    this.blockLen = this.iHash.blockLen, this.outputLen = this.iHash.outputLen;
    const o = this.blockLen, r = new Uint8Array(o);
    let i, s;
    try {
      if (n.length > o) {
        const f = e.create();
        try {
          i = new Uint8Array(Ze(f.outputLen)), f.update(n).digestInto(i);
        } finally {
          f.destroy();
        }
      }
      r.set(i ?? n);
      for (let f = 0; f < r.length; f++)
        r[f] ^= 54;
      this.iHash.update(r), this.oHash = s = e.create();
      for (let f = 0; f < r.length; f++)
        r[f] ^= 106;
      s.update(r);
    } catch (f) {
      throw this.iHash.destroy(), s == null || s.destroy(), f;
    } finally {
      At(r), i && At(i);
    }
  }
  update(e) {
    return Vt(this), this.iHash.update(e), this;
  }
  digestInto(e) {
    Vt(this), Hn(e, this), this.finished = !0;
    const n = e.subarray(0, this.outputLen);
    this.iHash.digestInto(n), this.oHash.update(n), this.oHash.digestInto(n), this.destroy();
  }
  digest() {
    return Vt(this), Yr(this);
  }
  _cloneInto(e) {
    const n = e;
    e || (e = Object.create(Object.getPrototypeOf(this), {}));
    const { oHash: o, iHash: r, finished: i, destroyed: s, blockLen: f, outputLen: a, canXOF: l } = this;
    return e = e, e.finished = i, e.destroyed = s, e.blockLen = f, e.outputLen = a, e.canXOF = l, e.oHash = o._cloneInto(n == null ? void 0 : n.oHash), e.iHash = r._cloneInto(n == null ? void 0 : n.iHash), e;
  }
  clone() {
    return this._cloneInto();
  }
  destroy() {
    this.destroyed = !0, this.oHash.destroy(), this.iHash.destroy();
  }
}
const re = /* @__PURE__ */ (() => {
  const t = ((e, n, o) => zr(new kn(e, n), o));
  return t.create = (e, n) => new kn(e, n), t;
})(), zt = /* @__PURE__ */ Uint8Array.of(0), Jo = /* @__PURE__ */ Uint8Array.of();
function Qo(t, e, n, o = 32, r) {
  ze(t), xt(o, "length"), Bt(e, void 0, "prk");
  const i = t.outputLen;
  if (e.length < i)
    throw new Error('"prk" must be at least HashLen octets');
  if (o > 255 * i)
    throw new Error("Length must be <= 255*HashLen");
  const s = Math.ceil(o / i);
  if (n === void 0 ? n = Jo : Bt(n, void 0, "info"), !s)
    return r && At(e), new Uint8Array();
  const f = r && s === 1 ? e : new Uint8Array(s * i), { iHash: a, oHash: l } = re.create(t, e), c = r ? e : new Uint8Array(i), d = s > 1 ? (r == null ? void 0 : r.iHash) || t.create() : void 0;
  for (let h = 0; h < s - 1; h++) {
    zt[0] = h + 1;
    const p = a._cloneInto(d);
    h && p.update(c), p.update(n).update(zt).digestInto(c), l._cloneInto(d).update(c).digestInto(c), f.set(c, i * h);
  }
  if (zt[0] = s, s > 1 && a.update(c), a.update(n).update(zt).digestInto(c), l.update(c).digestInto(c), f.set(c, i * (s - 1)), a.destroy(), l.destroy(), d == null || d.destroy(), c !== f && At(c), At(zt), o === f.length)
    return f;
  const u = f.slice(0, o);
  return At(f), u;
}
const ti = (t, e, n, o, r) => {
  ze(t), xt(r, "length"), n === void 0 && (n = new Uint8Array(t.outputLen));
  const i = re.create(t, n).update(e);
  return Qo(t, i.digest(), o, r, i);
}, ei = {
  waiting: "Waiting on your computer",
  running: "Running",
  done: "Done",
  failed: "Did not finish",
  dismissed: "Dismissed on the computer"
}, mt = new TextEncoder(), Je = new TextDecoder();
function at(t) {
  const e = document.querySelector(t);
  if (!e) throw new Error(`Air Handoff receiver is missing ${t}`);
  return e;
}
const ni = at("#pair-card"), ri = at("#receive-card"), Yt = at("#pair-button"), oi = at("#forget-button"), ar = at("#device-name"), ge = at("#pair-error"), Cn = at("#receive-error"), Nn = at("#connection-state"), lr = at("#empty-state"), ur = at("#transfer-list"), dr = at("#ask-card"), De = at("#ask-text"), _e = at("#ask-button"), Ct = at("#ask-error"), ii = at("#request-list");
let dt = fi(), Pe = 0;
const qt = /* @__PURE__ */ new Set();
ar.value = navigator.userAgent.includes("Android") ? "Android phone" : navigator.userAgent.includes("iPhone") ? "iPhone" : "My phone";
function Ut(t) {
  let e = "";
  for (const n of t) e += String.fromCharCode(n);
  return btoa(e).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
}
function gt(t) {
  const e = t.replaceAll("-", "+").replaceAll("_", "/") + "=".repeat((4 - t.length % 4) % 4);
  return Uint8Array.from(atob(e), (n) => n.charCodeAt(0));
}
function si(t, e) {
  if (t.length !== e.length) return !1;
  let n = 0;
  for (let o = 0; o < t.length; o += 1)
    n |= t[o] ^ e[o];
  return n === 0;
}
function fi() {
  try {
    const t = JSON.parse(localStorage.getItem("heliox_air_handoff_credential") || "null");
    if (t != null && t.device_id && (t != null && t.device_secret)) return t;
  } catch {
  }
  return null;
}
function ci(t) {
  dt = t, localStorage.setItem("heliox_air_handoff_credential", JSON.stringify(t));
}
function ai() {
  dt = null, localStorage.removeItem("heliox_air_handoff_credential"), qt.clear(), ur.replaceChildren(), tn();
}
async function li() {
  ge.textContent = "";
  const e = new URLSearchParams(location.hash.slice(1)).get("pair");
  if (!e) {
    ge.textContent = "Open this page by scanning the current pairing QR in Heliox.";
    return;
  }
  const n = ar.value.trim();
  if (!n) {
    ge.textContent = "Enter a name for this phone.";
    return;
  }
  Yt.disabled = !0, Yt.textContent = "Establishing encrypted channel…";
  try {
    const o = gt(e), r = Ln.keygen(), i = re(Kt, o, pn(mt.encode("pair-v1:"), r.publicKey)), s = await fetch("/api/pair", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        device_name: n,
        client_public_key: Ut(r.publicKey),
        client_proof: Ut(i)
      })
    }), f = await s.json();
    if (!s.ok) throw new Error(f.error || "Pairing failed");
    const a = gt(f.server_public_key), l = re(
      Kt,
      o,
      pn(mt.encode("server-v1:"), a, r.publicKey)
    );
    if (!si(l, gt(f.server_proof)))
      throw new Error("The computer could not be authenticated");
    const c = Ln.getSharedSecret(r.secretKey, a), d = ti(Kt, c, o, mt.encode("heliox-air-handoff-pair-v1"), 32), u = Te(d, gt(f.nonce), mt.encode("heliox-air-handoff-credential-v1")).decrypt(
      gt(f.credential)
    );
    ci(JSON.parse(Je.decode(u))), history.replaceState(null, "", location.pathname), tn(), await Qe();
  } catch (o) {
    ge.textContent = o instanceof Error ? o.message : "Pairing failed";
  } finally {
    Yt.disabled = !1, Yt.textContent = "Pair securely";
  }
}
async function oe(t, e = {}) {
  if (!dt) throw new Error("This phone is not paired");
  const n = (e.method || "GET").toUpperCase(), o = typeof e.body == "string" ? mt.encode(e.body) : new Uint8Array(), r = String(Date.now() / 1e3), i = Ut($n(18)), s = mt.encode([n, t, r, i, Ae(Kt(o))].join(`
`)), f = re(Kt, gt(dt.device_secret), s);
  return fetch(t, {
    ...e,
    headers: {
      ...e.headers || {},
      "X-Heliox-Device": dt.device_id,
      "X-Heliox-Time": r,
      "X-Heliox-Nonce": i,
      "X-Heliox-Signature": Ut(f)
    }
  });
}
function hr(t, e) {
  if (!dt) throw new Error("This phone is not paired");
  const n = Te(gt(dt.device_secret), gt(t.nonce), mt.encode(e)).decrypt(
    gt(t.ciphertext)
  );
  return JSON.parse(Je.decode(n));
}
function ui(t, e) {
  if (!dt) throw new Error("This phone is not paired");
  const n = $n(12), o = Te(gt(dt.device_secret), n, mt.encode(e)).encrypt(
    mt.encode(JSON.stringify(t))
  );
  return { nonce: Ut(n), ciphertext: Ut(o) };
}
async function pr() {
  const t = await oe("/api/requests"), e = await t.json();
  if (!t.ok) throw new Error(e.error || "Could not read your requests");
  const n = hr(e, "requests-v1");
  dr.classList.toggle("hidden", !n.accepting && n.requests.length === 0), _e.disabled = !n.accepting, De.disabled = !n.accepting, n.accepting ? Ct.textContent === "Requests are turned off on your computer." && (Ct.textContent = "") : Ct.textContent = "Requests are turned off on your computer.";
  const o = n.requests.map((r) => {
    const i = document.createElement("li");
    i.textContent = r.text;
    const s = document.createElement("span");
    if (s.textContent = ei[r.status] ?? r.status, i.append(s), r.result) {
      const f = document.createElement("p");
      f.className = "answer", f.textContent = r.result, i.append(f);
    }
    return i;
  });
  ii.replaceChildren(...o);
}
async function di() {
  const t = De.value.trim();
  if (Ct.textContent = "", !t) {
    Ct.textContent = "Type what you want Heliox to do.";
    return;
  }
  _e.disabled = !0;
  try {
    const e = await oe("/api/requests", {
      method: "POST",
      body: JSON.stringify(ui({ text: t }, "request-v1")),
      headers: { "Content-Type": "application/json" }
    }), n = await e.json();
    if (!e.ok) throw new Error(n.error || "The computer refused the request");
    De.value = "", await pr();
  } catch (e) {
    Ct.textContent = e instanceof Error ? e.message : "Could not send the request";
  } finally {
    _e.disabled = !1;
  }
}
async function Qe() {
  if (dt)
    try {
      const t = await oe("/api/pending"), e = await t.json();
      if (!t.ok) throw new Error(e.error || "Receiver authentication failed");
      const n = hr(e, "pending-v1");
      Cn.textContent = "";
      for (const o of n)
        qt.has(o.transfer_id) || await hi(o);
      lr.classList.toggle("hidden", qt.size > 0), await pr();
    } catch (t) {
      Cn.textContent = t instanceof Error ? t.message : "Could not reach Heliox";
    } finally {
      clearTimeout(Pe), dt && (Pe = window.setTimeout(Qe, 1800));
    }
}
async function hi(t) {
  if (!dt) throw new Error("This phone is not paired");
  const e = `/api/transfers/${encodeURIComponent(t.transfer_id)}`, n = await oe(e);
  if (!n.ok) {
    const a = await n.json();
    throw new Error(a.error || "Could not download the handoff");
  }
  const o = new Uint8Array(await n.arrayBuffer());
  if (o.length < 29) throw new Error("The encrypted handoff is incomplete");
  const r = Te(
    gt(dt.device_secret),
    o.slice(0, 12),
    mt.encode(`transfer-v1:${t.transfer_id}`)
  ).decrypt(o.slice(12)), i = new Blob([new Uint8Array(r)], { type: t.mime_type }), s = URL.createObjectURL(i), f = t.mime_type === "text/plain" && r.length <= 2e4 ? Je.decode(r) : "";
  pi(t, s, f), qt.add(t.transfer_id);
}
function pi(t, e, n = "") {
  const o = document.createElement("article");
  if (o.className = "transfer", t.mime_type.startsWith("image/")) {
    const c = document.createElement("img");
    c.src = e, c.alt = t.filename, o.append(c);
  }
  const r = document.createElement("div");
  r.className = "transfer-info";
  const i = document.createElement("strong");
  i.textContent = t.filename;
  const s = document.createElement("span");
  if (s.textContent = `${t.kind} · ${xi(t.size)}`, n) {
    const c = document.createElement("p");
    c.className = "answer", c.textContent = n, r.append(c);
  }
  const f = document.createElement("div");
  f.className = "transfer-actions";
  const a = document.createElement("a");
  a.href = e, a.download = t.filename, a.textContent = "Save";
  const l = document.createElement("button");
  l.type = "button", l.textContent = "Received", l.addEventListener("click", async () => {
    const c = `/api/transfers/${encodeURIComponent(t.transfer_id)}/ack`;
    (await oe(c, {
      method: "POST",
      body: "{}",
      headers: { "Content-Type": "application/json" }
    })).ok && (o.remove(), URL.revokeObjectURL(e), qt.delete(t.transfer_id), lr.classList.toggle("hidden", qt.size > 0));
  }), f.append(a, l), r.append(i, s, f), o.append(r), ur.prepend(o);
}
function xi(t) {
  return t < 1024 ? `${t} B` : t < 1024 * 1024 ? `${(t / 1024).toFixed(1)} KB` : `${(t / (1024 * 1024)).toFixed(1)} MB`;
}
function tn() {
  const t = !!dt;
  ni.classList.toggle("hidden", t), ri.classList.toggle("hidden", !t), t || dr.classList.add("hidden"), Nn.classList.toggle("online", t), Nn.textContent = t ? "Paired · encrypted" : "Not paired", clearTimeout(Pe), t && Qe();
}
Yt.addEventListener("click", () => void li());
_e.addEventListener("click", () => void di());
oi.addEventListener("click", ai);
tn();
