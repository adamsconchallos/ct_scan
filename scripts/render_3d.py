"""Generate 3D renderings of the cement layer from micro-CT scans.

Loads the label volume saved by segment_cement.py (full-resolution segmentation)
and subsamples only for mesh building — preserving accurate cement geometry.

Usage:
    python render_3d.py 12-9
    python render_3d.py 12-7 --subsample 2

Outputs:
    data/results/{specimen_id}/3d_cement.png
"""

import sys
from pathlib import Path

import numpy as np
import pyvista as pv
from skimage import measure
from scipy import ndimage

SCRIPT_DIR = Path(__file__).parent
PROJECT_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

from segment_cement import (
    load_specimen_config, load_dicom, auto_crop,
    segment_volume, detect_voids
)


def mask_to_mesh(mask: np.ndarray, spacing: tuple,
                 step_size: int = 1, smooth_iters: int = 300) -> pv.PolyData:
    """Convert binary mask to smoothed PyVista surface mesh."""
    if not np.any(mask):
        return pv.PolyData()

    # Keep only largest connected component
    labeled, n = ndimage.label(mask)
    if n > 1:
        sizes = ndimage.sum(mask, labeled, range(1, n + 1))
        mask = (labeled == np.argmax(sizes) + 1)

    smoothed = ndimage.gaussian_filter(mask.astype(np.float32), sigma=1.0)
    try:
        verts, faces, _, _ = measure.marching_cubes(
            smoothed, level=0.5, step_size=step_size, spacing=spacing
        )
    except ValueError:
        return pv.PolyData()

    pv_faces = np.column_stack([
        np.full(len(faces), 3, dtype=int), faces
    ]).ravel()
    mesh = pv.PolyData(verts, pv_faces).clean()
    if smooth_iters > 0 and mesh.n_points > 0:
        mesh = mesh.smooth(n_iter=smooth_iters, relaxation_factor=0.1)
    return mesh


def load_labels(specimen_id: str):
    """Load saved full-res label volume and spacing from segment_cement.py output."""
    results_dir = PROJECT_ROOT / "data" / "results" / specimen_id
    labels_path = results_dir / "label_volume.npy"
    spacing_path = results_dir / "spacing.npy"

    if not labels_path.exists():
        print(f"  ERROR: {labels_path} not found.")
        print(f"  Run: python segment_cement.py segment {specimen_id}")
        sys.exit(1)

    label_volume = np.load(str(labels_path))
    spacing = tuple(np.load(str(spacing_path)).tolist())
    print(f"  Loaded labels: {label_volume.shape}, spacing: {spacing[0]:.6f} mm")
    return label_volume, spacing


