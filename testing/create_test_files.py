"""
Generate test NetCDF files for merge testing.

Theme: Remote sensing — satellite imagery (part A) + LiDAR (part B).

Key differences from previous test set:
  - Exercises ALL numeric types: u8, u16, u32, i8, i16, i64, f32, f64, string
  - 3 attribute conflicts (not just 2)
  - 1 variable name conflict (cloud_fraction in both — part_a wins)
  - Smaller files (~5 MB each) for faster round-trips
"""

import netCDF4 as nc
import numpy as np
import os

_dir = os.path.dirname(os.path.abspath(__file__))


def create_part_a(path):
    """
    Part A: Satellite Imagery
    - Dimensions: x=200, y=200, band=6, frame=5
    - Variables: radiance (f32,4D), pixel_class (u8,3D), band_center (f64,1D),
                 frame_timestamp (i64,1D), quality_flag (i8,2D), sensor_label (str,1D),
                 cloud_fraction (f32,2D) ← CONFLICT with part_b
    - Global attributes: 10 (3 conflicts: platform, instrument, processing_level)
    """
    print("Generating part_a.nc (satellite imagery)...")

    nx, ny, n_band, n_frame = 200, 200, 6, 5

    with nc.Dataset(path, "w", format="NETCDF4") as ds:
        ds.createDimension("x", nx)
        ds.createDimension("y", ny)
        ds.createDimension("band", n_band)
        ds.createDimension("frame", n_frame)

        # --- Global attributes (10, with 3 conflicts) ---
        ds.platform = "Sentinel-2A"                             # CONFLICT
        ds.instrument = "MSI"                                   # CONFLICT
        ds.processing_level = "L1C"                             # CONFLICT
        ds.orbit_number = np.int32(12345)
        ds.sun_elevation = np.float64(45.7)
        ds.tile_id = "T33UUP"
        ds.calibration_coeffs = np.array([1.0, 0.98, 1.02, 0.99, 1.01, 0.97], dtype=np.float64)
        ds.spatial_resolution = np.float32(10.0)
        ds.acquisition_date = "2024-06-15"
        ds.crs = "EPSG:32633"

        # --- radiance (float32, 4D) ---
        v = ds.createVariable("radiance", "f4", ("frame", "x", "y", "band"))
        v.units = "W/m2/sr/um"
        v.long_name = "Top-of-Atmosphere Radiance"
        v.standard_name = "toa_outgoing_radiance_per_unit_wavelength"
        print("  Writing radiance (f32, 4D)...", end="", flush=True)
        for f in range(n_frame):
            v[f, :, :, :] = np.random.uniform(10, 500, (nx, ny, n_band)).astype(np.float32)
        print(" done")

        # --- pixel_class (uint8, 3D) ---
        v = ds.createVariable("pixel_class", "u1", ("frame", "x", "y"))
        v.long_name = "Pixel Classification"
        v.flag_values = np.array([0, 1, 2, 3, 4], dtype=np.uint8)
        v.flag_meanings = "clear cloud shadow water snow"
        print("  Writing pixel_class (u8, 3D)...", end="", flush=True)
        for f in range(n_frame):
            v[f, :, :] = np.random.randint(0, 5, (nx, ny), dtype=np.uint8)
        print(" done")

        # --- band_center (float64, 1D) ---
        v = ds.createVariable("band_center", "f8", ("band",))
        v.units = "nm"
        v.long_name = "Band Center Wavelength"
        v[:] = np.array([443, 490, 560, 665, 705, 842], dtype=np.float64)
        print("  Written band_center (f64, 1D)")

        # --- frame_timestamp (int64, 1D) ---
        v = ds.createVariable("frame_timestamp", "i8", ("frame",))
        v.units = "milliseconds since 2024-01-01"
        v.long_name = "Acquisition Timestamp"
        v[:] = np.array([
            1718409600000, 1718413200000, 1718416800000,
            1718420400000, 1718424000000
        ], dtype=np.int64)
        print("  Written frame_timestamp (i64, 1D)")

        # --- quality_flag (int8, 2D) ---
        v = ds.createVariable("quality_flag", "i1", ("x", "y"))
        v.long_name = "Overall Quality Flag"
        v.valid_range = np.array([-1, 3], dtype=np.int8)
        v.comment = "-1=missing, 0=bad, 1=suspect, 2=acceptable, 3=good"
        v[:] = np.random.randint(-1, 4, (nx, ny), dtype=np.int8)
        print("  Written quality_flag (i8, 2D)")

        # --- sensor_label (string, 1D) ---
        v = ds.createVariable("sensor_label", str, ("band",))
        v.long_name = "Sensor Band Label"
        labels = ["B02-Blue", "B03-Green", "B04-Red", "B05-VegRE", "B06-VegRE2", "B08-NIR"]
        for i, lbl in enumerate(labels):
            v[i] = lbl
        print("  Written sensor_label (string, 1D)")

        # --- cloud_fraction (float32, 2D) — CONFLICT: same in part_b ---
        v = ds.createVariable("cloud_fraction", "f4", ("x", "y"))
        v.units = "1"
        v.long_name = "Cloud Fraction (satellite-derived)"
        v.source = "satellite optical"
        v[:] = np.random.uniform(0, 1, (nx, ny)).astype(np.float32)
        print("  Written cloud_fraction (f32, 2D) [CONFLICT var]")

    size = os.path.getsize(path)
    print(f"  Created: {path} ({size / 1024 / 1024:.1f} MB)")
    print(f"  7 variables, 4 dimensions, 10 global attributes\n")


