# Dilithium `decompose` fault — from LowBits zeroing to a functional key

A self-contained walk-through of one fault path the tool surfaces in Dilithium‑2
(ML‑DSA‑44): a single‑instruction fault in `decompose` that zeros the LowBits
`w0`, how that turns the hint into a system of inequalities on `t0 − s2`, and how
— together with the already‑known `z = y + c·s1` fault that recovers `s1` — it
leads to a working signing key via a per‑coefficient bound check against the
public `t1`.

**Parameters used throughout (Dilithium‑2):**
`q = 8380417`, `N = 256`, `(k, ℓ) = (4, 4)`, `η = 2`, `d = 13`,
`γ1 = 2^17`, `γ2 = (q−1)/88 = 95232`, `2γ2 = 190464` (44 decompose buckets),
`τ = 39`, `β = τ·η = 78`, `ω = 80`. Ring `R_q = Z_q[X]/(X^256+1)`.

---

## 1. Dilithium refresher (the operations we need)

### Objects
- `A ∈ R_q^{k×ℓ}` — public matrix (expanded from a seed `ρ`).
- `s1 ∈ R_q^{ℓ}`, `s2 ∈ R_q^{k}` — secret vectors, each coefficient in `[−η, η] = [−2, 2]`.
  `s1` has `ℓ·N = 1024` coefficients, `s2` has `k·N = 1024`.
- `y ∈ R_q^{ℓ}` — a fresh per‑signature mask, coefficients in `(−γ1, γ1]`.
- `c ∈ R_q` — challenge, a sparse polynomial with `τ = 39` coefficients `±1`.

### Key generation — the Module‑LWE relation, and why `t` is split
$$
t = A s_1 + s_2 \in R_q^{k}.
$$
Recovering the small `(s1, s2)` from `(A, t)` is Module‑LWE — the hard problem.
To shrink the public key, each coefficient of `t` is split by **Power2Round**:
$$
t = t_1\cdot 2^{d} + t_0,\qquad t_1 = \mathrm{HighBits}_{2^d}(t),\quad t_0 \in (-2^{d-1}, 2^{d-1}] = (-4096, 4096].
$$
- Public key: `pk = (ρ, t1)` — only the high part `t1` is published.
- Secret key: `sk = (ρ, K, tr, s1, s2, t0)` — the low part `t0` is kept secret.

Keeping `t0` secret is exactly why the **hint** exists: the verifier only has
`t1`, so it is missing the `t0` contribution and the hint supplies it.

### Signing — Fiat–Shamir with aborts
With `μ = H(tr, M)`:
```
loop:
  y   = ExpandMask(ρ', κ)        # mask, (−γ1, γ1]
  w   = A·y
  w1  = HighBits(w)              # decompose;  w0 = LowBits(w)
  c   = SampleInBall(H(μ, w1))   # challenge, hashed FROM w1
  z   = y + c·s1                 # the response
  if ‖z‖∞ ≥ γ1−β: reject
  r0  = LowBits(w − c·s2)
  if ‖r0‖∞ ≥ γ2−β: reject
  h   = MakeHint(−c·t0, w − c·s2 + c·t0)
  if ‖c·t0‖∞ ≥ γ2 or wt(h) > ω: reject
  σ   = (c̃, z, h)
```
`z = y + c·s1` is the core: the mask `y` blinds the secret term `c·s1`. The
rejection on `‖z‖` makes `z`'s distribution independent of `s1` (zero‑knowledge).

### Verification
Compute `u = A·z − c·t1·2^d`, recover `w1' = UseHint(h, u)`, and accept iff
`c̃ = H(μ, w1')`, `‖z‖∞ < γ1−β`, `wt(h) ≤ ω`. The identity that makes this work:
$$
A z - c\,t_1 2^d = w - c s_2 + c t_0,
$$
with the hint cancelling the `c·t0` term the verifier can't compute.

---

## 2. HighBits, LowBits, and `decompose`

`decompose` operates **per coefficient** and is applied to every coefficient of
the vector `w` (`polyveck_decompose(&w1, &w0, &w)`). For one coefficient `a ∈ [0, q)`:
$$
a = a_1\cdot 2\gamma_2 + a_0,\qquad a_0 \in (-\gamma_2, \gamma_2],
$$
returning `a1 = HighBits(a)` and `a0 = LowBits(a)`. With `2γ2 = 190464`, this cuts
`[0, q)` into `44` **buckets** of width `2γ2`:
- `a1` = *which bucket* `a` is in (index `0…43`) — coarse, goes into the challenge.
- `a0` = *where inside the bucket*, measured from its center so `a0 ∈ (−γ2, γ2]` — fine detail, drives rejection and the hint.

**Reference code:**
```c
int32_t decompose(int32_t *a0, int32_t a) {
  int32_t a1;
  a1  = (a + 127) >> 7;                   // pre-scale
  a1  = (a1*11275 + (1<<23)) >> 24;       // a1 = round(a / 2γ2)
  a1 ^= ((43 - a1) >> 31) & a1;           // wrap: bucket 44 -> 0
  *a0  = a - a1*2*GAMMA2;                   // raw low part
  *a0 -= (((Q-1)/2 - *a0) >> 31) & Q;       // center into (−γ2, γ2]
  return a1;
}
```
**Example** (`a = 500000`): `a1 = 3`, `a0 = 500000 − 3·190464 = −71392`. So bucket 3,
offset `−71392`. Check: `3·190464 + (−71392) = 500000`. ✔

