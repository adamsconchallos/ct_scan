---
name: micro-ct-segmentation
description: >
  Micro-CT segmentation and thresholding workflow using 3D Slicer for analyzing
  dental materials, cement layers, voids, and crown adaptation. Use this skill
  whenever the user mentions micro-CT, segmentation, thresholding, cement gap
  analysis, void detection, 3D Slicer scripting, label maps, segment statistics,
  DICOM volume analysis, or asks about measuring cement thickness, internal
  adaptation, marginal fit, or volumetric analysis of dental restorations.
  Also trigger when user references Otsu thresholding on CT data, adaptive
  thresholds for multi-material specimens, or wants to script 3D Slicer
  Python for batch segmentation. Even if they just say "segment" or "threshold"
  in the context of micro-CT or dental research, use this skill.
---

# Micro-CT Segmentation & Thresholding Skill

Guide for segmenting and analyzing micro-CT scan data — primarily dental
materials (crowns, cement layers, voids, dies) — using 3D Slicer and Python
scripting. Covers both interactive GUI workflows and fully scripted pipelines.

## When to Use This Skill

- Loading and preprocessing DICOM micro-CT volumes
- Thresholding to separate materials by intensity (crown, cement, die, air)
- Detecting voids/bubbles within cement layers
- Computing volumetric statistics (cement volume, void percentage, gap measurements)
- Building reproducible Python scripts for batch processing
- Validating segmentation quality with visual QC

## Core Concepts

### Material Intensity Ordering in Dental Micro-CT

Different materials produce distinct gray-value ranges in micro-CT. The ordering
depends on radiopacity. For lithium disilicate crowns with resin cement on
3D-printed resin dies, a typical ordering is:

| Material | Relative Intensity | Notes |
|----------|-------------------|-------|
| Air / voids | Lowest (darkest) | Easy to separate |
| 3D-printed resin die | Low-mid | Varies by resin type |
| Lithium disilicate crown | Mid-high | e.max CAD ~2.5 g/cm³ |
| Radiopaque resin cement | Highest (brightest) | Variolink, Panavia V5 — cement-dependent |

**This ordering is not universal.** Some cements (e.g., non-radiopaque types) may
be darker than the crown. Always inspect the histogram and a few representative
slices before assuming class assignments.

### Why Adaptive Per-Slice Thresholding

Global thresholds often fail on micro-CT data because:
- **Beam hardening** shifts gray values across the volume
- **Ring artifacts** create intensity gradients
- **Edge slices** contain less material, distorting histogram peaks

Per-slice adaptive Otsu (computing thresholds independently on each 2D slice)
handles drift naturally. The trade-off is that threshold values aren't directly
comparable across slices, but the class assignments (which voxels are crown vs.
cement) remain consistent.

### Void Detection Strategy

Voids (air bubbles trapped in cement) cannot be found by thresholding alone
because air inside cement has the same intensity as air outside the specimen.
The standard approach:

1. Start with the cement mask
2. Dilate to bridge small gaps
3. Fill holes in the dilated mask
4. Erode back to original boundary size
5. Voids = pixels inside the restored envelope that are air in the original

This morphological envelope approach is simple and reliable. It catches bubbles
fully enclosed by cement. Voids at the cement-crown or cement-die interface
require distance-based methods.

---

## Workflow Overview

```
DICOM Load → Preprocessing → Thresholding → Post-processing → Measurement → QC
     │              │              │               │              │           │
  SimpleITK    Crop/denoise   Per-slice or    Void detect,   Volume,      Visual
  or Slicer    (optional)     global Otsu     morphology     statistics   overlays
```

---

## 3D Slicer GUI Workflow

For interactive exploration and threshold tuning before scripting.

### Step 1: Load DICOM Data

1. Open 3D Slicer → **Add DICOM Data** (or drag-drop folder)
2. In DICOM Browser, select the series → **Load**
3. Verify orientation and spacing in the **Volumes** module info panel

### Step 2: Explore the Histogram

1. Go to **Volumes** module → **Display** section
2. Adjust Window/Level to visualize different materials
3. Note approximate intensity ranges for each material class

