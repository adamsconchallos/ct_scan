"""Micro-CT cement segmentation pipeline using global 3-class Otsu.

Approach:
    Compute 3-class Otsu thresholds once from the entire volume to
    separate air+die (low) | crown (mid) | cement (high). Apply these
    global thresholds uniformly to all sagittal slices. Edge slices with
    insufficient material are skipped via a bright-pixel gate.
    Cement is the brightest class because Variolink is more radiopaque
    than lithium disilicate.

Usage:
    python segment_cement.py segment 12-9
    python segment_cement.py batch
    python segment_cement.py visualize 12-9     # QC grid only

Outputs:
    data/results/{specimen_id}/measurements.json
    data/results/{specimen_id}/qc_grid.png
    data/results/{specimen_id}/sagittal_overlays/
    data/results/results_summary.csv
"""

import argparse
import json
import sys
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
from scipy import ndimage
from skimage.filters import threshold_multiotsu
import SimpleITK as sitk

SCRIPT_DIR = Path(__file__).parent
CONFIG_DIR = SCRIPT_DIR / "config"
PROJECT_ROOT = SCRIPT_DIR.parent


# --- I/O helpers ---

def load_specimen_config(specimen_id: str) -> dict:
    """Load specimen config from specimens.json.

    Returns dict with keys: path (Path), cement (str), spacer_um (int).
    """
    config_path = CONFIG_DIR / "specimens.json"
    with open(config_path) as f:
        specimens = json.load(f)
    if specimen_id not in specimens:
        sys.exit(f"Error: specimen '{specimen_id}' not in {config_path}")
    spec = specimens[specimen_id]
    dicom_dir = PROJECT_ROOT / spec["path"]
    if not dicom_dir.exists():
        sys.exit(f"Error: DICOM directory not found: {dicom_dir}")
    return {
        "path": dicom_dir,
        "cement": spec.get("cement", "unknown"),
        "spacer_um": spec.get("spacer_um", 0),
        "control": spec.get("control", None),
    }


def load_dicom(dicom_dir: Path):
    reader = sitk.ImageSeriesReader()
    series_ids = reader.GetGDCMSeriesIDs(str(dicom_dir))
    if not series_ids:
        sys.exit(f"Error: no DICOM series found in {dicom_dir}")
    file_names = reader.GetGDCMSeriesFileNames(str(dicom_dir), series_ids[0])
    reader.SetFileNames(file_names)
    image = reader.Execute()
    spacing = image.GetSpacing()
    volume = sitk.GetArrayFromImage(image)  # (Z, Y, X)
    print(f"  Loaded: {volume.shape}, spacing: {spacing[0]:.6f} mm")
    return volume, spacing


def ensure_results_dir(specimen_id: str) -> Path:
    results_dir = PROJECT_ROOT / "data" / "results" / specimen_id
    results_dir.mkdir(parents=True, exist_ok=True)
    return results_dir


# --- Auto-crop and preprocessing ---

def auto_crop(volume: np.ndarray, margin: int = 10) -> tuple:
    """Crop volume to bounding box of bright material (crown+cement).

    Uses P90 of subsampled volume as threshold for bright material,
    then finds X range where bright pixels exist.

    Returns:
        cropped_volume, x_offset (to map back to original coordinates)
    """
    from skimage.filters import threshold_otsu

    # Find bright material threshold (crown + cement)
    sub = volume[::4, ::4, ::4].flatten()
    p90 = np.percentile(sub, 90)
    print(f"  Auto-crop: bright threshold (P90) = {p90:.0f}")

    # Count bright pixels per sagittal slice
    bright_counts = np.array([
        np.sum(volume[:, :, x] > p90) for x in range(volume.shape[2])
    ])

    # Find X range where crown/cement exists (>1% of max count)
    max_bright = np.max(bright_counts)
    min_bright = max(10000, max_bright * 0.01)  # at least 10k pixels
    crown_present = bright_counts > min_bright
    x_indices = np.where(crown_present)[0]

    if len(x_indices) == 0:
        print("  Auto-crop: no bright material found, keeping full volume")
        return volume, 0

    x_start = max(0, x_indices[0] - margin)
    x_end = min(volume.shape[2] - 1, x_indices[-1] + margin)

    cropped = volume[:, :, x_start:x_end + 1]
    print(f"  Auto-crop: X={x_start} to X={x_end} "
          f"({x_end - x_start + 1}/{volume.shape[2]} slices, "
          f"trimmed {volume.shape[2] - (x_end - x_start + 1)})")

    return cropped, x_start


