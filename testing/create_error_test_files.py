"""
Generate small test files for error-scenario testing.

Creates:
  error_dim_a.nc  — time=5, lat=3, has 'temperature'
  error_dim_b.nc  — time=10, lat=3, has 'humidity'  (time CONFLICTS with part_a)
  not_netcdf.txt  — plain text file to test INVALID_FILE rejection

Usage:
  python create_error_test_files.py

Then manually test via the web UI:
  1. Upload error_dim_a.nc as Part A, error_dim_b.nc as Part B → merge
     Expected: 422 DIMENSION_MISMATCH "dimension 'time' has size 10 in part_b but size 5 in part_a"

  2. Upload not_netcdf.txt as Part A
     Expected: 400 INVALID_FILE "not a valid NetCDF file (bad magic bytes: ...)"

  3. Upload error_dim_a.nc as Part A only, then merge
     Expected: 404 NOT_FOUND "part_b not found for '...' — upload it first"
"""

import netCDF4 as nc
import numpy as np
import os

_dir = os.path.dirname(os.path.abspath(__file__))


def create_dim_conflict_files():
    # Part A: time=5, lat=3
    path_a = os.path.join(_dir, "error_dim_a.nc")
    with nc.Dataset(path_a, "w", format="NETCDF4") as ds:
        ds.title = "Dimension Conflict Test A"
        ds.createDimension("time", 5)
        ds.createDimension("lat", 3)
        var = ds.createVariable("temperature", "f4", ("time", "lat"))
        var.units = "K"
        var[:] = np.random.random((5, 3)).astype(np.float32) * 100 + 200
    print(f"Created {path_a}  (time=5, lat=3)")

    # Part B: time=10, lat=3  ← time CONFLICTS (5 vs 10)
    path_b = os.path.join(_dir, "error_dim_b.nc")
    with nc.Dataset(path_b, "w", format="NETCDF4") as ds:
        ds.title = "Dimension Conflict Test B"
        ds.createDimension("time", 10)   # <-- CONFLICT
        ds.createDimension("lat", 3)
        var = ds.createVariable("humidity", "f4", ("time", "lat"))
        var.units = "percent"
        var[:] = np.random.random((10, 3)).astype(np.float32) * 50 + 30
    print(f"Created {path_b}  (time=10, lat=3)  ← time conflicts!")


def create_invalid_file():
    path = os.path.join(_dir, "not_netcdf.txt")
    with open(path, "w") as f:
        f.write("This is NOT a NetCDF file.\nIt's just plain text.\n")
    print(f"Created {path}  (plain text, will fail magic byte check)")


if __name__ == "__main__":
    print("=== Generating error test files ===\n")
    create_dim_conflict_files()
    create_invalid_file()
    print("\n=== Done! ===")
    print()
    print("Test scenarios:")
    print("  1. DIMENSION MISMATCH: Upload error_dim_a.nc + error_dim_b.nc → merge")
    print("     → 422 DIMENSION_MISMATCH")
    print()
    print("  2. INVALID FILE: Upload not_netcdf.txt as Part A")
    print("     → 400 INVALID_FILE")
    print()
    print("  3. MISSING PART: Upload only error_dim_a.nc as Part A → merge")
    print("     → 404 NOT_FOUND (part_b missing)")
