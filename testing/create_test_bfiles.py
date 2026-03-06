"""
Generate large (~1 GB each) test NetCDF files for merge testing.

Theme: Remote sensing — satellite imagery (part A) + full-waveform LiDAR (part B).

Approximate file sizes:
  part_a: ~1.04 GB  (dominated by radiance: f32, 4D, frame×x×y×band)
  part_b: ~1.06 GB  (dominated by lidar_return: f32, 4D, x×y×return_num×time_bin
                      and height: f64, 3D, x×y×return_num)

Shared dimensions (compatible, same size):
  x=1600, y=1600

Attribute conflicts (3):  platform, instrument, processing_level  → part_a wins
Variable conflict (1):    cloud_fraction (f32, 2D)                → part_a wins

Types covered: f32, f64, u8, u16, u32, i8, i16, i64, string
Ranks: 1D, 2D, 3D, 4D
"""

import netCDF4 as nc
import numpy as np
import os

_dir = os.path.dirname(os.path.abspath(__file__))

# Shared spatial grid — must be identical in both files
NX, NY = 1600, 1600


def create_part_a(path):
    """
    Part A: Satellite Imagery  (~1.04 GB on disk)
    Dimensions: x=1600, y=1600, band=10, frame=10
    Variables:
      radiance        (f32, 4D: frame×x×y×band)   ~1,024 MB  ← dominant
      pixel_class     (u8,  3D: frame×x×y)            ~24 MB
      quality_flag    (i8,  2D: x×y)                  ~2.4 MB
      cloud_fraction  (f32, 2D: x×y)                  ~9.8 MB  [CONFLICT]
      band_center     (f64, 1D: band)                  tiny
      frame_timestamp (i64, 1D: frame)                 tiny
      sensor_label    (str, 1D: band)                  tiny
    """
    print("Generating part_a.nc (satellite imagery, ~1 GB)...")

    n_band, n_frame = 10, 10

    with nc.Dataset(path, "w", format="NETCDF4") as ds:
        ds.createDimension("x",     NX)
        ds.createDimension("y",     NY)
        ds.createDimension("band",  n_band)
        ds.createDimension("frame", n_frame)

        # --- Global attributes (10, with 3 conflicts) ---
        ds.platform          = "Sentinel-2A"                                      # CONFLICT
        ds.instrument        = "MSI"                                               # CONFLICT
        ds.processing_level  = "L1C"                                               # CONFLICT
        ds.orbit_number      = np.int32(12345)
        ds.sun_elevation     = np.float64(45.7)
        ds.tile_id           = "T33UUP"
        ds.calibration_coeffs = np.array([1.0, 0.98, 1.02, 0.99, 1.01,
                                           0.97, 1.03, 0.96, 1.04, 0.95],
                                          dtype=np.float64)
        ds.spatial_resolution = np.float32(10.0)
        ds.acquisition_date  = "2024-06-15"
        ds.crs               = "EPSG:32633"

        # --- radiance (float32, 4D) — dominant variable ~1 GB ---
        v = ds.createVariable("radiance", "f4", ("frame", "x", "y", "band"))
        v.units         = "W/m2/sr/um"
        v.long_name     = "Top-of-Atmosphere Radiance"
        v.standard_name = "toa_outgoing_radiance_per_unit_wavelength"
        # Write frame-by-frame (~102 MB each) to avoid peak RAM spike
        print(f"  Writing radiance (f32, 4D, {n_frame}×{NX}×{NY}×{n_band})...")
        for f in range(n_frame):
            v[f, :, :, :] = np.random.uniform(10, 500, (NX, NY, n_band)).astype(np.float32)
            print(f"    frame {f+1}/{n_frame} written")

        # --- pixel_class (uint8, 3D) ---
        v = ds.createVariable("pixel_class", "u1", ("frame", "x", "y"))
        v.long_name     = "Pixel Classification"
        v.flag_values   = np.array([0, 1, 2, 3, 4], dtype=np.uint8)
        v.flag_meanings = "clear cloud shadow water snow"
        print(f"  Writing pixel_class (u8, 3D, {n_frame}×{NX}×{NY})...")
        for f in range(n_frame):
            v[f, :, :] = np.random.randint(0, 5, (NX, NY), dtype=np.uint8)
        print("    done")

        # --- band_center (float64, 1D) ---
        v           = ds.createVariable("band_center", "f8", ("band",))
        v.units     = "nm"
        v.long_name = "Band Center Wavelength"
        v[:]        = np.linspace(443, 1000, n_band, dtype=np.float64)
        print("  Written band_center (f64, 1D)")

        # --- frame_timestamp (int64, 1D) ---
        v           = ds.createVariable("frame_timestamp", "i8", ("frame",))
        v.units     = "milliseconds since 2024-01-01"
        v.long_name = "Acquisition Timestamp"
        v[:]        = np.arange(n_frame, dtype=np.int64) * 3_600_000 + 1_718_409_600_000
        print("  Written frame_timestamp (i64, 1D)")

        # --- quality_flag (int8, 2D) ---
        v               = ds.createVariable("quality_flag", "i1", ("x", "y"))
        v.long_name     = "Overall Quality Flag"
        v.valid_range   = np.array([-1, 3], dtype=np.int8)
        v.comment       = "-1=missing, 0=bad, 1=suspect, 2=acceptable, 3=good"
        v[:]            = np.random.randint(-1, 4, (NX, NY), dtype=np.int8)
        print("  Written quality_flag (i8, 2D)")

        # --- sensor_label (string, 1D) ---
        v           = ds.createVariable("sensor_label", str, ("band",))
        v.long_name = "Sensor Band Label"
        labels      = [f"B{i+1:02d}" for i in range(n_band)]
        for i, lbl in enumerate(labels):
            v[i] = lbl
        print("  Written sensor_label (string, 1D)")

        # --- cloud_fraction (float32, 2D) — CONFLICT: same name as part_b ---
        v           = ds.createVariable("cloud_fraction", "f4", ("x", "y"))
        v.units     = "1"
        v.long_name = "Cloud Fraction (satellite-derived)"
        v.source    = "satellite optical"
        v[:]        = np.random.uniform(0, 1, (NX, NY)).astype(np.float32)
        print("  Written cloud_fraction (f32, 2D) [CONFLICT var — part_a version kept]")

    size = os.path.getsize(path)
    print(f"\n  Created: {path}")
    print(f"  Size: {size / 1024 / 1024 / 1024:.2f} GB  ({size / 1024 / 1024:.0f} MB)")
    print(f"  7 variables, 4 dimensions, 10 global attributes\n")


