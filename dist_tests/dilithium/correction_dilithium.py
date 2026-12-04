#!/usr/bin/env python3
"""
correction_dilithium.py (single-background mode)

Correction-fault query, paired-sweep design:

    y1 = f_correct(s, p),  y2 = f_faulty(s, p),  Delta(s) = y1 (xor|mod-sub) y2

    exists s1, s2, alpha1, alpha2  such that  for all r, p:
        Delta(s1) = alpha1  and  Delta(s2) = alpha2  and
        alpha1 != 0  and  alpha2 != 0  and  alpha1 != alpha2

i.e. the fault's divergence Delta(s) is a NONZERO constant across every
background (p, r) for two secret values, but the constant DIFFERS between
them -- so the constant leaks the secret (correction fault detected). Each
--dist-dir is one single-background secret sweep (correct_sv*.json /
faulty_sv*.json); pass the grid of every public seed x every ephemeral
draw. With a single --dist-dir "for all p" is vacuous.

This strengthens the previous query (per-position Delta(s1) != Delta(s2)
on one background), which did not require Delta to be a constant across
backgrounds and so could fire on a divergence that merely varies with the
ephemeral randomness. See dist_tests/common/correction.py. It is
DESCRIPTIVE, not a hypothesis test (no p-value) -- it reports, per output
position, how many unordered (s1, s2) pairs are both a constant nonzero
alpha with alpha1 != alpha2.

Dilithium-specific notes (vs. the Kyber version this was adapted from):

  - --out-word-size 4 (signed int32, little-endian) is the natural unit
    for Dilithium's R_q polynomial buffers -- poly.coeffs is int32_t[N],
    NOT Kyber's int16_t[N]. Raw byte-string buffers (signature, pk, sk,
    message, seeds, packed polynomials) use --out-word-size 1.

  - --modulus defaults to 8380417 (= Dilithium Q), not 3329. This one
    matters more here than in the ineffective test: Delta is compared as
    a VALUE, so the modulus is load-bearing, and a leftover Kyber 3329
    would fold genuinely distinct Dilithium coefficient differences into
    the same residue and hide real disagreements.

  - Trial JSON schema is unchanged: driver_dist.py's collect mode writes
    exactly {"inputs": {...}, "outputs": {...}}. An also_input (in-place)
    buffer's PRE-call snapshot lives under "<name>_pre" inside "inputs";
    its POST-call value lives under "<name>" inside "outputs". Pass
    --out-buf "<name>_pre" explicitly if you want the pre-call snapshot.

  - --active-len is in BYTES, matching calibrate.py's active_lengths.json
    units, converted internally to a word count (active_len //
    out_word_size) before indexing the decoded array.

  - --diff-mode: "xor" (treating a correction fault as a GF(2)-additive
    bit-flip corruption; appropriate for byte-string outputs) or
    "mod-sub" ((y1 - y2) mod --modulus -- the algebraically natural
    correction-fault model for a poly/polyvec buffer). These are NOT
    interchangeable here the way they are in ineffective_dilithium.py:
    Delta(s) is reported and compared as an actual VALUE, so which
    operation defines Delta materially changes what counts as "the same
    alpha for every s". Pick mod-sub for R_q coefficient buffers, xor
    for byte strings.

  - sv filename padding is read straight out of each correct_sv match
    rather than re-formatted at a hardcoded width.

Usage:
    python3 correction_dilithium.py \
        --dist-dir tests_dilithium/pqcrystals_dilithium2_ref_poly_add/dist_paired \
        --out-buf c --active-len 1024 --out-word-size 4 --diff-mode mod-sub

    python3 correction_dilithium.py \
        --dist-dir tests_dilithium/pqcrystals_dilithium2_ref_pack_sig/dist_paired \
        --out-buf sig --active-len 2420 --out-word-size 1
"""

import argparse
import glob
import json
import os
import re
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from dist_tests.common.correction import analyse  # noqa: E402

DILITHIUM_Q = 8380417