### Step 3: Create Segmentation

1. Open **Segment Editor** module
2. Click **+ Add** to create segments (e.g., "Crown", "Cement", "Void")
3. Assign distinct colors to each segment

### Step 4: Apply Threshold

1. Select the target segment (e.g., "Cement")
2. Choose **Threshold** effect
3. Adjust the slider to capture the desired intensity range
4. Click **Apply** to fill the segment

For multi-class segmentation, repeat for each material with non-overlapping
ranges, or use **Grow from Seeds** for semi-automatic region growing.

### Step 5: Refine with Morphological Tools

- **Islands** → Keep largest island (remove noise)
- **Smoothing** → Median or Closing to fill small gaps
- **Margin** → Grow/shrink segments by specific distance
- **Scissors** → Manually trim regions

### Step 6: Compute Statistics

1. Open **Segment Statistics** module
2. Select segmentation and source volume
3. Click **Apply** → exports volume (mm³), surface area, mean intensity
4. Export to CSV or clipboard

---

## Python Scripting Reference

For reproducible, batch-capable pipelines. Can run inside 3D Slicer's Python
console or as standalone scripts using SimpleITK.

### Loading DICOM with SimpleITK (standalone)

```python
import SimpleITK as sitk

# Load DICOM series
reader = sitk.ImageSeriesReader()
dicom_dir = "data/specimen_DICOM/"
series_ids = reader.GetGDCMSeriesIDs(dicom_dir)
dicom_files = reader.GetGDCMSeriesFileNames(dicom_dir, series_ids[0])
reader.SetFileNames(dicom_files)
image = reader.Execute()

# Access metadata
spacing = image.GetSpacing()        # (x, y, z) in mm
size = image.GetSize()              # (x, y, z) voxel counts
voxel_vol = spacing[0] * spacing[1] * spacing[2]  # mm³ per voxel

# Convert to numpy (note: axis order is [z, y, x])
import numpy as np
volume = sitk.GetArrayFromImage(image)
```

### Loading DICOM inside 3D Slicer

```python
from DICOMLib import DICOMUtils

# Load DICOM and get volume node
with DICOMUtils.TemporaryDICOMDatabase() as db:
    DICOMUtils.importDicom("data/specimen_DICOM/", db)
    patientUIDs = db.patients()
    # Load first patient's data
    DICOMUtils.loadPatientByUID(patientUIDs[0])

volumeNode = slicer.util.getFirstNodeByClassByName(
    "vtkMRMLScalarVolumeNode", None)
voxels = slicer.util.arrayFromVolume(volumeNode)  # numpy array [k,j,i]
```

### Multi-Class Otsu Thresholding

```python
from skimage.filters import threshold_multiotsu

def adaptive_otsu_slice(slice_2d, n_classes=3, min_pixels=10000,
                        max_samples=20000):
    """Per-slice adaptive Otsu for multi-material micro-CT.

    Returns label array: 0=air/die, 1=crown, 2=cement (by intensity order).
    Returns all-zeros if slice has insufficient material.
    """
    bright = slice_2d[slice_2d > 0].ravel()
    if len(bright) < min_pixels:
        return np.zeros_like(slice_2d, dtype=np.uint8)

    # Subsample for speed on large slices
    if len(bright) > max_samples:
        bright = np.random.choice(bright, max_samples, replace=False)

    thresholds = threshold_multiotsu(bright, classes=n_classes)
    labels = np.digitize(slice_2d, bins=thresholds).astype(np.uint8)
    return labels


def segment_volume_adaptive(volume, axis=0, step=1):
    """Segment full volume with per-slice adaptive Otsu.

    Args:
        volume: 3D numpy array (z, y, x)
        axis: slice axis (0=axial/z, 1=coronal/y, 2=sagittal/x)
        step: process every Nth slice (interpolate rest)

    Returns:
        label_volume: uint8 array same shape as input
    """
    label_vol = np.zeros(volume.shape, dtype=np.uint8)
    n_slices = volume.shape[axis]

    for i in range(0, n_slices, step):
        slc = [slice(None)] * 3
        slc[axis] = i
        label_vol[tuple(slc)] = adaptive_otsu_slice(volume[tuple(slc)])

    # Interpolate skipped slices (nearest neighbor)
    if step > 1:
        from scipy.ndimage import zoom
        # ... interpolation logic

    return label_vol
```