**Where used in signing:** on `w = A·y` to get `w1` (for the challenge) and `w0`;
`w0` is then reused to build `LowBits(w) − c·s2 + c·t0` for the hint.

---

## 3. The fault: zeroing the LowBits `w0`

The tool detects one `decompose` fault with a clean constant‑offset signature
(`T_CF` correction) and a secret‑conditional signature (`T_IF` ineffective):

```
pqcrystals_dilithium2_ref_decompose  binOpFault line11_opA
  correction = YES   (s=128, α=128: faulty = correct XOR 128 for all public backgrounds)
  ineffective = YES  (s1=0 ineffective, s2=1 effective)
```

**What it mutates.** Line 11 is the final centering add. Correct vs faulty IR:
```
correct:  %sub10 = add i32 %and9.neg, %sub6    ; a0 = (−Q or 0) + (a − a1·2γ2)
faulty:   %sub10 = add i32 %and9.neg, 0        ; the %sub6 operand is dropped
```
So `a0 = %and9.neg`, where `%and9.neg = select(sub6 > (Q−1)/2, −Q, 0)`:
- normal coefficients: `sub6` is the small centered remainder (`|sub6| ≤ γ2`),
  far below `(Q−1)/2`, so `%and9.neg = 0` ⇒ `a0 = 0`;
- rare top‑bucket wrap: `%and9.neg = −Q`, and after `polyveck_reduce`, `−Q ≡ 0 (mod q)`.

Either way, after reduction:
$$
\boxed{\,w_0 = \mathrm{LowBits}(w) \equiv 0 \pmod q\,}\quad\text{for every coefficient.}
$$
The real low part — which lived entirely in `%sub6 = a − a1·2γ2` — is discarded.
`w1 = HighBits(w)` (the `ret %xor`) is **untouched**, so the challenge `c` and the
response `z` are unchanged; only the fine part `w0` is destroyed. (`α = 128` is just
the correction detector's constant at the swept secret value `s=128`, where the
honest `a0 = 128` and the faulted `a0 = 0`, giving `0 = 128 ⊕ 128`.)

---

## 4. From `w0 = 0` to a system of inequalities on `t0 − s2`

### The hint, normally
Signing builds the hint's input incrementally in `w0`:
```
polyveck_sub(&w0, &w0, &h);   // h = c·s2   ->  w0 = LowBits(w) − c·s2
polyveck_add(&w0, &w0, &h);   // h = c·t0   ->  w0 = LowBits(w) − c·s2 + c·t0
polyveck_make_hint(&h, &w0, &w1);          //  h[i] = MakeHint(w0[i], w1[i])
```
and the per‑coefficient rule is
$$
h[i] = 1 \iff w_0[i]\notin(-\gamma_2,\gamma_2].
$$
Honestly, the term `LowBits(w) = LowBits(A y)` is a **fresh ephemeral mask**: it
randomizes whether the band is crossed, which is exactly why an honest hint leaks
nothing about the secret.

### The hint, with the fault
Zeroing `w0` strips that mask. The chain becomes
$$
w_0 = 0 - c s_2 + c t_0 = c\,(t_0 - s_2),
$$
a **pure function of the secrets** — no ephemeral term. The hint is now a
deterministic threshold on it:
$$
h[i] = 1 \iff \big(c(t_0 - s_2)\big)[i]\notin(-\gamma_2,\gamma_2].
$$
Each hint bit is therefore a **known‑`c` linear inequality** on the fixed secret
vector `x = t0 − s2` (`c` is public, recomputed from `c̃`):
$$
h[i]=0:\ -\gamma_2 < (M_c\,x)[i] \le \gamma_2,\qquad
h[i]=1:\ (M_c\,x)[i]\ \text{outside that band},
$$
where `M_c` is the (public) multiply‑by‑`c` matrix. Stacking over many signatures
gives a polytope for the bounded‑norm `x` that can be solved by LP / lattice (BDD).

### Honest caveat
Inside `w0 = c(t0 − s2)`, the `c·t0` term dominates (coefficients `~10^4`, bounded
`< γ2`) while `c·s2 ≤ β = 78` is a tiny nudge. So the `±γ2` threshold mostly
measures `c·t0`; `s2` shows up only at the rare boundary coefficients. The clean
quantity you extract is the **combination `t0 − s2`**, not `s2` alone. (And note
`t0 − s2 = t1·2^d − A·s1` is already computable once `s1` is known — see §5 — so
this fault is, for key recovery, largely a confirmation rather than new information.)

---


## Honest scope summary

| Target | Detected fault | Detector | Outcome |
|---|---|---|---|
| `s1` | `poly_add` response `z=c·s1+y` | **direct‑leak** | recovered (known attack) |
| `t0 − s2` | `decompose` LowBits `line11_opA` | correction + ineffective | - |
| `s2` alone | `c·s2` multiply (NTT‑domain) | ineffective | zero‑test on a never‑zero quantity → no clean equations |
| **signing key** | `s1` + public `t1` | — | **functional key** via per‑coefficient `t1` bound check |
<!-- 
**Bottom line.** The chain gives a *functional* key recovery, but the breaking
step (`s1`) reproduces a published attack; the `decompose`/hint route yields only
the `t0 − s2` combination already implied by `s1` + public key, and the exact
`s2` is neither obtainable from these faults nor necessary. The genuinely novel
detections (constant‑α rounding/hint faults) remain *candidate* forgery leads, not
a demonstrated new key‑recovery break. -->