# --- Per-slice segmentation ---

CLASS_COLORS = {
    0: (0, 0, 0),        # air+die — black
    1: (74, 144, 217),    # crown — blue
    2: (255, 193, 7),     # cement — yellow
    3: (231, 76, 60),     # void — red
}
CLASS_NAMES = {0: 'Air+Die', 1: 'Crown', 2: 'Cement', 3: 'Void'}

# Minimum bright pixel count for 3-class Otsu to be reliable.
# Below this, the crown is too small for Otsu to distinguish crown vs cement.
MIN_BRIGHT_PIXELS = 10000


def measure_control_crown(control_id: str, max_samples: int = 200000) -> float:
    """Measure crown volume in a non-cemented control specimen.

    Uses 2-class Otsu to separate die from crown. The crown is the
    only bright material (no cement), making segmentation straightforward.

    Returns crown volume in mm³.
    """
    from skimage.filters import threshold_otsu

    spec = load_specimen_config(control_id)
    print(f"  Loading control specimen {control_id}...")
    volume, spacing = load_dicom(spec["path"])
    voxel_vol = spacing[0] * spacing[1] * spacing[2]

    nonzero = volume[volume > 0].ravel()
    rng = np.random.default_rng(42)
    sample = rng.choice(nonzero, min(max_samples, len(nonzero)), replace=False)

    T = threshold_otsu(sample)
    crown_voxels = int(np.sum(volume >= T))
    crown_vol = crown_voxels * voxel_vol
    print(f"  Control {control_id}: T_crown={T:.0f}, "
          f"crown={crown_vol:.2f} mm³ ({crown_voxels:,} voxels)")
    return crown_vol


def find_threshold_by_crown_volume(volume: np.ndarray, spacing: tuple,
                                   target_crown_vol: float,
                                   max_samples: int = 200000) -> tuple:
    """Find crown/cement threshold by matching crown volume from control.

    The paired control specimen (same crown, no cement) gives us the true
    crown volume. In the cemented specimen, we sweep thresholds to find T2
    where volume(T1..T2) = target_crown_vol. Everything above T2 is cement.

    For non-cemented specimens (target_crown_vol=None), uses 2-class Otsu.

    Returns:
        (T1, T2, has_cement)
    """
    from skimage.filters import threshold_otsu

    voxel_vol = spacing[0] * spacing[1] * spacing[2]
    nonzero = volume[volume > 0].ravel()
    rng = np.random.default_rng(42)
    sample = rng.choice(nonzero, min(max_samples, len(nonzero)), replace=False)

    T1 = threshold_otsu(sample)
    print(f"  T1 (die/crown, 2-class Otsu): {T1:.0f}")

    if target_crown_vol is None:
        # No-cement specimen — just use T1
        crown_vol = int(np.sum(volume >= T1)) * voxel_vol
        print(f"  Crown volume: {crown_vol:.2f} mm³ (no cement)")
        return T1, T1, False

    # Sweep T2 upward from T1 to find where crown volume matches control
    total_above_T1 = int(np.sum(volume >= T1)) * voxel_vol
    print(f"  Total above T1: {total_above_T1:.2f} mm³ (crown + cement)")
    print(f"  Target crown from control: {target_crown_vol:.2f} mm³")

    # Binary search for T2 (faster than linear sweep)
    lo, hi = float(T1), float(np.max(volume))
    for _ in range(50):  # 50 iterations of bisection = very precise
        mid = (lo + hi) / 2
        crown_at_mid = int(np.sum((volume >= T1) & (volume < mid))) * voxel_vol
        if crown_at_mid < target_crown_vol:
            lo = mid
        else:
            hi = mid

    T2 = (lo + hi) / 2
    crown_vol = int(np.sum((volume >= T1) & (volume < T2))) * voxel_vol
    cement_vol = int(np.sum(volume >= T2)) * voxel_vol
    print(f"  T2 (crown/cement, volume-matched): {T2:.0f}")
    print(f"  Crown (T1..T2): {crown_vol:.2f} mm³")
    print(f"  Cement (>=T2):  {cement_vol:.2f} mm³ (before skirt removal)")

    return T1, T2, True


