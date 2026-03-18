# 3D Slicer Python API Reference for Micro-CT Segmentation

Detailed scripting patterns for 3D Slicer's segmentation and volume modules.
Read this when you need specific API calls beyond what SKILL.md covers.

## Table of Contents

1. [Volume Operations](#volume-operations)
2. [Segment Editor Effects](#segment-editor-effects)
3. [Segmentation Import/Export](#segmentation-importexport)
4. [Numpy Integration](#numpy-integration)
5. [VTK Morphological Filters](#vtk-morphological-filters)
6. [Display and Visualization](#display-and-visualization)
7. [Batch Processing Pattern](#batch-processing-pattern)

---

## Volume Operations

### Clone and Create Volumes

```python
# Clone existing volume
volumesLogic = slicer.modules.volumes.logic()
cloned = volumesLogic.CloneVolume(slicer.mrmlScene, volumeNode, "Clone")

# Create blank volume with specific geometry
imageData = vtk.vtkImageData()
imageData.SetDimensions([512, 512, 512])
imageData.AllocateScalars(vtk.VTK_UNSIGNED_CHAR, 1)
imageData.GetPointData().GetScalars().Fill(0)

newVol = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLScalarVolumeNode", "Blank")
newVol.SetOrigin([0.0, 0.0, 0.0])
newVol.SetSpacing([0.008, 0.008, 0.008])  # 8 µm micro-CT
newVol.SetAndObserveImageData(imageData)
newVol.CreateDefaultDisplayNodes()
```

### Coordinate Conversions

```python
# IJK voxel index → RAS world coordinates
ijkToRas = vtk.vtkMatrix4x4()
volumeNode.GetIJKToRASMatrix(ijkToRas)
point_ijk = [20, 40, 30, 1]
point_ras = [0, 0, 0, 1]
ijkToRas.MultiplyPoint(point_ijk, point_ras)

# RAS → IJK
rasToIjk = vtk.vtkMatrix4x4()
volumeNode.GetRASToIJKMatrix(rasToIjk)
point_ijk = [0, 0, 0, 1]
rasToIjk.MultiplyPoint(np.append(point_ras[:3], 1.0), point_ijk)
voxel_index = [int(round(c)) for c in point_ijk[0:3]]
```

### Window/Level Adjustment

```python
displayNode = volumeNode.GetDisplayNode()
displayNode.AutoWindowLevelOff()
displayNode.SetWindow(3000)   # intensity range width
displayNode.SetLevel(1500)    # center intensity
```

---

## Segment Editor Effects

### Threshold Effect (Programmatic)

```python
# Setup editor infrastructure
segmentEditorWidget = slicer.qMRMLSegmentEditorWidget()
segmentEditorWidget.setMRMLScene(slicer.mrmlScene)
editorNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLSegmentEditorNode")
segmentEditorWidget.setMRMLSegmentEditorNode(editorNode)
segmentEditorWidget.setSegmentationNode(segmentationNode)
segmentEditorWidget.setSourceVolumeNode(volumeNode)

# Apply threshold
segmentEditorWidget.setCurrentSegmentID(segment_id)
segmentEditorWidget.setActiveEffectByName("Threshold")
effect = segmentEditorWidget.activeEffect()
effect.setParameter("MinimumThreshold", "1500")
effect.setParameter("MaximumThreshold", "3000")
effect.self().onApply()
```

### Islands Effect

```python
segmentEditorWidget.setActiveEffectByName("Islands")
effect = segmentEditorWidget.activeEffect()

# Keep largest island only
effect.setParameter("Operation", "KEEP_LARGEST_ISLAND")
effect.self().onApply()

# Or remove islands smaller than N voxels
effect.setParameter("Operation", "REMOVE_SMALL_ISLANDS")
effect.setParameter("MinimumSize", "1000")
effect.self().onApply()
```

### Smoothing Effect

```python
segmentEditorWidget.setActiveEffectByName("Smoothing")
effect = segmentEditorWidget.activeEffect()

# Median smoothing (good for removing speckle noise)
effect.setParameter("SmoothingMethod", "MEDIAN")
effect.setParameter("KernelSizeMm", "0.5")  # in mm
effect.self().onApply()

# Closing (fills small holes)
effect.setParameter("SmoothingMethod", "MORPHOLOGICAL_CLOSING")
effect.setParameter("KernelSizeMm", "1.0")
effect.self().onApply()
```

### Margin Effect (Grow/Shrink)

```python
segmentEditorWidget.setActiveEffectByName("Margin")
effect = segmentEditorWidget.activeEffect()
effect.setParameter("MarginSizeMm", "0.1")  # positive = grow, negative = shrink
effect.self().onApply()
```

### Hollow Effect (Create Shell)

```python
segmentEditorWidget.setActiveEffectByName("Hollow")
effect = segmentEditorWidget.activeEffect()
effect.setParameter("ShellThicknessMm", "0.05")  # shell thickness
effect.setParameter("ShellMode", "INSIDE_SURFACE")  # or OUTSIDE_SURFACE, MEDIAL_SURFACE
effect.self().onApply()
```

### Masking Options

```python
# Restrict editing to intensity range (like threshold painting)
editorNode.SetMasterVolumeIntensityMask(True)
editorNode.SetMasterVolumeIntensityMaskRange(lower, upper)

# Control segment overlap behavior
editorNode.SetOverwriteMode(editorNode.OverwriteNone)  # allow overlap
# Other options: OverwriteAllSegments, OverwriteVisibleSegments
```

---

## Segmentation Import/Export

### Export to Labelmap

```python
# All segments to single labelmap
labelmapNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLLabelMapVolumeNode")
slicer.modules.segmentations.logic().ExportAllSegmentsToLabelmapNode(
    segmentationNode, labelmapNode,
    slicer.vtkSegmentation.EXTENT_REFERENCE_GEOMETRY)

# Specific segments only
segmentIds = vtk.vtkStringArray()
segmentIds.InsertNextValue("Cement")
segmentIds.InsertNextValue("Crown")
slicer.vtkSlicerSegmentationsModuleLogic.ExportSegmentsToLabelmapNode(
    segmentationNode, segmentIds, labelmapNode, volumeNode)
```

### Export to 3D Models (STL/OBJ)

```python
# Export all segments as separate model nodes
shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
folder = shNode.CreateFolderItem(shNode.GetSceneItemID(), "Models")
slicer.modules.segmentations.logic().ExportAllSegmentsToModels(
    segmentationNode, folder)

# Save individual model to file
modelNode = slicer.util.getNode("Cement")
slicer.util.exportNode(modelNode, "results/cement_mesh.stl")
```

### Import from Labelmap or Numpy

```python
# From labelmap volume node
seg = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLSegmentationNode")
slicer.modules.segmentations.logic().ImportLabelmapToSegmentationNode(
    labelmapNode, seg)
seg.CreateClosedSurfaceRepresentation()

# From numpy array (via segment binary labelmap)
segmentArray = slicer.util.arrayFromSegmentBinaryLabelmap(
    segmentationNode, segmentId, volumeNode)
segmentArray[:] = 0
segmentArray[my_mask] = 1
slicer.util.updateSegmentBinaryLabelmapFromArray(
    segmentArray, segmentationNode, segmentId, volumeNode)
```

---

## Numpy Integration

### Direct Array Access

```python
# Read volume as numpy array (K, J, I ordering — z, y, x)
voxels = slicer.util.arrayFromVolume(volumeNode)

# Threshold in numpy and write back
voxels[voxels < 100] = 0
slicer.util.arrayFromVolumeModified(volumeNode)  # notify Slicer of changes

# Read segment as binary mask
mask = slicer.util.arrayFromSegmentBinaryLabelmap(
    segmentationNode, segmentId, volumeNode)

# Compute stats on masked region
intensities = voxels[mask > 0]
print(f"Mean: {intensities.mean():.1f}, Std: {intensities.std():.1f}")
print(f"Min: {intensities.min()}, Max: {intensities.max()}")
```

### SimpleITK Integration Inside Slicer

```python
import SimpleITK as sitk
import sitkUtils

# Pull volume from Slicer into SimpleITK
sitkImage = sitkUtils.PullVolumeFromSlicer(volumeNode)

# Apply SimpleITK filter (e.g., Otsu)
otsuFilter = sitk.OtsuMultipleThresholdsImageFilter()
otsuFilter.SetNumberOfThresholds(2)  # 3 classes
labelImage = otsuFilter.Execute(sitkImage)
thresholds = otsuFilter.GetThresholds()

# Push result back to Slicer
outputNode = slicer.mrmlScene.AddNewNodeByClass(
    "vtkMRMLLabelMapVolumeNode", "OtsuLabels")
sitkUtils.PushVolumeToSlicer(labelImage, outputNode)
```

---

## VTK Morphological Filters

For operations not available through Segment Editor effects.

### Dilation / Erosion

```python
# Export segment to process
segmentIds = vtk.vtkStringArray()
segmentIds.InsertNextValue(segmentId)
labelmapNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLLabelMapVolumeNode")
slicer.modules.segmentations.logic().ExportSegmentsToLabelmapNode(
    segmentationNode, segmentIds, labelmapNode)

# Apply VTK dilation
imageData = labelmapNode.GetImageData()
dilateErode = vtk.vtkImageDilateErode3D()
dilateErode.SetInputData(imageData)
dilateErode.SetDilateValue(1)
dilateErode.SetErodeValue(0)
dilateErode.SetKernelSize(3, 3, 3)
dilateErode.Update()
imageData.DeepCopy(dilateErode.GetOutput())

# Import back
slicer.modules.segmentations.logic().ImportLabelmapToSegmentationNode(
    labelmapNode, segmentationNode, segmentIds)

# Cleanup
slicer.mrmlScene.RemoveNode(labelmapNode.GetDisplayNode().GetColorNode())
slicer.mrmlScene.RemoveNode(labelmapNode)
```

---

## Display and Visualization

### 3D Surface Rendering

```python
# Generate closed surface from segmentation
segmentationNode.CreateClosedSurfaceRepresentation()

# Adjust opacity per segment
displayNode = segmentationNode.GetDisplayNode()
displayNode.SetOpacity3D(0.4)  # global opacity
displayNode.SetSegmentOpacity3D("Cement", 0.95)
displayNode.SetSegmentOpacity3D("Crown", 0.15)

# Change segment color
segment = segmentationNode.GetSegmentation().GetSegment("Cement")
segment.SetColor(1.0, 0.76, 0.03)  # yellow
```

### Center View on Segment

```python
position = segmentationNode.GetSegmentCenterRAS(segmentId)
for sliceNode in slicer.util.getNodesByClass("vtkMRMLSliceNode"):
    sliceNode.JumpSliceByCentering(*position)
```

### Resample to Higher Resolution

```python
geometryLogic = slicer.vtkSlicerSegmentationGeometryLogic()
geometryLogic.SetInputSegmentationNode(segmentationNode)
geometryLogic.SetSourceGeometryNode(volumeNode)
geometryLogic.SetOversamplingFactor(2.0)
geometryLogic.SetIsotropicSpacing(True)
geometryLogic.CalculateOutputGeometry()
geometryLogic.SetReferenceImageGeometryInSegmentationNode()
geometryLogic.ResampleLabelmapsInSegmentationNode()
```

---

## Batch Processing Pattern

Template for processing multiple specimens in 3D Slicer's Python console.

```python
import json, os

config_path = "scripts/config/specimens.json"
with open(config_path) as f:
    specimens = json.load(f)

results = []
for specimen_id, info in specimens.items():
    print(f"\n{'='*40}")
    print(f"Processing: {specimen_id}")

    # Load DICOM
    with DICOMUtils.TemporaryDICOMDatabase() as db:
        DICOMUtils.importDicom(info["path"], db)
        DICOMUtils.loadPatientByUID(db.patients()[0])

    volumeNode = slicer.util.getFirstNodeByClassByName(
        "vtkMRMLScalarVolumeNode", None)

    # Create segmentation
    segNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLSegmentationNode")
    segNode.SetReferenceImageGeometryParameterFromVolumeNode(volumeNode)
    # ... apply thresholding, post-processing ...

    # Compute statistics
    import SegmentStatistics
    statLogic = SegmentStatistics.SegmentStatisticsLogic()
    statLogic.getParameterNode().SetParameter("Segmentation", segNode.GetID())
    statLogic.computeStatistics()
    stats = statLogic.getStatistics()

    # Collect results
    for sid in stats["SegmentIDs"]:
        vol = stats[sid, "LabelmapSegmentStatisticsPlugin.volume_mm3"]
        name = segNode.GetSegmentation().GetSegment(sid).GetName()
        results.append({"specimen": specimen_id, "segment": name,
                        "volume_mm3": vol})

    # Cleanup for next specimen
    slicer.mrmlScene.Clear(0)

# Export all results
import pandas as pd
df = pd.DataFrame(results)
df.to_csv("data/results/batch_statistics.csv", index=False)
print(f"\nDone. {len(results)} segments measured.")
```