def create_part_b(path):
    """
    Part B: Full-Waveform LiDAR  (~1.06 GB on disk)
    Dimensions: x=1600(shared), y=1600(shared), return_num=6, time_bin=16, scan=3
    Variables:
      lidar_return  (f32, 4D: x×y×return_num×time_bin)  ~937 MB  ← dominant
      height        (f64, 3D: x×y×return_num)            ~117 MB
      intensity     (u16, 3D: x×y×return_num)             ~29 MB
      scan_angle    (i16, 2D: x×y)                        ~4.9 MB
      num_returns   (u8,  2D: x×y)                        ~2.4 MB
      ground_class  (u32, 2D: x×y)                        ~9.8 MB
      cloud_fraction(f32, 2D: x×y)                        ~9.8 MB  [CONFLICT]
      scan_label    (str, 1D: scan)                        tiny
    """
    print("Generating part_b.nc (full-waveform LiDAR, ~1 GB)...")

    n_return  = 6
    n_time    = 16   # waveform time bins
    n_scan    = 3
    CHUNK_X   = 200  # write lidar_return in chunks of 200 rows (~118 MB each)

    with nc.Dataset(path, "w", format="NETCDF4") as ds:
        ds.createDimension("x",          NX)
        ds.createDimension("y",          NY)
        ds.createDimension("return_num", n_return)
        ds.createDimension("time_bin",   n_time)
        ds.createDimension("scan",       n_scan)

        # --- Global attributes (8, with 3 conflicts) ---
        ds.platform             = "Airborne LiDAR"       # CONFLICT → part_a wins
        ds.instrument           = "Leica ALS80"          # CONFLICT → part_a wins
        ds.processing_level     = "L2"                   # CONFLICT → part_a wins
        ds.point_density        = np.float64(15.0)
        ds.flight_altitude      = np.int32(2000)
        ds.datum                = "WGS84"
        ds.classification_scheme = "ASPRS v1.4"
        ds.pulse_rate_hz        = np.int64(400_000)

        # --- lidar_return (float32, 4D) — dominant variable ~937 MB ---
        v = ds.createVariable("lidar_return", "f4",
                               ("x", "y", "return_num", "time_bin"))
        v.units     = "mV"
        v.long_name = "Full-Waveform LiDAR Return Amplitude"
        v.comment   = "Digitised waveform voltage per time bin per return"
        print(f"  Writing lidar_return (f32, 4D, {NX}×{NY}×{n_return}×{n_time})...")
        for x0 in range(0, NX, CHUNK_X):
            x1 = min(x0 + CHUNK_X, NX)
            v[x0:x1, :, :, :] = np.random.uniform(
                0, 1000, (x1 - x0, NY, n_return, n_time)
            ).astype(np.float32)
            print(f"    rows {x0}–{x1-1} written")

        # --- height (float64, 3D) ~117 MB ---
        v           = ds.createVariable("height", "f8", ("x", "y", "return_num"))
        v.units     = "m"
        v.long_name = "Elevation Above Geoid"
        v.standard_name = "height_above_geopotential_datum"
        print(f"  Writing height (f64, 3D, {NX}×{NY}×{n_return})...")
        for x0 in range(0, NX, CHUNK_X):
            x1 = min(x0 + CHUNK_X, NX)
            v[x0:x1, :, :] = np.random.uniform(0, 850, (x1 - x0, NY, n_return)).astype(np.float64)
        print("    done")

        # --- intensity (uint16, 3D) ~29 MB ---
        v               = ds.createVariable("intensity", "u2", ("x", "y", "return_num"))
        v.long_name     = "Return Intensity"
        v.valid_range   = np.array([0, 65535], dtype=np.uint16)
        print(f"  Writing intensity (u16, 3D)...")
        for x0 in range(0, NX, CHUNK_X):
            x1 = min(x0 + CHUNK_X, NX)
            v[x0:x1, :, :] = np.random.randint(100, 40000, (x1 - x0, NY, n_return), dtype=np.uint16)
        print("    done")

        # --- scan_angle (int16, 2D) ---
        v             = ds.createVariable("scan_angle", "i2", ("x", "y"))
        v.units       = "degrees"
        v.long_name   = "Scan Angle Rank"
        v.valid_range = np.array([-30, 30], dtype=np.int16)
        v[:]          = np.random.randint(-30, 31, (NX, NY), dtype=np.int16)
        print("  Written scan_angle (i16, 2D)")

        # --- num_returns (uint8, 2D) ---
        v           = ds.createVariable("num_returns", "u1", ("x", "y"))
        v.long_name = "Number of Returns per Pulse"
        v[:]        = np.random.randint(1, n_return + 1, (NX, NY), dtype=np.uint8)
        print("  Written num_returns (u8, 2D)")

        # --- ground_class (uint32, 2D) ---
        v           = ds.createVariable("ground_class", "u4", ("x", "y"))
        v.long_name = "Ground Classification Code"
        v.comment   = "ASPRS: 2=ground, 3=low_veg, 4=med_veg, 5=high_veg, 6=building"
        v[:]        = np.random.choice(
            np.array([2, 3, 4, 5, 6], dtype=np.uint32), size=(NX, NY)
        )
        print("  Written ground_class (u32, 2D)")

        # --- scan_label (string, 1D) ---
        v           = ds.createVariable("scan_label", str, ("scan",))
        v.long_name = "Scan Pass Label"
        for i, lbl in enumerate(["Pass-North", "Pass-South", "Cross-Strip"]):
            v[i] = lbl
        print("  Written scan_label (string, 1D)")

        # --- cloud_fraction (float32, 2D) — CONFLICT: same name as part_a ---
        v           = ds.createVariable("cloud_fraction", "f4", ("x", "y"))
        v.units     = "1"
        v.long_name = "Cloud Fraction (LiDAR-derived)"
        v.source    = "lidar backscatter"
        v[:]        = np.random.uniform(0, 0.5, (NX, NY)).astype(np.float32)
        print("  Written cloud_fraction (f32, 2D) [CONFLICT var — will be skipped]")

    size = os.path.getsize(path)
    print(f"\n  Created: {path}")
    print(f"  Size: {size / 1024 / 1024 / 1024:.2f} GB  ({size / 1024 / 1024:.0f} MB)")
    print(f"  8 variables, 5 dimensions, 8 global attributes\n")


if __name__ == "__main__":
    a_path = os.path.join(_dir, "part_a.nc")
    b_path = os.path.join(_dir, "part_b.nc")

    np.random.seed(42)

    create_part_a(a_path)
    create_part_b(b_path)

    print("=" * 60)
    print("MERGE TEST MATRIX")
    print("=" * 60)
    print()
    print(f"Shared dimensions:       x={NX}, y={NY}")
    print("Part A only:             band=10, frame=10")
    print("Part B only:             return_num=6, time_bin=16, scan=3")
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
    print("Part B vars (8): lidar_return(4D,f32), height(3D,f64),")
    print("                 intensity(3D,u16), scan_angle(2D,i16),")
    print("                 num_returns(2D,u8), ground_class(2D,u32),")
    print("                 scan_label(1D,str),")
    print("                 cloud_fraction(2D,f32) [skipped — conflict]")
    print()
    print("Merged output: 14 unique variables, 7 dimensions, 15 attributes")
    print("Types covered: f32, f64, u8, u16, u32, i8, i16, i64, string")
    print("Ranks: 1D, 2D, 3D, 4D")
    print()
    print("Ready to upload!")