def decode_words(values, word_size):
    """values is a flat list of raw bytes (0-255) read straight out of
    target memory. Groups them into word_size-byte little-endian words,
    signed for word_size in {2, 4} to match poly.coeffs (int32_t for
    Dilithium) / a scalar return anchor; word_size=1 is the raw bytes
    unchanged (used for byte-string buffers)."""
    if word_size == 1:
        return list(values)
    if word_size == 2:
        n = len(values) // 2
        return list(struct.unpack(f"<{n}h", bytes(values[:n * 2])))
    if word_size == 4:
        n = len(values) // 4
        return list(struct.unpack(f"<{n}i", bytes(values[:n * 4])))
    raise ValueError(f"unsupported word size {word_size}")


def get_buffer(record, buf_name):
    """record is one trial's {"inputs": {...}, "outputs": {...}} JSON
    object, exactly as driver_dist.py's run_collect() writes it. Checks
    "outputs" first (the normal case: comparing the real post-call
    result), falling back to "inputs" (needed for e.g. "<name>_pre",
    an also_input buffer's pre-call snapshot)."""
    outputs = record.get("outputs", {})
    if buf_name in outputs:
        return outputs[buf_name]
    inputs = record.get("inputs", {})
    if buf_name in inputs:
        return inputs[buf_name]
    raise KeyError(f"'{buf_name}' not found (inputs={sorted(inputs.keys())}, "
                   f"outputs={sorted(outputs.keys())})")


_FNAME_RE = re.compile(r"correct_sv(\d+)\.json")


def compute_delta(co, fo, diff_mode, modulus):
    if diff_mode == "xor":
        return np.bitwise_xor(co, fo)
    if diff_mode == "mod-sub":
        return np.mod(co - fo, modulus)
    raise ValueError(f"unknown diff-mode {diff_mode!r}")