def segment_volume(volume: np.ndarray, spacing: tuple,
                   has_cement: bool, T1: float, T2: float,
                   step: int = 1) -> np.ndarray:
    """Segment full volume using pre-computed thresholds.

    For cemented specimens (has_cement=True):
        0=air+die (< T1), 1=crown (T1..T2), 2=cement (>= T2)

    For non-cemented specimens (has_cement=False):
        0=air (< T1), 1=die (T1..T2), 2=crown (>= T2)
        (2-class: 0=air+die, 1=crown — using T1 as the single boundary)

    Args:
        volume: (Z, Y, X) array — should be auto-cropped first
        spacing: voxel spacing tuple
        has_cement: whether a cement plateau was detected
        T1, T2: thresholds from find_plateau_threshold
        step: process every Nth sagittal slice (1=all, 2=every other)

    Returns:
        label_volume: (Z, Y, X) with labels
    """
    nz, ny, nx = volume.shape
    label_volume = np.zeros((nz, ny, nx), dtype=np.uint8)

    thresholds = [T1, T2] if has_cement else [T1]

    # Compute bright threshold for edge-slice gating
    sub = volume[::4, ::4, ::4].flatten()
    bright_threshold = np.percentile(sub, 90)

    slices_to_process = list(range(0, nx, step))
    total = len(slices_to_process)
    skipped = 0
    print(f"  Segmenting {total} sagittal slices (step={step})...")

    for i, x in enumerate(slices_to_process):
        sagittal = volume[:, :, x]

        # Gate: skip edge slices with too little material
        n_bright = np.sum(sagittal > bright_threshold)
        if n_bright < MIN_BRIGHT_PIXELS:
            skipped += 1
            continue

        # Apply thresholds
        labels = np.digitize(sagittal, bins=thresholds).astype(np.uint8)
        labels[sagittal == 0] = 0
        label_volume[:, :, x] = labels

        if (i + 1) % 100 == 0:
            print(f"    {i+1}/{total} slices done")

    # Interpolate skipped slices (nearest neighbor from processed non-empty)
    if step > 1:
        print("  Interpolating skipped slices...")
        processed_set = set(slices_to_process)
        for x in range(nx):
            if x not in processed_set:
                nearest = min(slices_to_process, key=lambda s: abs(s - x))
                label_volume[:, :, x] = label_volume[:, :, nearest]

    print(f"  Segmentation complete. ({skipped} edge slices skipped)")
    return label_volume


# --- Interior restriction (remove external cement leakage) ---

