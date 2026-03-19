# Micro-CT volumetric analysis 

of void formation in cemented lithium disilicate crowns. Evaluates two CAD/CAM cement spacer settings (manufacturer-recommended vs. 120 µm) across three resin cements (Variolink LC, Panavia V5, Bisco All Universal).

## Micro-CT Segmentation Pipeline

The analysis pipeline segments DICOM scans to measure cement volume, void volume, and void percentage.

### Quick Start

```bash
# Install dependencies
pip install -r scripts/requirements.txt

# Step 1: Calibrate thresholds on a specimen (run once)
python scripts/segment_cement.py calibrate 12-9

# Step 2: Segment and measure a single specimen
python scripts/segment_cement.py segment 12-9

# Step 3: Batch process all specimens
python scripts/segment_cement.py batch
```

### Adding New Specimens

1. Place the DICOM folder in `data/` (e.g., `data/NEW-ID_DICOM/`)
2. Add the specimen to `scripts/config/specimens.json`:
   ```json
   {
       "12-9": {"path": "data/12-9_DICOM"},
       "NEW-ID": {"path": "data/NEW-ID_DICOM"}
   }
   ```
3. Run `python scripts/segment_cement.py segment NEW-ID`
4. Check the visual QC images in `data/results/NEW-ID/`

### Output Files

| File | Description |
|------|-------------|
| `data/results/{id}/histogram.png` | Gray value histogram with threshold lines |
| `data/results/{id}/slice_NNNN.png` | Labeled cross-sections (blue=crown, green=die, yellow=cement, red=voids) |
| `data/results/{id}/measurements.json` | Per-specimen volume measurements |
| `data/results/results_summary.csv` | All specimens in one CSV (for R/statistical analysis) |

### Options

```bash
# Export every 25th slice instead of every 50th
python scripts/segment_cement.py segment 12-9 --slice-interval 25

# Visual QC only (no measurements)
python scripts/segment_cement.py segment 12-9 --qc-only

# Batch with custom interval
python scripts/segment_cement.py batch --slice-interval 25
```

### Threshold Adjustment

If the auto-calibrated thresholds don't look right (check `histogram.png`), manually edit `scripts/config/thresholds.json`:
```json
{"T1": 6137, "T2": 8172, "T3": 12242}
```
- **T1**: air vs cement boundary
- **T2**: cement vs die boundary
- **T3**: die vs crown boundary

For a specimen that needs different thresholds, add overrides in `scripts/config/specimens.json`:
```json
{"12-9": {"path": "data/12-9_DICOM", "T1": 6200}}
```

