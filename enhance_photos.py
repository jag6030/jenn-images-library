"""
Jenn Gabel Photo Enhancer -- color correction for phone shots
--------------------------------------------------------------
Brightens shaded houses, clears haze, and brings up dull greens, brick and
flowers. It changes light and color only: nothing in the picture is redrawn.

WHERE IT FITS:
  1. Copy originals into            library\\enhance
  2. Run this script
  3. Pick up the results from       library\\enhanced
  4. Crop / retouch in Affinity, export to library\\upload,
     then run upload_to_cloudinary.py as usual

Run it on the ORIGINAL photo, before cropping and before any text is added.
Originals are never changed. A before/after picture for each photo goes in
library\\enhanced\\_compare.

SETUP (once per computer):
  python -m pip install opencv-python numpy Pillow

USAGE:
  python enhance_photos.py                  # normal look
  python enhance_photos.py --level soft     # lighter touch
  python enhance_photos.py --level strong   # for very dull or dark photos
  python enhance_photos.py --redo           # redo photos already enhanced
"""

import argparse
import io
import sys
from pathlib import Path

try:
    import cv2
    import numpy as np
    from PIL import Image, ImageCms, ImageOps
except ImportError as e:
    sys.exit(f"Missing package ({e.name}). Run:\n"
             f"  python -m pip install opencv-python numpy Pillow")

# ---------------- CONFIG ----------------
LIBRARY = Path(r"D:\project-images\1-re-images\library")
IN_DIR = LIBRARY / "enhance"
OUT_DIR = LIBRARY / "enhanced"
JPEG_QUALITY = 95
EXTENSIONS = {".jpg", ".jpeg", ".png"}

# open: brighten shaded areas | contrast | clarity: clear haze
# vibrance: lift muted color | reds: brick and flowers | warmth
LEVELS = {
    "soft":   dict(open=0.35, contrast=0.18, clarity=0.07, vibrance=0.40, reds=0.12, warmth=2.0),
    "normal": dict(open=0.65, contrast=0.30, clarity=0.12, vibrance=0.70, reds=0.25, warmth=4.0),
    "strong": dict(open=0.95, contrast=0.36, clarity=0.16, vibrance=0.95, reds=0.35, warmth=4.5),
}
# ----------------------------------------

SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))


def load_srgb(path):
    """Opens a photo the right way up and in sRGB, so web colors match."""
    img = Image.open(path)
    icc = img.info.get("icc_profile")
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        white = Image.new("RGBA", img.size, "white")
        img = Image.alpha_composite(white, img)
    img = img.convert("RGB")
    if icc:
        try:
            img = ImageCms.profileToProfile(
                img, ImageCms.ImageCmsProfile(io.BytesIO(icc)), SRGB,
                outputMode="RGB")
        except ImageCms.PyCMSError:
            pass  # unreadable profile: treat as sRGB
    return np.array(img)


