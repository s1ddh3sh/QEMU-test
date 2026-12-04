#!/usr/bin/env python3
"""
early_stop_sweep_unicorn.py (Kyber, Unicorn backend) — incrementally
collect (or reuse already-collected) correct/faulty trials for increasing
secret values sv = 0, 1, 2, ..., and STOP as soon as the requested test(s)
(ineffective and/or correction) have found at least one witness -- i.e.
an (s1, s2) pair with d1 != d2 (ineffective) or, for correction, two
secret values whose Delta is a NONZERO constant across ALL swept public
backgrounds p (see --seeds) and ephemeral draws, but with DIFFERENT
constants (alpha1 != alpha2 -- the correction depends on the secret), at
ANY output position.

This is the SAME orchestrator as dist_and_test.py, with exactly one
substantive change: it collects trials via collect_dist_unicorn.py's
run_one() (the in-process Unicorn/DWARF Cortex-M4 emulator driver,
dist_tests/common/unicorn_runner.py) instead of collect_dist.py's
run_one() (which spawns a fresh qemu-system-arm + gdb-multiarch
subprocess pair per trial) -- no qemu-system-arm/gdb-multiarch install
is required to run this script.

Rationale: both ineffective_kyber.py and correction_kyber.py only answer
an EXISTENCE question -- "does there exist a disagreeing pair?" -- and
then, if verbose, characterize how many such pairs exist. Once ANY
disagreeing pair is found, the yes/no answer is already settled;
collecting and comparing the remaining secret values cannot change it.
For poly_tomsg's OpA fault at position 0, for instance, the earliest
disagreement appeared at sv=833 out of a 3329-value full sweep -- ~1665
runs (833 correct + 833 faulty, roughly) were pure overhead once the
question had already been answered, and checking EVERY output position
(not just position 0) as each new sv arrives typically finds a witness
far earlier still, since different positions can flip at very different
secret values.

This is a thin orchestrator, NOT a reimplementation: it imports run_one()
unchanged from collect_dist_unicorn.py, and decode_words()/get_buffer()/
compute_delta() unchanged from ineffective_kyber.py. None of those three
files are modified by this script or need to be -- this script only
decides WHEN to stop asking collect_dist_unicorn.py's machinery for more
data.

Resumability / replay: if a secret value's correct_sv*.json/
faulty_sv*.json already exist under --outdir (e.g. left over from an
earlier full sweep), they are loaded from disk instead of re-running a
trial. Pointing this at an already-fully-collected dist_paired directory
therefore REPLAYS the existing data in increasing sv order and reports
exactly how many trials would have been needed had early stopping been
used from the start -- with zero new trials run.

Expected directory layout (matching collect_dist_unicorn.sh / run_pipeline.sh):
    dist_tests/kyber/setup/collect_dist_unicorn.py
    dist_tests/kyber/ineffective_kyber.py
    dist_tests/kyber/early_stop_sweep_unicorn.py   <- this file

Usage:
    python3 early_stop_sweep_unicorn.py \
        --witness tests_kyber/pqcrystals_kyber768_ref_poly_tomsg/qemu_witness.json \
        --active-lengths tests_kyber/pqcrystals_kyber768_ref_poly_tomsg/active_lengths.json \
        --correct-elf correct.elf --faulty-elf opA.elf \
        --func pqcrystals_kyber768_ref_poly_tomsg --field-mod 3329 \
        --secret-buf a --secret-pos 0 \
        --outdir tests_kyber/pqcrystals_kyber768_ref_poly_tomsg/opA/dist_paired \
        --out-buf msg --active-len 32 --out-word-size 1 \
        --test both

    # Replay an already-fully-collected sweep with no new trials run, to
    # see how early stopping WOULD have kicked in:
    python3 early_stop_sweep_unicorn.py \
        --witness ... --active-lengths ... \
        --correct-elf correct.elf --faulty-elf opA.elf \
        --func pqcrystals_kyber768_ref_poly_tomsg --field-mod 3329 \
        --secret-buf a --secret-pos 0 \
        --outdir tests_kyber/pqcrystals_kyber768_ref_poly_tomsg/opA/dist_paired \
        --out-buf msg --active-len 32 --out-word-size 1 --test both
"""

