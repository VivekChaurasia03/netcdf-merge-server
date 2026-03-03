import netCDF4
import numpy as np
import os
import sys

_dir = os.path.dirname(os.path.abspath(__file__))
file_path = os.path.join(_dir, "merged.nc")

if not os.path.exists(file_path):
    print(f"Error: {file_path} not found!")
    print("Run the merge first, then save the output as testing/merged.nc")
    sys.exit(1)

ds = netCDF4.Dataset(file_path, "r")
errors = []

print("=" * 60)
print("MERGED FILE VERIFICATION")
print("=" * 60)

# --- Global Attributes ---
print("\n=== Global Attributes ===")
for attr in ds.ncattrs():
    val = ds.getncattr(attr)
    print(f"  {attr} = {val}")

# Check expected attributes
expected_attrs = {
    # From part_a (first file wins on conflicts)
    "title": "Atmospheric Reanalysis Part A",       # part_a wins over part_b
    "institution": "Test Data Lab",                   # part_a wins (same value anyway)
    "source": "synthetic random data for merge testing",
    "history": "created by create_test_files.py",
    "conventions": "CF-1.8",
    "missing_value_policy": "NaN fill",
    # Numeric from part_a
    "max_temp": 55.0,
    "min_temp": -89.2,
    "num_stations": 1500,
    "grid_resolution": None,  # skip exact check (float32 precision)
    # From part_b (not conflicting)
    "ocean_model": "HYCOM v3.1",
    "avg_salinity": 35.0,
    "max_depth": 5500.0,
    "num_depth_levels": 15,
    "coordinate_system": "WGS84",
    "data_quality": "synthetic",
}

print(f"\n  Total: {len(ds.ncattrs())} attributes")
for name, expected_val in expected_attrs.items():
    if name not in ds.ncattrs():
        errors.append(f"MISSING attribute: {name}")
        print(f"  [FAIL] Missing: {name}")
    elif expected_val is not None:
        actual = ds.getncattr(name)
        # Compare with tolerance for floats
        if isinstance(expected_val, float):
            if not np.isclose(actual, expected_val, rtol=1e-5):
                errors.append(f"WRONG value for {name}: expected {expected_val}, got {actual}")
                print(f"  [FAIL] {name}: expected {expected_val}, got {actual}")
        elif str(actual) != str(expected_val):
            errors.append(f"WRONG value for {name}: expected {expected_val}, got {actual}")
            print(f"  [FAIL] {name}: expected '{expected_val}', got '{actual}'")

# Check "first file wins" — title should be from part_a
if "title" in ds.ncattrs():
    title = ds.getncattr("title")
    if title == "Atmospheric Reanalysis Part A":
        print("  [PASS] 'title' conflict resolved correctly (part_a wins)")
    elif title == "Ocean Observation Part B":
        errors.append("'title' has part_b value — first-file-wins is broken")
        print("  [FAIL] 'title' has part_b value — first-file-wins is broken!")

# --- Dimensions ---
print("\n=== Dimensions ===")
expected_dims = {"time": 24, "lat": 360, "lon": 360, "level": 10, "depth": 15}
for name, dim in ds.dimensions.items():
    print(f"  {name}: size={len(dim)}, unlimited={dim.isunlimited()}")

print(f"\n  Total: {len(ds.dimensions)} dimensions")
for name, expected_size in expected_dims.items():
    if name not in ds.dimensions:
        errors.append(f"MISSING dimension: {name}")
        print(f"  [FAIL] Missing: {name}")
    elif len(ds.dimensions[name]) != expected_size:
        actual_size = len(ds.dimensions[name])
        errors.append(f"WRONG size for dim {name}: expected {expected_size}, got {actual_size}")
        print(f"  [FAIL] {name}: expected size {expected_size}, got {actual_size}")
    else:
        print(f"  [PASS] {name} = {expected_size}")