### Thresholding Inside 3D Slicer (Segment Editor API)

```python
# Create segmentation node
segmentationNode = slicer.mrmlScene.AddNewNodeByClass(
    "vtkMRMLSegmentationNode")
segmentationNode.CreateDefaultDisplayNodes()
segmentationNode.SetReferenceImageGeometryParameterFromVolumeNode(volumeNode)

# Add segments
segmentation = segmentationNode.GetSegmentation()
cement_id = segmentation.AddEmptySegment("Cement", "Cement", [1, 0.8, 0])
crown_id = segmentation.AddEmptySegment("Crown", "Crown", [0.4, 0.6, 1])

# Set up segment editor widget
segmentEditorWidget = slicer.qMRMLSegmentEditorWidget()
segmentEditorWidget.setMRMLScene(slicer.mrmlScene)
segmentEditorNode = slicer.mrmlScene.AddNewNodeByClass(
    "vtkMRMLSegmentEditorNode")
segmentEditorWidget.setMRMLSegmentEditorNode(segmentEditorNode)
segmentEditorWidget.setSegmentationNode(segmentationNode)
segmentEditorWidget.setSourceVolumeNode(volumeNode)

# Apply threshold for cement (highest intensity class)
segmentEditorWidget.setCurrentSegmentID(cement_id)
segmentEditorWidget.setActiveEffectByName("Threshold")
effect = segmentEditorWidget.activeEffect()
effect.setParameter("MinimumThreshold", str(upper_threshold))
effect.setParameter("MaximumThreshold", str(max_intensity))
effect.self().onApply()

# Apply threshold for crown (mid intensity class)
segmentEditorWidget.setCurrentSegmentID(crown_id)
segmentEditorWidget.setActiveEffectByName("Threshold")
effect = segmentEditorWidget.activeEffect()
effect.setParameter("MinimumThreshold", str(lower_threshold))
effect.setParameter("MaximumThreshold", str(upper_threshold))
effect.self().onApply()
```

### Void Detection (Morphological Envelope)

```python
from scipy import ndimage

def detect_voids(label_volume, cement_label=2, air_label=0,
                 dilation_iters=3, erosion_iters=3):
    """Find air voids enclosed within cement layer.

    Returns:
        void_mask: boolean array of detected voids
        void_count: number of void voxels
    """
    cement_mask = (label_volume == cement_label)

    # Build envelope: dilate → fill → erode
    dilated = ndimage.binary_dilation(cement_mask, iterations=dilation_iters)
    filled = ndimage.binary_fill_holes(dilated)
    envelope = ndimage.binary_erosion(filled, iterations=erosion_iters)

    # Voids = air inside envelope
    air_mask = (label_volume == air_label)
    void_mask = envelope & air_mask

    return void_mask, int(void_mask.sum())
```

### Computing Segment Statistics

```python
# --- Inside 3D Slicer ---
import SegmentStatistics

segStatLogic = SegmentStatistics.SegmentStatisticsLogic()
segStatLogic.getParameterNode().SetParameter(
    "Segmentation", segmentationNode.GetID())
segStatLogic.getParameterNode().SetParameter(
    "ScalarVolume", volumeNode.GetID())
segStatLogic.computeStatistics()
stats = segStatLogic.getStatistics()

for segmentId in stats["SegmentIDs"]:
    name = segmentationNode.GetSegmentation().GetSegment(segmentId).GetName()
    vol = stats[segmentId, "LabelmapSegmentStatisticsPlugin.volume_mm3"]
    print(f"{name}: {vol:.2f} mm³")

# Export to CSV
segStatLogic.exportToCSVFile("results/segment_statistics.csv")

# --- Standalone (numpy) ---
def compute_volumes(label_volume, voxel_spacing):
    """Compute volumes for each label class."""
    voxel_vol = np.prod(voxel_spacing)  # mm³
    unique_labels = np.unique(label_volume)
    results = {}
    for label in unique_labels:
        count = int((label_volume == label).sum())
        results[int(label)] = {
            "voxel_count": count,
            "volume_mm3": count * voxel_vol
        }
    return results
```