def render_cement(specimen_id: str, subsample: int = 2) -> Path:
    print(f"\nRendering: {specimen_id}")

    # Load full-res label volume
    label_vol, spacing = load_labels(specimen_id)

    # Subsample for mesh building (but from full-res labels, not re-segmented)
    s = subsample
    label_sub = label_vol[::s, ::s, ::s]
    sp = tuple(sp * s for sp in spacing)
    print(f"  Subsampled labels: {label_sub.shape}, effective spacing: {sp[0]:.4f} mm")

    crown_mask  = label_sub == 1
    cement_mask = label_sub == 2
    void_mask   = label_sub == 3

    n_cement = int(np.sum(cement_mask))
    n_void   = int(np.sum(void_mask))
    print(f"  Cement voxels: {n_cement:,}  |  Void voxels: {n_void:,}")

    if n_cement == 0:
        print("  WARNING: no cement found — run segment_cement.py first.")
        return None

    # Build meshes
    print("  Building meshes...")
    crown_mesh  = mask_to_mesh(crown_mask,  sp, step_size=1, smooth_iters=300)
    cement_mesh = mask_to_mesh(cement_mask, sp, step_size=1, smooth_iters=200)
    # Voids: don't restrict to largest component — there are many small voids
    void_mesh   = _multi_void_mesh(void_mask, sp)
    print(f"    Crown:  {crown_mesh.n_points:,} pts")
    print(f"    Cement: {cement_mesh.n_points:,} pts")
    print(f"    Voids:  {void_mesh.n_points:,} pts")

    # --- Render ---
    pv.global_theme.background = '#1a1a2e'
    pv.global_theme.font.color = 'white'

    center = cement_mesh.center if cement_mesh.n_points > 0 else crown_mesh.center
    clip_normal = [1, 0, 0]

    plotter = pv.Plotter(
        off_screen=True, shape=(1, 2),
        window_size=[3200, 1600], border=False
    )

    # === Left: full exterior ===
    plotter.subplot(0, 0)
    if crown_mesh.n_points > 0:
        plotter.add_mesh(crown_mesh, color='#AED6F1', opacity=0.15,
                         smooth_shading=True, specular=0.6)
    if cement_mesh.n_points > 0:
        plotter.add_mesh(cement_mesh, color='#FFC107', opacity=0.95,
                         smooth_shading=True, specular=0.3)
    if void_mesh.n_points > 0:
        plotter.add_mesh(void_mesh, color='#E74C3C', opacity=1.0,
                         smooth_shading=True)
    plotter.add_text(f"{specimen_id} — Cement Layer (exterior)",
                     font_size=12, position='upper_left', color='white')
    plotter.camera_position = 'xz'
    plotter.camera.azimuth = 30
    plotter.camera.elevation = 25
    plotter.reset_camera()
    plotter.camera.zoom(1.2)

    # === Right: sagittal cutaway ===
    plotter.subplot(0, 1)
    if crown_mesh.n_points > 0:
        crown_clip = crown_mesh.clip(normal=clip_normal, origin=center)
        plotter.add_mesh(crown_clip, color='#AED6F1', opacity=0.35,
                         smooth_shading=True, specular=0.6, label='Crown')
    if cement_mesh.n_points > 0:
        cement_clip = cement_mesh.clip(normal=clip_normal, origin=center)
        plotter.add_mesh(cement_clip, color='#FFC107', opacity=0.95,
                         smooth_shading=True, specular=0.3, label='Cement')
    if void_mesh.n_points > 0:
        void_clip = void_mesh.clip(normal=clip_normal, origin=center)
        plotter.add_mesh(void_clip, color='#E74C3C', opacity=1.0,
                         smooth_shading=True, label='Voids')

    cement_vol = n_cement * (sp[0] * sp[1] * sp[2])
    void_vol   = n_void   * (sp[0] * sp[1] * sp[2])
    void_pct   = (void_vol / (cement_vol + void_vol) * 100) if (cement_vol + void_vol) > 0 else 0
    plotter.add_text(
        f"{specimen_id} — Cross-Section\nCement: {cement_vol:.2f} mm³  |  Void: {void_pct:.1f}%",
        font_size=12, position='upper_left', color='white'
    )
    plotter.add_legend(bcolor=(0.1, 0.1, 0.2, 0.8), face='circle',
                       size=(0.18, 0.14), loc='lower right')
    plotter.camera_position = 'xz'
    plotter.camera.azimuth = 30
    plotter.camera.elevation = 25
    plotter.reset_camera()
    plotter.camera.zoom(1.2)

    results_dir = PROJECT_ROOT / "data" / "results" / specimen_id
    out_path = results_dir / "3d_cement.png"
    plotter.screenshot(str(out_path), transparent_background=False)
    plotter.close()
    print(f"  Saved: {out_path}")
    return out_path


def _multi_void_mesh(void_mask: np.ndarray, spacing: tuple) -> pv.PolyData:
    """Build mesh for all void components (not just largest)."""
    if not np.any(void_mask):
        return pv.PolyData()
    smoothed = ndimage.gaussian_filter(void_mask.astype(np.float32), sigma=0.5)
    try:
        verts, faces, _, _ = measure.marching_cubes(
            smoothed, level=0.5, step_size=1, spacing=spacing
        )
    except ValueError:
        return pv.PolyData()
    pv_faces = np.column_stack([
        np.full(len(faces), 3, dtype=int), faces
    ]).ravel()
    mesh = pv.PolyData(verts, pv_faces).clean()
    if mesh.n_points > 0:
        mesh = mesh.smooth(n_iter=50, relaxation_factor=0.1)
    return mesh


def main():
    import argparse
    parser = argparse.ArgumentParser(description="3D cement layer rendering")
    parser.add_argument("specimens", nargs="+", help="Specimen IDs")
    parser.add_argument("--subsample", type=int, default=2,
                        help="Subsample factor for mesh building (default 2)")
    args = parser.parse_args()

    for sid in args.specimens:
        render_cement(sid, subsample=args.subsample)


if __name__ == "__main__":
    main()