def create_part_b(path):
    """
    Part B: LiDAR Point Cloud Grids
    - Dimensions: x=200 (shared), y=200 (shared), return_num=4, scan=3
    - Variables: height (f64,3D), intensity (u16,3D), scan_angle (i16,2D),
                 num_returns (u8,2D), ground_class (u32,2D), scan_label (str,1D),
                 cloud_fraction (f32,2D) ← CONFLICT with part_a
    - Global attributes: 8 (3 conflicts: platform, instrument, processing_level)
    """
    print("Generating part_b.nc (LiDAR data)...")

    nx, ny = 200, 200  # shared with part_a
    n_return = 4
    n_scan = 3

    with nc.Dataset(path, "w", format="NETCDF4") as ds:
        ds.createDimension("x", nx)
        ds.createDimension("y", ny)
        ds.createDimension("return_num", n_return)
        ds.createDimension("scan", n_scan)

        # --- Global attributes (8, with 3 conflicts) ---
        ds.platform = "Airborne LiDAR"                         # CONFLICT → part_a wins
        ds.instrument = "Leica ALS80"                          # CONFLICT → part_a wins
        ds.processing_level = "L2"                             # CONFLICT → part_a wins
        ds.point_density = np.float64(15.0)
        ds.flight_altitude = np.int32(2000)
        ds.datum = "WGS84"
        ds.classification_scheme = "ASPRS v1.4"
        ds.pulse_rates = np.array([100000, 200000, 400000], dtype=np.int64)

        # --- height (float64, 3D) ---
        v = ds.createVariable("height", "f8", ("x", "y", "return_num"))
        v.units = "m"
        v.long_name = "Elevation Above Geoid"
        v.standard_name = "height_above_geopotential_datum"
        print("  Writing height (f64, 3D)...", end="", flush=True)
        v[:] = np.random.uniform(0, 850, (nx, ny, n_return)).astype(np.float64)
        print(" done")

        # --- intensity (uint16, 3D) ---
        v = ds.createVariable("intensity", "u2", ("x", "y", "return_num"))
        v.long_name = "Return Intensity"
        v.valid_range = np.array([0, 65535], dtype=np.uint16)
        print("  Writing intensity (u16, 3D)...", end="", flush=True)
        v[:] = np.random.randint(100, 40000, (nx, ny, n_return), dtype=np.uint16)
        print(" done")

        # --- scan_angle (int16, 2D) ---
        v = ds.createVariable("scan_angle", "i2", ("x", "y"))
        v.units = "degrees"
        v.long_name = "Scan Angle Rank"
        v.valid_range = np.array([-30, 30], dtype=np.int16)
        v[:] = np.random.randint(-30, 31, (nx, ny), dtype=np.int16)
        print("  Written scan_angle (i16, 2D)")

        # --- num_returns (uint8, 2D) ---
        v = ds.createVariable("num_returns", "u1", ("x", "y"))
        v.long_name = "Number of Returns"
        v[:] = np.random.randint(1, 5, (nx, ny), dtype=np.uint8)
        print("  Written num_returns (u8, 2D)")

        # --- ground_class (uint32, 2D) ---
        v = ds.createVariable("ground_class", "u4", ("x", "y"))
        v.long_name = "Ground Classification Code"
        v.comment = "ASPRS classification: 2=ground, 3=low_veg, 4=med_veg, 5=high_veg, 6=building"
        v[:] = np.random.choice(
            np.array([2, 3, 4, 5, 6], dtype=np.uint32), size=(nx, ny)
        )
        print("  Written ground_class (u32, 2D)")

        # --- scan_label (string, 1D) ---
        v = ds.createVariable("scan_label", str, ("scan",))
        v.long_name = "Scan Pass Label"
        for i, lbl in enumerate(["Pass-North", "Pass-South", "Cross-Strip"]):
            v[i] = lbl
        print("  Written scan_label (string, 1D)")

        # --- cloud_fraction (float32, 2D) — CONFLICT: same name as part_a ---
        v = ds.createVariable("cloud_fraction", "f4", ("x", "y"))
        v.units = "1"
        v.long_name = "Cloud Fraction (LiDAR-derived)"
        v.source = "lidar backscatter"
        # Write DIFFERENT data than part_a — merge should keep part_a's version
        v[:] = np.random.uniform(0, 0.5, (nx, ny)).astype(np.float32)
        print("  Written cloud_fraction (f32, 2D) [CONFLICT var — should be skipped]")

    size = os.path.getsize(path)
    print(f"  Created: {path} ({size / 1024 / 1024:.1f} MB)")
    print(f"  7 variables, 4 dimensions, 8 global attributes\n")