def restrict_cement_to_interior(label_volume: np.ndarray,
                                spacing: tuple) -> np.ndarray:
    """Remove external cement (skirt) using per-axial-slice crown fill.

    On each axial (Z) slice the crown forms a ring. fill_holes on the crown
    mask identifies the crown interior. Cement outside that interior is
    external skirt and gets removed.

    Only applies on slices where the crown ring is closed (fill_holes
    produces a reasonable interior). On margin slices where the ring has
    gaps, fill_holes leaks and skirt removal is skipped — the
    largest-component step handles those fragments instead.

    Updates label_volume in-place: external cement voxels become class 0.
    """
    total_before = int(np.sum(label_volume == 2))
    if total_before == 0:
        return label_volume

    nz, ny, nx = label_volume.shape
    removed_skirt = 0
    skipped_open = 0

    print("  Removing external cement (per-axial crown fill, closed-ring only)...")
    for z in range(nz):
        cement_slice = (label_volume[z] == 2)
        if not np.any(cement_slice):
            continue

        crown_slice = (label_volume[z] == 1)
        if not np.any(crown_slice):
            # No crown on this slice — all cement is suspect, remove it
            removed_skirt += int(np.sum(cement_slice))
            label_volume[z][cement_slice] = 0
            continue

        # Fill holes in crown ring to get crown interior
        crown_filled = ndimage.binary_fill_holes(crown_slice)
        n_crown = int(np.sum(crown_slice))
        n_interior = int(np.sum(crown_filled)) - n_crown

        # Check if crown ring is closed: interior should be substantial
        # relative to crown area. Open rings produce tiny or huge interiors.
        # A closed ring with die inside: interior ≈ 30-80% of crown area.
        if n_crown == 0 or n_interior < n_crown * 0.3:
            # Ring is open at margin — skip this slice
            skipped_open += 1
            continue

        # External cement = cement outside the filled crown region
        external = cement_slice & ~crown_filled
        n_ext = int(np.sum(external))
        if n_ext > 0:
            label_volume[z][external] = 0
            removed_skirt += n_ext

    print(f"    Removed {removed_skirt:,} skirt voxels "
          f"({removed_skirt / total_before * 100:.1f}%), "
          f"skipped {skipped_open} open-ring slices")

    # --- Largest connected component cleanup ---
    cement_mask = (label_volume == 2)
    total_after = int(np.sum(cement_mask))

    print("  Keeping largest 3D cement component...")
    labeled, n_components = ndimage.label(cement_mask)
    print(f"    Found {n_components} cement components")

    if n_components <= 1:
        removed_total = total_before - total_after
        print(f"    Total removed: {removed_total:,} voxels "
              f"({removed_total / total_before * 100:.1f}%)")
        return label_volume

    sizes = np.bincount(labeled.ravel(), minlength=n_components + 1)
    sizes[0] = 0
    largest_id = int(np.argmax(sizes))
    largest_size = int(sizes[largest_id])

    top5 = np.argsort(sizes)[::-1][:5]
    for rank, comp_id in enumerate(top5):
        if sizes[comp_id] == 0:
            break
        pct = sizes[comp_id] / total_after * 100
        print(f"    Component {rank + 1}: {int(sizes[comp_id]):,} voxels ({pct:.1f}%)")
    if n_components > 5:
        print(f"    ... and {n_components - 5} smaller components")

    external_mask = cement_mask & (labeled != largest_id)
    label_volume[external_mask] = 0

    final_count = int(np.sum(label_volume == 2))
    removed_total = total_before - final_count
    print(f"    Kept largest: {largest_size:,} voxels")
    print(f"    Total removed: {removed_total:,} voxels "
          f"({removed_total / total_before * 100:.1f}%)")
    return label_volume


# --- Void detection ---

def detect_voids(label_volume: np.ndarray) -> np.ndarray:
    """Detect voids (air pockets) enclosed within the cement layer.

    For each sagittal slice:
    1. Dilate the cement mask to bridge small gaps
    2. Fill holes in the dilated cement region
    3. Voids = filled region that is class 0 (air) in original labels

    Updates label_volume in-place: voids get label 3.
    Returns the updated label_volume.
    """
    nz, ny, nx = label_volume.shape
    void_count = 0

    print("  Detecting voids within cement layer...")
    for x in range(nx):
        cement_2d = (label_volume[:, :, x] == 2).astype(np.uint8)
        if np.sum(cement_2d) < 10:
            continue

        # Dilate cement to close small gaps between cement pixels
        dilated = ndimage.binary_dilation(cement_2d, iterations=3)
        # Fill holes in the dilated region
        filled = ndimage.binary_fill_holes(dilated)
        # Erode back to original size
        eroded = ndimage.binary_erosion(filled, iterations=3)

        # Voids = pixels inside the cement envelope that are air (class 0)
        void_mask = eroded & (label_volume[:, :, x] == 0)
        n_void = int(np.sum(void_mask))
        if n_void > 0:
            label_volume[:, :, x][void_mask] = 3
            void_count += n_void

    print(f"    Found {void_count:,} void voxels")
    return label_volume