def load_sweep(dist_dir, out_buf, active_len_bytes, out_word_size,
                diff_mode, modulus):
    """
    Returns delta[sv] = numpy int64 array of length active_len_bytes //
    out_word_size (i.e. in WORDS, not bytes) -- the raw Delta(s) values,
    NOT booleans, unlike ineffective_dilithium.py's d[sv].
    """
    active_len_words = active_len_bytes // out_word_size

    delta = {}
    for cpath in sorted(glob.glob(f"{dist_dir}/correct_sv*.json")):
        basename = os.path.basename(cpath)
        m = _FNAME_RE.search(basename)
        if not m:
            continue
        sv_str = m.group(1)  # preserve original zero-padding width
        sv = int(sv_str)
        fpath = f"{dist_dir}/faulty_sv{sv_str}.json"
        if not os.path.exists(fpath):
            raise FileNotFoundError(
                f"found {cpath} but no matching {fpath} -- collect_dist.py "
                f"may have failed partway through this sweep value."
            )

        with open(cpath) as f:
            c = json.load(f)
        with open(fpath) as f:
            fdata = json.load(f)

        co = np.asarray(decode_words(get_buffer(c, out_buf), out_word_size),
                         dtype=np.int64)[:active_len_words]
        fo = np.asarray(decode_words(get_buffer(fdata, out_buf), out_word_size),
                         dtype=np.int64)[:active_len_words]

        delta[sv] = compute_delta(co, fo, diff_mode, modulus)

    return delta


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dist-dir", required=True, nargs="+",
                    help="one sweep directory per background (public seed p, "
                         "eph draw r); pass >= 2 so 'for all p' is not vacuous")
    ap.add_argument("--out-buf", required=True)
    ap.add_argument(
        "--active-len", type=int, required=True,
        help="active length in BYTES (matches active_lengths.json / "
             "calibrate.py's units) -- converted internally to a word "
             "count via --out-word-size",
    )
    ap.add_argument("--out-word-size", type=int, default=1, choices=[1, 2, 4],
                     help="1: raw bytes (byte-string buffers). "
                          "4: signed int32 (Dilithium poly.coeffs -- most "
                          "R_q buffers -- and a scalar 'return' anchor). "
                          "2 is kept for completeness but is almost never "
                          "right for Dilithium. Default: %(default)s")
    ap.add_argument(
        "--diff-mode", choices=["xor", "mod-sub"], default="xor",
        help="'xor': Delta(s) = y1 xor y2 (default; matches the "
             "documented algorithm, appropriate for byte-string "
             "buffers). 'mod-sub': Delta(s) = (y1 - y2) mod --modulus, "
             "appropriate for R_q coefficient buffers -- see module "
             "docstring, these are NOT interchangeable for this script "
             "since Delta is compared as a value, not just against zero.",
    )
    ap.add_argument("--modulus", type=int, default=DILITHIUM_Q,
                     help="modulus for --diff-mode mod-sub (default: "
                          "%(default)s = Dilithium Q)")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    if len(args.dist_dir) < 2:
        print("[!] only one --dist-dir (one public background p): "
              "'for all p' is vacuous, every constant trivially qualifies.")
    sweeps = [load_sweep(d, args.out_buf, args.active_len, args.out_word_size,
                         args.diff_mode, args.modulus) for d in args.dist_dir]
    secret_values = sorted(set.intersection(*(set(w) for w in sweeps)))
    if len(secret_values) < 2:
        raise RuntimeError(f"only {len(secret_values)} secret values common "
                           f"to all --dist-dir")

    print(f"[i] loaded {len(secret_values)} secret values x {len(sweeps)} "
          f"backgrounds (public seed x ephemeral draw)")

    # Safety clamp: --active-len (bytes) converts to a WORD count via
    # --out-word-size, which can still exceed the OUTPUT buffer's true
    # word count. load_sweep() already truncates each delta array to
    # whatever the output buffer actually decodes to -- use THAT
    # length, not the raw converted --active-len, to bound the position
    # loop.
    active_len_words = args.active_len // args.out_word_size
    out_len = min(len(w[sv]) for w in sweeps for sv in secret_values)
    safe_len = min(active_len_words, out_len)
    if safe_len < active_len_words:
        print(
            f"[!] --active-len={args.active_len} bytes ({active_len_words} "
            f"words at word-size {args.out_word_size}) exceeds output "
            f"buffer '{args.out_buf}''s actual length ({out_len} words); "
            f"clamping position loop to {safe_len}."
        )

    # deltas[b, s, pos] = Delta of secret_values[s] on background b at pos.
    deltas = np.stack([np.stack([sweeps[b][sv][:safe_len] for sv in secret_values])
                       for b in range(len(sweeps))])          # (B, S, P)
    n_pairs, leak, alpha, valid = analyse(deltas)
    S = len(secret_values)
    total = S * (S - 1) // 2
    print(f"[i] {total} unordered (s1,s2) pairs")

    for pos in range(safe_len):
        if not (args.verbose or leak[pos]):
            continue
        print("=" * 75)
        # "pos N: X/Y pairs disagree" is parsed by generic_tests_plot.py
        # (X > 0 anywhere in the file == detection).
        print(f"pos {pos}: {int(n_pairs[pos])}/{total} pairs disagree "
              f"(constant nonzero alpha, alpha1 != alpha2)")
        if leak[pos]:
            wit = [(secret_values[i], int(alpha[i, pos]))
                   for i in range(S) if valid[i, pos]]
            shown = 0
            for a_i in range(len(wit)):
                for b_i in range(a_i + 1, len(wit)):
                    s1, a1 = wit[a_i]
                    s2, a2 = wit[b_i]
                    if a1 != a2:
                        print(f"    s1={s1} (alpha1={a1}) vs s2={s2} (alpha2={a2})")
                        shown += 1
                        if shown >= 10:
                            break
                if shown >= 10:
                    break
            if n_pairs[pos] > shown:
                print(f"    ... and {int(n_pairs[pos]) - shown} more")
        print("=" * 75)


if __name__ == "__main__":
    main()