if __name__ == "__main__":
    a_path = os.path.join(_dir, "part_a.nc")
    b_path = os.path.join(_dir, "part_b.nc")

    np.random.seed(42)  # reproducible for verification

    create_part_a(a_path)
    create_part_b(b_path)

    print("=" * 60)
    print("MERGE TEST MATRIX")
    print("=" * 60)
    print()
    print("Shared dimensions:       x=200, y=200")
    print("Part A only:             band=6, frame=5")
    print("Part B only:             return_num=4, scan=3")
    print()
    print("Attribute conflicts (3): platform, instrument, processing_level")
    print("  → part_a wins: 'Sentinel-2A', 'MSI', 'L1C'")
    print()
    print("Variable conflict (1):   cloud_fraction (f32, 2D)")
    print("  → part_a version kept (satellite-derived)")
    print("  → part_b version skipped (LiDAR-derived)")
    print()
    print("Part A vars (7): radiance(4D,f32), pixel_class(3D,u8),")
    print("                 band_center(1D,f64), frame_timestamp(1D,i64),")
    print("                 quality_flag(2D,i8), sensor_label(1D,str),")
    print("                 cloud_fraction(2D,f32)")
    print("Part B vars (7): height(3D,f64), intensity(3D,u16),")
    print("                 scan_angle(2D,i16), num_returns(2D,u8),")
    print("                 ground_class(2D,u32), scan_label(1D,str),")
    print("                 cloud_fraction(2D,f32) [skipped — conflict]")
    print()
    print("Merged output: 13 unique variables, 6 dimensions, 15 attributes")
    print("Types covered: f32, f64, u8, u16, u32, i8, i16, i64, string")
    print("Ranks: 1D, 2D, 3D, 4D")
    print()
    print("Ready to upload!")