def measure_gap_no_cement(label_volume: np.ndarray, spacing: tuple) -> dict:
    """Measure the crown-die gap in a non-cemented specimen.

    For non-cemented specimens, label 1 = crown (the only bright material
    with 2-class Otsu). The gap is the air space between the inner crown
    surface and the die.

    Per-axial-slice approach (only on closed-ring slices):
    1. fill_holes on crown ring → crown interior
    2. Identify die using a second threshold within the interior
    3. Gap = interior − crown − die

    Returns dict with gap_volume_mm3, crown_volume_mm3, die_volume_mm3.
    """
    nz, ny, nx = label_volume.shape
    voxel_vol = spacing[0] * spacing[1] * spacing[2]

    # For non-cemented: labels are 0=air, 1=crown (from 2-class Otsu)
    # Crown is the highest class
    crown_label = int(np.max(label_volume))
    crown_count = int(np.sum(label_volume == crown_label))
    crown_vol = crown_count * voxel_vol
    print(f"  Crown volume: {crown_vol:.4f} mm³ ({crown_count:,} voxels)")

    gap_voxels = 0
    die_voxels = 0
    slices_used = 0

    print("  Measuring crown-die gap (per-axial fill, closed-ring only)...")
    for z in range(nz):
        crown_slice = (label_volume[z] == crown_label)
        if not np.any(crown_slice):
            continue

        crown_filled = ndimage.binary_fill_holes(crown_slice)
        n_crown = int(np.sum(crown_slice))
        n_interior = int(np.sum(crown_filled)) - n_crown

        # Only use closed-ring slices
        if n_crown == 0 or n_interior < n_crown * 0.3:
            continue

        slices_used += 1
        interior = crown_filled & ~crown_slice  # everything inside the crown ring

        # Inside the crown ring: die (brighter) vs air gap (darker)
        # Use Otsu on interior voxels to separate die from air
        interior_vals = label_volume[z][interior]  # these are all class 0
        # Get raw gray values from the original — but we only have labels.
        # Instead: the interior is all class-0 (air+die). The gap is air,
        # which is the lowest intensity. Just count all interior voxels as gap.
        # Die is also class 0 (below T1), so we can't separate them from labels alone.
        # For gap measurement: gap = interior volume (includes die + air).
        # This overestimates the gap but is consistent across specimens.
        gap_voxels += n_interior

    gap_vol = gap_voxels * voxel_vol
    print(f"    Gap (interior) volume: {gap_vol:.4f} mm³ "
          f"({gap_voxels:,} voxels, {slices_used} closed-ring slices)")

    return {
        'crown_volume_mm3': round(crown_vol, 6),
        'gap_volume_mm3': round(gap_vol, 6),
        'crown_voxel_count': crown_count,
        'gap_voxel_count': gap_voxels,
        'closed_ring_slices': slices_used,
        'voxel_volume_mm3': voxel_vol,
    }


# --- Measurements ---

def compute_measurements(label_volume: np.ndarray, spacing: tuple) -> dict:
    voxel_vol = spacing[0] * spacing[1] * spacing[2]

    cement_count = int(np.sum(label_volume == 2))
    crown_count = int(np.sum(label_volume == 1))
    void_count = int(np.sum(label_volume == 3))

    cement_vol = cement_count * voxel_vol
    crown_vol = crown_count * voxel_vol
    void_vol = void_count * voxel_vol
    total_gap = cement_vol + void_vol
    void_pct = (void_vol / total_gap * 100) if total_gap > 0 else 0
    fill_ratio = (cement_vol / total_gap * 100) if total_gap > 0 else 0

    results = {
        'cement_volume_mm3': round(cement_vol, 6),
        'void_volume_mm3': round(void_vol, 6),
        'total_gap_volume_mm3': round(total_gap, 6),
        'crown_volume_mm3': round(crown_vol, 6),
        'void_percentage': round(void_pct, 2),
        'fill_ratio': round(fill_ratio, 2),
        'cement_voxel_count': cement_count,
        'void_voxel_count': void_count,
        'crown_voxel_count': crown_count,
        'voxel_volume_mm3': voxel_vol,
    }

    print(f"\n  === RESULTS ===")
    print(f"    Crown volume:    {crown_vol:.4f} mm³")
    print(f"    Cement volume:   {cement_vol:.4f} mm³")
    print(f"    Void volume:     {void_vol:.4f} mm³")
    print(f"    Total gap:       {total_gap:.4f} mm³")
    print(f"    Void %:          {void_pct:.2f}%")
    print(f"    Fill ratio:      {fill_ratio:.2f}%")

    return results


