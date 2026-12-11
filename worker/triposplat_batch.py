#!/usr/bin/env python
"""TripoSplat-only batch runner (solo — no Pixal3D / no 200-view COLMAP render).

Processes every image under <root>/inbox/ through TripoSplat at the T2 production
default (guidance_scale 4.5, 393,216 Gaussians), at ONE OR MORE seeds, writes
    <root>/datasets/<slug>/<slug>_s<seed>_<N>.ply   (+ _input.webp, + .splat if --splat)
then moves the source image to <root>/completed/ (failures -> <root>/failed/).

MULTI-SEED: --seeds 42,222,111,333,444 runs 5 seeds per image (Pixal3D-style
variance), model loaded once, preprocess/encode reused per image. One .ply per
(image, seed). Default --seeds 42 = single seed (back-compat).

ONE-SHOT: loads the model once, processes all inbox images, exits. No daemon.
Re-runnable: skips (image, seed) outputs that already exist. 393,216 > run()'s
262,144 cap, so we drive the pipeline manually (encode -> sample_latent ->
decode_latent), the sweep-proven path.
"""
from __future__ import annotations
import argparse, random, shutil, sys, time
from pathlib import Path

import torch

VALID = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
DEFAULT_SEED = 42          # TripoSplat production default (anchor for random sets)
MAX_SEEDS = 8

def slug_for(stem: str) -> str:
    s = "".join(c if c.isalnum() or c in "-_" else "_" for c in stem)
    return s[:60].strip("_") or "unnamed"

def build_seed_list(count: int, anchor: int = DEFAULT_SEED) -> list[int]:
    """anchor seed + (count-1) unique random seeds (logged; also in each filename)."""
    seeds = [anchor]; rng = random.Random()
    while len(seeds) < count:
        s = rng.randint(0, 999_999)
        if s not in seeds:
            seeds.append(s)
    return seeds

def interactive_select_seeds() -> list[int]:
    """Pixal3D-style prompt: default only / default + randoms / specific seeds."""
    print("\nTripoSplat seeds:")
    print(f"  1         = default seed only ({DEFAULT_SEED})")
    print(f"  2-{MAX_SEEDS}       = default + (N-1) RANDOM seeds")
    print(f"  <list>    = SPECIFIC seeds, comma-separated   (e.g. 222,42,838383)")
    while True:
        s = input("Select [default 1]: ").strip()
        if not s:
            return [DEFAULT_SEED]
        if "," in s:
            try:
                seeds = [int(x) for x in s.split(",") if x.strip()]
                if seeds:
                    return seeds
            except ValueError:
                pass
            print("  couldn't parse that seed list — try again"); continue
        try:
            v = int(s)
        except ValueError:
            print("  enter a number (1-8) or a comma list of seeds"); continue
        if 1 <= v <= MAX_SEEDS:
            seeds = build_seed_list(v)
            print(f"  -> {v} seed(s): {seeds}")
            return seeds
        return [v]   # a single number > MAX_SEEDS = one specific seed

def main() -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--root", required=True,
                   help="TripoSplat hot-folder (contains inbox/ datasets/ completed/ failed/)")
    p.add_argument("--triposplat-repo", default=str(Path.home() / "projects" / "TripoSplat"))
    p.add_argument("--num-gaussians", type=int, default=393216)
    p.add_argument("--guidance-scale", type=float, default=4.5)
    p.add_argument("--seeds", default="",
                   help="comma list of seeds (non-interactive). If omitted, prompts interactively.")
    p.add_argument("--splat", action="store_true",
                   help="also write a browser-viewable .splat (default: .ply only)")
    args = p.parse_args()

    if args.seeds.strip():
        seeds = [int(s) for s in args.seeds.split(",") if s.strip()]
    else:
        seeds = interactive_select_seeds()

    root = Path(args.root)
    inbox, ds, comp, failed = root/"inbox", root/"datasets", root/"completed", root/"failed"
    for d in (inbox, ds, comp, failed):
        d.mkdir(parents=True, exist_ok=True)

    imgs = [f for f in sorted(inbox.rglob("*"))
            if f.is_file() and f.suffix.lower() in VALID and ":Zone.Identifier" not in f.name]
    if not imgs:
        print(f"[triposplat] no images in {inbox} — drop some in and re-run.")
        return 0

    repo = Path(args.triposplat_repo).expanduser(); ckpts = repo / "ckpts"
    if not (ckpts / "diffusion_models" / "triposplat_fp16.safetensors").exists():
        print(f"[triposplat] FAIL: TripoSplat weights not found under {ckpts}")
        return 1

    n = args.num_gaussians
    print(f"[triposplat] {len(imgs)} image(s) x {len(seeds)} seed(s) {seeds} = "
          f"{len(imgs)*len(seeds)} splats | tier T2: cfg={args.guidance_scale} count={n} "
          f"| ply{'+splat' if args.splat else ' only'}", flush=True)

    sys.path.insert(0, str(repo))
    from triposplat import TripoSplatPipeline  # noqa: E402
    print("[triposplat] loading pipeline…", flush=True)
    pipe = TripoSplatPipeline(
        ckpt_path              = str(ckpts / "diffusion_models/triposplat_fp16.safetensors"),
        decoder_path           = str(ckpts / "vae/triposplat_vae_decoder_fp16.safetensors"),
        dinov3_path            = str(ckpts / "clip_vision/dino_v3_vit_h.safetensors"),
        flux2_vae_encoder_path = str(ckpts / "vae/flux2-vae.safetensors"),
        rmbg_path              = str(ckpts / "background_removal/birefnet.safetensors"),
        device                 = "cuda",
    )

    ok = fail = skip = 0
    for i, img in enumerate(imgs, 1):
        slug = slug_for(img.stem); out = ds / slug
        try:
            out.mkdir(parents=True, exist_ok=True)
            prepared = pipe.preprocess_image(str(img), erode_radius=1)   # seed-independent → once/image
            prepared.save(str(out / f"{slug}_input.webp"))
            for seed in seeds:
                outply = out / f"{slug}_s{seed}_{n}.ply"
                if outply.exists():
                    print(f"[{i}/{len(imgs)}] {slug} seed={seed}  SKIP (done)", flush=True); skip += 1; continue
                t0 = time.time()
                gen = torch.Generator(device=pipe._device).manual_seed(seed)
                cond = pipe.encode_image(prepared, generator=gen)
                o = pipe.sample_latent(cond, steps=20, guidance_scale=args.guidance_scale,
                                       shift=3.0, generator=gen, show_progress=False)
                g = pipe.decode_latent(o["latent"], num_gaussians=n)
                g.save_ply(str(outply))
                if args.splat:
                    g.save_splat(str(out / f"{slug}_s{seed}_{n}.splat"))
                print(f"[{i}/{len(imgs)}] {slug} seed={seed}  OK ({time.time()-t0:.1f}s)", flush=True); ok += 1
            dst = comp / img.name
            if dst.exists(): dst = comp / f"{slug}_{img.name}"
            shutil.move(str(img), str(dst))
        except Exception as e:
            print(f"[{i}/{len(imgs)}] FAIL {slug}: {type(e).__name__}: {e}", flush=True)
            try: shutil.move(str(img), str(failed / img.name))
            except Exception: pass
            fail += 1

    print(f"[triposplat] done: {ok} splats, {fail} failed images, {skip} skipped  ->  {ds}", flush=True)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