import argparse
import json
import os
import sys

import numpy as np

_SETUP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "setup")
if _SETUP_DIR not in sys.path:
    sys.path.insert(0, _SETUP_DIR)
if os.path.dirname(os.path.abspath(__file__)) not in sys.path:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from collect_dist_unicorn import run_one, RunFailed, RunTimeout  # noqa: E402  (unmodified, in-process Unicorn backend)
# Same module instance collect_dist_unicorn uses (it puts the repo root on
# sys.path and exports --kyber-k before importing this).
from dist_tests.kyber.setup.distributions_unicorn import infer_field_mod, domain_values, range_values  # noqa: E402
from dist_tests.common.ineffective import IneffectiveTracker  # noqa: E402
from dist_tests.common.correction import CorrectionTracker  # noqa: E402
from ineffective_kyber import (              # noqa: E402  (unmodified)
    decode_words,
    get_buffer,
    compute_delta,
)


def load_or_collect(sval, c_path, f_path, args, seed, eph_index=0):
    """Collect via run_one() ONLY for whichever of the two files is
    missing on disk, then load and return both parsed trial JSONs. This
    is what makes the script transparently resumable/replayable: point
    it at a directory that already has some or all correct_sv*/
    faulty_sv*.json files and it will run a trial only for the ones
    still missing.
    """
    for variant, elf_path, out_path in (
        ("correct", args.correct_elf, c_path),
        ("faulty", args.faulty_elf, f_path),
    ):
        # A zero-byte or truncated file (left behind by an interrupted
        # prior run, or a concurrent writer, killed mid-write) must NOT
        # be treated as "already collected" -- os.path.exists() alone
        # can't tell a complete file from a stub, and json.load() on a
        # stub crashes the whole sweep instead of just re-collecting it.
        if os.path.exists(out_path) and os.path.getsize(out_path) > 0:
            continue
        run_one(elf_path, args.witness, args.active_lengths, args.func,
                args.bg_field_mod, seed, variant, out_path, args.machine,
                args.fixed_scalars, args.kyber_k,
                args.secret_buf, args.secret_pos, sval,
                args.secret_word_size, args.eph_secret, eph_index)
    with open(c_path) as f:
        c = json.load(f)
    with open(f_path) as f:
        fdata = json.load(f)
    return c, fdata


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--witness", required=True)
    ap.add_argument("--active-lengths", required=True)
    ap.add_argument("--correct-elf", required=True)
    ap.add_argument("--faulty-elf", required=True)
    ap.add_argument("--func", required=True)
    ap.add_argument(
        "--field-mod", type=int, default=256,
        help="cap on the NUMBER of secret values swept -- only reached in "
             "the worst case where no hit is ever found. The values are "
             "taken from the secret buffer's own distribution range "
             "(0 first, the rest spread across it), not 0..N-1.",
    )
    ap.add_argument("--kyber-k", type=int, default=3, choices=(2, 3, 4))
    ap.add_argument("--outdir", required=True)
    ap.add_argument("--machine", default="mps2-an386")
    ap.add_argument("--fixed-scalars", default="")
    ap.add_argument("--eph-secret", default="",
                    help="comma-separated EPHEMERAL-secret buffers (from "
                         "the function's \"eph_secret\" json entry): not "
                         "public, so never fixed with the background -- "
                         "sampled from their own distribution as --eph-draws "
                         "draws r_j, independent of the public seeds; every "
                         "seed is run with every draw, same value for "
                         "correct/faulty and for every swept secret value.")
    ap.add_argument("--eph-draws", type=int, default=4,
                    help="J, the number of ephemeral draws r_0..r_{J-1} "
                         "(only with --eph-secret; otherwise J = 1). The "
                         "ineffective test requires s1 ineffective and s2 "
                         "effective on all J draws for every public seed; "
                         "the correction test requires each witnessing "
                         "secret's alpha constant on every (p, r), with the "
                         "two secrets' constants differing. Draw j > 0 of a seed is stored in "
                         "<seed dir>/eph<j>/. Default: %(default)s")
    ap.add_argument("--secret-buf", required=True)
    ap.add_argument("--secret-pos", type=int, required=True)
    ap.add_argument(
        "--secret-word-size", type=int, default=1, choices=[1, 2],
        help="word size (in bytes) the override at --secret-pos is "
             "encoded with -- matches driver_dist.py's word-aware "
             "GDB_DRIVER_OVERRIDE_WORD_SIZE / collect_dist_unicorn.py's "
             "run_one() 'word_size' parameter. 1: byte-oriented override "
             "(the original behavior). 2: --secret-pos is a "
             "COEFFICIENT/word index, not a byte offset, and the "
             "override value is encoded as a signed int16_t -- use this "
             "for an R_q-shaped secret buffer (Kyber poly.coeffs) so a "
             "full coefficient is forced to an explicit value rather "
             "than just its low byte. Default: %(default)s",
    )
    ap.add_argument(
        "--secret-range", default="",
        help="'lo,hi': sweep the secret value over [lo, hi] (inclusive, as "
             "the signed coefficient value) instead of the secret buffer's "
             "distribution range. For a function whose input coefficients "
             "are not in [0, q), e.g. poly_tomsg, which receives poly_reduce's "
             "centered output in [-(q-1)/2, (q-1)/2] (kyber.json "
             "\"secret-range\"). Needs --secret-word-size 2.",
    )
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument(
        "--seeds", type=int, nargs="+", default=None,
        help="public-background seeds p used by the CORRECTION test "
             "(exists s1,s2,alpha1,alpha2 != 0: for all p,r Delta(s1)=alpha1, "
             "Delta(s2)=alpha2, alpha1 != alpha2). Default: "
             "just --seed, which makes 'for all p' vacuous -- pass >= 2. "
             "The first seed (or --seed if --seeds is omitted) is also "
             "the one used by the ineffective test and stores its files "
             "directly in --outdir; every other seed p stores its files "
             "in --outdir/seed<p>/.",
    )

    ap.add_argument("--out-buf", required=True)
    ap.add_argument(
        "--active-len", type=int, required=True,
        help="active length in BYTES, converted internally via "
             "--out-word-size (matches ineffective_kyber.py's convention)",
    )
    ap.add_argument("--out-word-size", type=int, default=1, choices=[1, 2, 4])
    ap.add_argument(
        "--diff-mode", choices=["xor", "mod-sub"], default="xor",
        help="used only for the CORRECTION test's VALUE comparison -- the "
             "ineffective test's delta==0 check is diff-mode-independent "
             "(co==fo iff delta==0 under either mode), so it is computed "
             "directly here as an elementwise equality rather than via "
             "compute_delta().",
    )
    ap.add_argument("--modulus", type=int, default=3329)

    ap.add_argument(
        "--test", choices=["ineffective", "correction", "both"],
        default="both",
    )
    ap.add_argument(
        "--require", choices=["any", "all"], default="all",
        help="only relevant with --test both: stop as soon as ANY "
             "requested test finds a hit ('any'), or wait until EVERY "
             "requested test has found at least one hit ('all', default, "
             "so a single sweep answers both questions)",
    )
    args = ap.parse_args()

    os.makedirs(args.outdir, exist_ok=True)

    # --field-mod caps the NUMBER of secret values swept; the values
    # themselves come from the secret buffer's own distribution range
    # (domain_values), not 0..field_mod-1. Background fill for buffers with
    # no recognised distribution keeps the secret's natural field-mod, so a
    # cap doesn't also narrow the public inputs.
    with open(args.witness) as f:
        secret_dist = json.load(f)["layout"].get(args.secret_buf, {}).get("distribution")
    args.bg_field_mod = infer_field_mod(secret_dist)
    if args.secret_range:
        lo, hi = (int(v) for v in args.secret_range.split(","))
        if args.secret_word_size != 2 and (lo < 0 or hi > 255):
            ap.error("--secret-range outside [0, 255] needs --secret-word-size 2")
        sweep_values = range_values(lo, hi, args.field_mod)
        print(f"[i] secret range [{lo}, {hi}] (from --secret-range), "
              f"{len(sweep_values)} value(s) swept")
    else:
        sweep_values = domain_values(secret_dist, args.field_mod,
                                     args.secret_word_size)
    active_len_words = args.active_len // args.out_word_size
    seeds = args.seeds if args.seeds else [args.seed]
    primary_seed = seeds[0]
    if args.test != "ineffective" and len(seeds) < 2:
        print("[!] --seeds has fewer than 2 public backgrounds: 'for all p' "
              "is vacuous, so every s trivially satisfies the correction "
              "test.", file=sys.stderr)

    want_ineffective = args.test in ("ineffective", "both")
    want_correction = args.test in ("correction", "both")

    # Grid sample: every public seed p_k x every ephemeral draw r_j (J = 1
    # without --eph-secret). Ineffective test:
    #   forall p exists s1,s2: (forall r Delta(s1)=0) and (forall r Delta(s2)!=0)
    # -- a pair on EVERY seed (may differ per seed), each constant over all
    # J draws. See dist_tests/common/ineffective.py.
    n_eph = args.eph_draws if args.eph_secret else 1
    if args.eph_secret and n_eph < 2:
        print("[!] --eph-secret with --eph-draws < 2: 'forall r' is "
              "vacuous (one ephemeral draw).", file=sys.stderr)
    grid = [(p, j) for p in seeds for j in range(n_eph)]   # seed-major
    ineff_tracker = IneffectiveTracker(active_len_words, len(seeds))
    corr_tracker = CorrectionTracker(active_len_words)

    ineffective_hit = None  # (pos, [(sv_ineffective, sv_effective), ...])
    correction_hit = None   # (pos, s1, alpha1, s2, alpha2)

    n_collected = 0
    n_reused = 0

    for idx, sval in enumerate(sweep_values):
        trials = {}   # (seed, eph draw) -> (co, fo)
        already_present = True
        failed = False
        for p, j in grid:
            pdir = args.outdir if p == primary_seed else \
                os.path.join(args.outdir, f"seed{p}")
            if j > 0:
                pdir = os.path.join(pdir, f"eph{j}")
            os.makedirs(pdir, exist_ok=True)
            c_path = os.path.join(pdir, f"correct_sv{idx:03d}.json")
            f_path = os.path.join(pdir, f"faulty_sv{idx:03d}.json")
            already_present &= os.path.exists(c_path) and os.path.exists(f_path)
            try:
                c, fdata = load_or_collect(sval, c_path, f_path, args, p, j)
            except RunTimeout as e:
                # Not skippable: a hanging ELF hangs for every sv. Abort
                # this ELF so the caller moves on to the next one. The
                # marker below is what generic_tests_plot.py looks for.
                print(f"[!] sv={sval} seed={p} eph={j}: {e}", file=sys.stderr)
                print("[RESULT] aborted: subprocess.TimeoutExpired -- "
                      "emulation timed out, moving on to the next ELF")
                sys.exit(124)
            except RunFailed as e:
                print(f"[!] sv={sval} seed={p} eph={j}: collection failed, "
                      f"skipping sv.\n{e}", file=sys.stderr)
                failed = True
                break
            trials[(p, j)] = tuple(
                np.asarray(
                    decode_words(get_buffer(d, args.out_buf),
                                 args.out_word_size),
                    dtype=np.int64,
                )[:active_len_words]
                for d in (c, fdata)
            )
        if failed:
            continue
        if already_present:
            n_reused += 1
        else:
            n_collected += 1

        co, fo = trials[(primary_seed, 0)]

        # Diff-mode-independent: xor(a,b)==0 iff a==b, so a plain
        # elementwise equality check IS the ineffective test regardless
        # of --diff-mode (matching the note already in ineffective_kyber.py
        # and correction_kyber.py's docstrings that both modes agree
        # exactly on whether y1==y2).
        eq = (co == fo)
        deltas = [compute_delta(trials[key][0], trials[key][1], args.diff_mode,
                                args.modulus) for key in grid]

        # Safety clamp: --active-len may exceed the OUTPUT buffer's real
        # decoded length (e.g. it was derived from a different buffer, or
        # simply overestimated) -- co/fo are already truncated to
        # active_len_words above via [:active_len_words], so len(eq) is
        # the true usable position count for THIS trial. Iterating the
        # raw active_len_words instead would index past the end of eq/
        # delta once a trial's real output is shorter than requested.
        n_pos = min([active_len_words, len(eq)] + [len(d) for d in deltas])
        if n_pos < active_len_words and idx == 0:
            print(
                f"[!] --active-len ({active_len_words} words) exceeds "
                f"output buffer '{args.out_buf}''s actual decoded length "
                f"({n_pos} words); clamping position range to {n_pos}.",
                file=sys.stderr,
            )

        if want_ineffective and ineffective_hit is None:
            ineff_tracker.update(
                sval,
                np.stack([np.stack([(trials[(p, j)][0] == trials[(p, j)][1])[:n_pos]
                                    for j in range(n_eph)])
                          for p in seeds]),            # (K, J, n_pos)
            )
            h = ineff_tracker.hit()
            if h is not None:
                pos, wit = h
                ineffective_hit = (pos, wit)
                print(f"[+] INEFFECTIVE hit at pos {pos}: a pair exists on "
                      f"each of {len(seeds)} public seeds {seeds}, constant "
                      f"over {n_eph} ephemeral draw(s): "
                      + ", ".join(f"p={p}: s1={a} (ineffective) vs "
                                  f"s2={b} (effective)"
                                  for p, (a, b) in zip(seeds, wit)))

        if want_correction and correction_hit is None:
            # exists s1,s2,alpha1,alpha2: forall r,p Delta(s1)=alpha1 and
            # Delta(s2)=alpha2, both nonzero and alpha1 != alpha2 -- the
            # fault's constant divergence DEPENDS on the secret. Feed this
            # secret value's Delta over all B=K*J backgrounds (clamped to the
            # real decoded length n_pos); the tracker fires when a second
            # secret's constant nonzero alpha disagrees with an earlier one.
            corr_tracker.update(sval, np.stack([d[:n_pos] for d in deltas]))
            h = corr_tracker.hit()
            if h is not None:
                pos, s1, a1, s2, a2 = h
                correction_hit = h
                print(f"[+] CORRECTION hit at pos {pos}: Delta is a constant "
                      f"nonzero alpha across {len(seeds)} public seed(s) "
                      f"{seeds} x {n_eph} ephemeral draw(s), but the constant "
                      f"depends on the secret: s1={s1} (alpha1={a1}) vs "
                      f"s2={s2} (alpha2={a2})")

        found = []
        if want_ineffective:
            found.append(ineffective_hit is not None)
        if want_correction:
            found.append(correction_hit is not None)
        stop = any(found) if args.require == "any" else all(found)
        if stop:
            print(f"[i] stopping sweep at sv={sval}: "
                  f"{idx + 1} secret values examined "
                  f"({n_collected} newly collected, {n_reused} reused from "
                  f"disk), out of a possible {args.bg_field_mod} -- "
                  f"{100 * (idx + 1) / args.bg_field_mod:.1f}% of the full "
                  f"sweep.")
            break
    else:
        print(f"[i] swept {len(sweep_values)} secret value(s) spread over "
              f"[{min(sweep_values)}, {max(sweep_values)}] "
              f"({n_collected} newly collected, {n_reused} reused from "
              f"disk) without satisfying --require={args.require} for "
              f"--test={args.test}")

    print()
    if want_ineffective:
        if ineffective_hit:
            pos, wit = ineffective_hit
            sv_in, sv_eff = wit[0]
            print(f"[RESULT] ineffective test: DETECTED at pos {pos} "
                  f"(s1={sv_in} ineffective, s2={sv_eff} effective; "
                  f"pair on each of {len(seeds)} public seeds, constant "
                  f"over {n_eph} ephemeral draw(s))")
        else:
            print("[RESULT] ineffective test: no disagreement found "
                  "in range swept")
    if want_correction:
        if correction_hit:
            pos, s1, a1, s2, a2 = correction_hit
            print(f"[RESULT] correction test: SATISFIED at pos {pos} "
                  f"(secret-dependent constant: s1={s1} alpha1={a1} vs "
                  f"s2={s2} alpha2={a2}, each a nonzero Delta constant over "
                  f"all {len(seeds)} swept p x {n_eph} ephemeral draw(s))")
        else:
            print("[RESULT] correction test: no two secrets with differing "
                  "constant nonzero Delta found in range swept")


if __name__ == "__main__":
    main()