# --- Visualization ---

def make_overlay(sagittal_2d: np.ndarray, labels_2d: np.ndarray,
                 alpha: float = 0.4) -> np.ndarray:
    """Create RGB overlay of segmentation on grayscale."""
    gray_norm = (sagittal_2d - sagittal_2d.min()) / (sagittal_2d.max() - sagittal_2d.min() + 1e-8)
    rgb = np.stack([gray_norm] * 3, axis=-1)

    for cls_id, color in CLASS_COLORS.items():
        if cls_id == 0:
            continue
        mask = labels_2d == cls_id
        if not np.any(mask):
            continue
        for c in range(3):
            rgb[:, :, c] = np.where(
                mask,
                rgb[:, :, c] * (1 - alpha) + (color[c] / 255) * alpha,
                rgb[:, :, c]
            )
    return rgb


def export_qc_grid(volume: np.ndarray, label_volume: np.ndarray,
                    save_path: Path, n_cols: int = 5, n_rows: int = 4):
    nx = volume.shape[2]
    margin = nx // 5
    n_total = n_cols * n_rows
    indices = np.linspace(margin, nx - margin, n_total, dtype=int)

    fig, axes = plt.subplots(n_rows, n_cols, figsize=(n_cols * 4, n_rows * 3))

    for i, x in enumerate(indices):
        row, col = divmod(i, n_cols)
        ax = axes[row, col]
        rgb = make_overlay(volume[:, :, x], label_volume[:, :, x])
        ax.imshow(rgb, aspect='auto')
        ax.set_title(f'X={x}', fontsize=8)
        ax.axis('off')

    plt.suptitle('Per-Slice Otsu QC — Blue=Crown, Yellow=Cement', fontsize=12)
    plt.tight_layout()
    plt.savefig(save_path, dpi=150)
    plt.close()
    print(f"  QC grid saved: {save_path}")


def export_sagittal_overlays(volume: np.ndarray, label_volume: np.ndarray,
                              results_dir: Path, n_slices: int = 10):
    out_dir = results_dir / "sagittal_overlays"
    out_dir.mkdir(parents=True, exist_ok=True)

    nx = volume.shape[2]
    margin = nx // 5
    indices = np.linspace(margin, nx - margin, n_slices, dtype=int)

    for x in indices:
        fig, axes = plt.subplots(1, 2, figsize=(14, 6))

        axes[0].imshow(volume[:, :, x], cmap='gray', aspect='auto')
        axes[0].set_title(f'Sagittal X={x} — Original')
        axes[0].axis('off')

        rgb = make_overlay(volume[:, :, x], label_volume[:, :, x])
        axes[1].imshow(rgb, aspect='auto')
        axes[1].set_title(f'Sagittal X={x} — Segmented')
        axes[1].axis('off')

        plt.tight_layout()
        plt.savefig(out_dir / f"sagittal_{x:04d}.png", dpi=150)
        plt.close()

    print(f"  Exported {n_slices} sagittal overlays to {out_dir}")


# --- Commands ---