### Exporting Results

```python
# Export segmentation as labelmap volume
labelmapNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLLabelMapVolumeNode")
slicer.modules.segmentations.logic().ExportAllSegmentsToLabelmapNode(
    segmentationNode, labelmapNode,
    slicer.vtkSegmentation.EXTENT_REFERENCE_GEOMETRY)
slicer.util.exportNode(labelmapNode, "results/labels.nrrd")

# Export as 3D surface models
shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
folder = shNode.CreateFolderItem(shNode.GetSceneItemID(), "Exports")
slicer.modules.segmentations.logic().ExportAllSegmentsToModels(
    segmentationNode, folder)

# Save numpy label volume (standalone pipeline)
np.save("results/label_volume.npy", label_volume)
np.save("results/spacing.npy", np.array(spacing))
```

---

## Quality Control Checklist

After segmentation, verify before trusting measurements:

1. **Histogram inspection** — Do the threshold boundaries align with valley
   points between material peaks? If peaks overlap heavily, thresholding alone
   may not separate them cleanly.

2. **Visual overlay** — Sample 10-20 slices across the volume. Overlay colored
   labels on grayscale. Check for:
   - Crown labeled as cement (or vice versa)
   - Die material bleeding into crown label
   - Edge slices where classification breaks down

3. **Negative controls** — Specimens without cement should show ~0 cement volume.
   If they don't, the thresholding is picking up noise or misclassifying crown.

4. **Connected components** — The crown should be one large connected component.
   Multiple fragments suggest over-segmentation or threshold errors.

5. **Void sanity** — Void percentage typically 0.5-5% for well-cemented crowns.
   Values >10% or exactly 0% warrant manual inspection.

6. **Volume plausibility** — Compare against literature ranges:
   - Cement volume: ~15-40 mm³ (depending on spacer setting and crown size)
   - Crown volume: ~100-250 mm³ (premolar lithium disilicate)

---

## Common Pitfalls

| Problem | Cause | Solution |
|---------|-------|----------|
| Otsu finds wrong number of classes | Insufficient material in slice | Gate slices by minimum bright pixel count |
| Cement classified as crown | Non-radiopaque cement darker than crown | Check material ordering; may need to swap labels |
| Void detection finds nothing | Dilation too small to bridge cement gaps | Increase dilation iterations |
| Void detection "leaks" | Erosion too small after filling | Match erosion to dilation iterations |
| Edge slices all one class | Slice only clips specimen corner | Skip slices with <N bright pixels |
| 3D render shows fragments | Segmentation noise in background | Keep only largest connected component per class |
| Volume differs from Slicer GUI | Different spacing or extent used | Verify voxel spacing matches DICOM metadata |

---

## Reference Architecture: This Project's Pipeline

This project (`scripts/segment_cement.py`) implements the full workflow:

- **Input:** DICOM folders per specimen (config in `scripts/config/specimens.json`)
- **Method:** Per-slice adaptive 3-class Otsu on sagittal slices (X-axis)
- **Post-processing:** Morphological void detection (3-iter dilate/fill/erode)
- **Output:** `data/results/{specimen_id}/` with measurements.json, label_volume.npy, QC images
- **3D rendering:** `scripts/render_3d.py` builds meshes from saved label volumes

For details, read the referenced scripts. The pipeline design spec is at
`quality_reports/specs/2026-03-13_cement-segmentation-pipeline-design.md`.

---

## Further Reading

- 3D Slicer Segment Editor: https://slicer.readthedocs.io/en/latest/user_guide/modules/segmenteditor.html
- Slicer Python scripting for segmentation: https://slicer.readthedocs.io/en/latest/developer_guide/script_repository/segmentations.html
- Slicer volume scripting: https://slicer.readthedocs.io/en/latest/developer_guide/script_repository/volumes.html
- Segment Statistics module: https://slicer.readthedocs.io/en/latest/user_guide/modules/segmentstatistics.html