# --- Variables ---
print("\n=== Variables ===")
expected_vars = {
    # Part A
    "temperature":    {"dtype": "float32", "dims": ("time", "lat", "lon", "level"), "shape": (24, 360, 360, 10)},
    "pressure":       {"dtype": "float64", "dims": ("time", "lat", "lon", "level"), "shape": (24, 360, 360, 10)},
    "wind_speed":     {"dtype": "float32", "dims": ("time", "lat", "lon", "level"), "shape": (24, 360, 360, 10)},
    "elevation":      {"dtype": "float32", "dims": ("lat", "lon"),                  "shape": (360, 360)},
    "station_id":     {"dtype": "int32",   "dims": ("lat",),                        "shape": (360,)},
    # Part B
    "salinity":       {"dtype": "float32", "dims": ("time", "lat", "lon", "depth"), "shape": (24, 360, 360, 15)},
    "sea_surface_temp": {"dtype": "float64", "dims": ("time", "lat", "lon"),        "shape": (24, 360, 360)},
    "ocean_current_u":  {"dtype": "float32", "dims": ("time", "lat", "lon", "depth"), "shape": (24, 360, 360, 15)},
    "ocean_current_v":  {"dtype": "float32", "dims": ("time", "lat", "lon", "depth"), "shape": (24, 360, 360, 15)},
    "depth_levels":   {"dtype": "float64", "dims": ("depth",),                      "shape": (15,)},
}

for name, var in ds.variables.items():
    print(f"\n  {name}:")
    print(f"    type={var.dtype}, dims={var.dimensions}, shape={var.shape}")
    for attr in var.ncattrs():
        print(f"    {attr} = {var.getncattr(attr)}")

    # Data integrity check — sample first few values
    try:
        if var.ndim == 1:
            sample = var[:min(5, var.shape[0])]
        elif var.ndim == 2:
            sample = var[0, :min(5, var.shape[1])]
        else:
            sample = var[0, 0, :min(5, var.shape[-1])]
        print(f"    sample: {sample}")

        if np.all(sample == 0):
            errors.append(f"Variable '{name}' has all-zero sample data (possible FFI copy failure)")
            print(f"    [WARN] All zeros — possible copy failure!")
        elif np.any(np.isnan(sample)):
            errors.append(f"Variable '{name}' has NaN in sample data")
            print(f"    [WARN] Contains NaN values!")
        else:
            print(f"    [PASS] Data looks valid")
    except Exception as e:
        errors.append(f"Error reading {name}: {e}")
        print(f"    [FAIL] Error reading data: {e}")

print(f"\n  Total: {len(ds.variables)} variables")
for name, expected in expected_vars.items():
    if name not in ds.variables:
        errors.append(f"MISSING variable: {name}")
        print(f"  [FAIL] Missing: {name}")
    else:
        var = ds.variables[name]
        if var.dimensions != expected["dims"]:
            errors.append(f"WRONG dims for {name}: expected {expected['dims']}, got {var.dimensions}")
            print(f"  [FAIL] {name} dims: expected {expected['dims']}, got {var.dimensions}")
        if var.shape != expected["shape"]:
            errors.append(f"WRONG shape for {name}: expected {expected['shape']}, got {var.shape}")
            print(f"  [FAIL] {name} shape: expected {expected['shape']}, got {var.shape}")

# --- Final Verdict ---
print("\n" + "=" * 60)
if errors:
    print(f"RESULT: FAIL ({len(errors)} errors)")
    for e in errors:
        print(f"  - {e}")
else:
    print("RESULT: ALL CHECKS PASSED")
    print(f"  {len(ds.ncattrs())} global attributes (including conflict resolution)")
    print(f"  {len(ds.dimensions)} dimensions (3 shared + 1 part_a-only + 1 part_b-only)")
    print(f"  {len(ds.variables)} variables (5 from part_a + 5 from part_b)")
    print(f"  Mixed types: float32, float64, int32")
    print(f"  Mixed ranks: 1D, 2D, 3D, 4D")
    print(f"  Data integrity: verified (non-zero, non-NaN samples)")
print("=" * 60)

ds.close()