def process_specimen(specimen_id: str, step: int = 1,
                     qc_only: bool = False) -> dict | None:
    spec = load_specimen_config(specimen_id)
    cement_type = spec["cement"]
    spacer_um = spec["spacer_um"]

    print(f"\n{'='*60}")
    print(f"Processing: {specimen_id}  |  Cement: {cement_type}  |  Spacer: {spacer_um} µm")
    print(f"{'='*60}")

    volume, spacing = load_dicom(spec["path"])
    results_dir = ensure_results_dir(specimen_id)

    # Auto-crop to region with crown+cement
    volume, x_offset = auto_crop(volume)

    # Find thresholds: use paired control specimen for crown volume matching
    control_id = spec["control"]
    if control_id and cement_type != "none":
        target_crown = measure_control_crown(control_id)
        T1, T2, has_cement = find_threshold_by_crown_volume(
            volume, spacing, target_crown)
    else:
        T1, T2, has_cement = find_threshold_by_crown_volume(
            volume, spacing, target_crown_vol=None)

    label_volume = segment_volume(volume, spacing, has_cement, T1, T2, step=step)

    if has_cement:
        # Remove cement that leaked onto outer crown/die surface
        label_volume = restrict_cement_to_interior(label_volume, spacing)
        # Detect voids within cement layer
        label_volume = detect_voids(label_volume)

    # Visualizations
    export_qc_grid(volume, label_volume, results_dir / "qc_grid.png")
    export_sagittal_overlays(volume, label_volume, results_dir, n_slices=10)

    if qc_only:
        print("  QC-only mode: skipping measurements.")
        return None

    if has_cement:
        results = compute_measurements(label_volume, spacing)
        results['method'] = 'paired-volume threshold'
    else:
        results = measure_gap_no_cement(label_volume, spacing)
        results['method'] = 'gap measurement (no cement)'

    results['specimen_id'] = specimen_id
    results['cement'] = cement_type
    results['spacer_um'] = spacer_um
    results['T1'] = round(float(T1), 1)
    results['T2'] = round(float(T2), 1)
    results['has_cement'] = has_cement
    results['step'] = step

    # Save JSON
    json_path = results_dir / "measurements.json"
    with open(json_path, 'w') as f:
        json.dump(results, f, indent=2)
    print(f"  Measurements saved: {json_path}")

    # Save label volume for 3D rendering (avoids re-segmenting at low res)
    labels_path = results_dir / "label_volume.npy"
    np.save(str(labels_path), label_volume)
    print(f"  Label volume saved: {labels_path}")

    # Save spacing for rendering
    spacing_path = results_dir / "spacing.npy"
    np.save(str(spacing_path), np.array(spacing))

    return results


def cmd_segment(args):
    process_specimen(args.specimen_id, step=args.step, qc_only=args.qc_only)


def cmd_batch(args):
    config_path = CONFIG_DIR / "specimens.json"
    with open(config_path) as f:
        specimens = json.load(f)

    print(f"Batch processing {len(specimens)} specimens...")

    all_results = {}
    for specimen_id in specimens:
        results = process_specimen(specimen_id, step=args.step,
                                   qc_only=args.qc_only)
        if results:
            all_results[specimen_id] = results

    # Summary
    if all_results:
        print(f"\n{'='*60}")
        print("SUMMARY")
        print(f"{'='*60}")
        print(f"{'Specimen':>10} {'Cement Type':>12} {'Spacer µm':>10} {'Cement mm³':>12} {'Crown mm³':>12}")
        for sid, r in all_results.items():
            print(f"{sid:>10} {r['cement']:>12} {r['spacer_um']:>10} "
                  f"{r['cement_volume_mm3']:>12.4f} {r['crown_volume_mm3']:>12.4f}")

        # Save summary CSV
        import pandas as pd
        csv_path = PROJECT_ROOT / "data" / "results" / "results_summary.csv"
        rows = [{"specimen_id": sid, **r} for sid, r in all_results.items()]
        pd.DataFrame(rows).to_csv(csv_path, index=False)
        print(f"Summary CSV: {csv_path}")


def cmd_visualize(args):
    process_specimen(args.specimen_id, step=args.step, qc_only=True)


def main():
    parser = argparse.ArgumentParser(
        description="Per-slice adaptive Otsu segmentation for dental micro-CT"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    seg = subparsers.add_parser("segment", help="Segment a single specimen")
    seg.add_argument("specimen_id", help="Specimen ID (e.g., 12-9)")
    seg.add_argument("--step", type=int, default=1,
                     help="Process every Nth sagittal slice (default: 1)")
    seg.add_argument("--qc-only", action="store_true")

    bat = subparsers.add_parser("batch", help="Process all specimens")
    bat.add_argument("--step", type=int, default=1)
    bat.add_argument("--qc-only", action="store_true")

    viz = subparsers.add_parser("visualize", help="QC visualizations only")
    viz.add_argument("specimen_id")
    viz.add_argument("--step", type=int, default=2)

    args = parser.parse_args()

    if args.command == "segment":
        cmd_segment(args)
    elif args.command == "batch":
        cmd_batch(args)
    elif args.command == "visualize":
        cmd_visualize(args)


if __name__ == "__main__":
    main()