def enhance(rgb, s):
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB)
    h, w = lab.shape[:2]
    light = lab[..., 0].astype(np.float32) / 255

    # Smooth map of where the photo is dark, made small so the result looks
    # the same whatever the photo's size.
    scale = 640 / max(h, w)
    small_size = (max(1, round(w * scale)), max(1, round(h * scale)))
    small = cv2.resize(lab[..., 0], small_size, interpolation=cv2.INTER_AREA)
    small = cv2.bilateralFilter(small, 0, 30, 640 / 28)
    area = cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)
    area = area.astype(np.float32) / 255

    # Open up shaded areas; bright areas are left alone.
    lift = 1 + s["open"] * np.clip((0.72 - area) / 0.5, 0, 1)
    light = 1 - (1 - light) ** lift

    # Set black and white points. Limited, so fog, snow or a photo that is
    # meant to be soft isn't forced into harsh contrast.
    lo, hi = np.percentile(light[::4, ::4], [0.6, 99.5])
    lo, hi = min(lo * 0.9, 0.12), max(hi, 0.80)
    light = np.clip((light - lo) / (hi - lo), 0, 1)
    light = light - s["contrast"] * np.sin(2 * np.pi * light) / (2 * np.pi)

    # Clarity: a little extra local contrast to cut haze.
    base = cv2.resize(light, small_size, interpolation=cv2.INTER_AREA)
    base = cv2.GaussianBlur(base, (0, 0), 640 / 60)
    base = cv2.resize(base, (w, h), interpolation=cv2.INTER_LINEAR)
    light = np.clip(light + s["clarity"] * (light - base), 0, 1)

    # Vibrance: muted color gets the boost, vivid color and true grays don't.
    a = lab[..., 1].astype(np.float32) - 128
    b = lab[..., 2].astype(np.float32) - 128
    chroma = np.sqrt(a * a + b * b)
    gain = 1 + s["vibrance"] * np.exp(-((chroma / 45) ** 2)) * np.clip(chroma / 8, 0, 1)
    vivid_guard = np.clip((75 - chroma) / 30, 0, 1)
    gain += s["reds"] * np.clip((a - 8) / 15, 0, 1) * vivid_guard

    # Warmth: skipped when the photo is already warm (sunset, indoor lamps).
    warm = s["warmth"] * float(np.clip((22 - b[::4, ::4].mean()) / 12, 0, 1))

    out = np.empty((h, w, 3), np.float32)
    out[..., 0] = light * 255
    out[..., 1] = 128 + a * gain + 0.15 * warm
    out[..., 2] = 128 + b * gain + warm * (1 - 0.5 * light)
    out = np.clip(out, 0, 255).round().astype(np.uint8)
    return cv2.cvtColor(out, cv2.COLOR_LAB2RGB)


def save_jpg(rgb, path, quality=JPEG_QUALITY):
    # Saved without the phone's hidden data, which can include GPS location.
    Image.fromarray(rgb).save(path, "JPEG", quality=quality, subsampling=0,
                              icc_profile=SRGB.tobytes())


def save_compare(before, after, path):
    h, w = before.shape[:2]
    size = (900, max(1, round(h * 900 / w)))
    pair = [cv2.resize(x, size, interpolation=cv2.INTER_AREA) for x in (before, after)]
    gap = np.full((size[1], 12, 3), 255, np.uint8)
    save_jpg(np.hstack([pair[0], gap, pair[1]]), path, 88)


def main():
    p = argparse.ArgumentParser(description="Color-correct phone photos.")
    p.add_argument("--level", choices=LEVELS, default="normal")
    p.add_argument("--redo", action="store_true", help="redo photos already enhanced")
    p.add_argument("--in", dest="in_dir", type=Path, default=IN_DIR)
    p.add_argument("--out", dest="out_dir", type=Path, default=OUT_DIR)
    args = p.parse_args()

    args.in_dir.mkdir(parents=True, exist_ok=True)
    compare_dir = args.out_dir / "_compare"
    compare_dir.mkdir(parents=True, exist_ok=True)

    photos = sorted(f for f in args.in_dir.iterdir()
                    if f.is_file() and f.suffix.lower() in EXTENSIONS)
    if not photos:
        print(f"No photos found. Copy JPG or PNG originals into:\n  {args.in_dir}")
        return

    print(f"Found {len(photos)} photo(s). Level: {args.level}\n")
    done = skipped = failed = 0
    used = {}
    for f in photos:
        out = args.out_dir / f"{f.stem}.jpg"
        if out.name.lower() in used:
            print(f"  SKIPPED  {f.name}: same name as {used[out.name.lower()]}. Rename one.")
            skipped += 1
            continue
        used[out.name.lower()] = f.name
        if out.exists() and not args.redo:
            print(f"  skipped  {f.name}: already enhanced (use --redo to redo it)")
            skipped += 1
            continue
        try:
            before = load_srgb(f)
            after = enhance(before, LEVELS[args.level])
            save_jpg(after, out)
            save_compare(before, after, compare_dir / f"{f.stem}-compare.jpg")
        except Exception as e:
            print(f"  FAILED   {f.name}: {e}")
            failed += 1
            continue
        h, w = after.shape[:2]
        note = "  (under 2160 wide: too small for the largest size)" if w < 2160 and w >= h else ""
        print(f"  done     {f.name}  {w}x{h}{note}")
        done += 1

    print(f"\n{done} enhanced, {skipped} skipped, {failed} failed.")
    print(f"Results: {args.out_dir}\nBefore/after: {compare_dir}")


if __name__ == "__main__":
    main()
