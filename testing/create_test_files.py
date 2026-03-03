import netCDF4 as nc
import numpy as np
import os

_dir = os.path.dirname(os.path.abspath(__file__))


def create_part_a(path, target_mb=500):
    """
    Part A: Atmospheric data
    - Dimensions: time, lat, lon, level
    - Variables: temperature (f32, 3D), pressure (f64, 3D), wind_speed (f32, 3D),
                 station_id (i32, 1D), elevation (f32, 2D)
    - Global attributes: several, including numeric and string types
    """
    print(f"Generating part_a.nc (~{target_mb} MB)...")

    # Size the main 3D grid so the total file is roughly target_mb
    # Main 3D vars: temperature(f32) + pressure(f64) + wind_speed(f32) = 4+8+4 = 16 bytes/element
    # Plus elevation(f32, 2D) and station_id(i32, 1D) — small relative to 3D
    # Target ~500 MB total: 500 * 1024^2 / 16 ~ 32M elements for 3D
    n_time = 24
    n_lat = 360
    n_lon = 360
    n_level = 10
    total_3d = n_time * n_lat * n_lon * n_level  # 31,104,000

    print(f"  3D grid: time={n_time}, lat={n_lat}, lon={n_lon}, level={n_level} ({total_3d:,} elements)")

    with nc.Dataset(path, "w", format="NETCDF4") as ds:
        # --- Dimensions ---
        ds.createDimension("time", n_time)
        ds.createDimension("lat", n_lat)
        ds.createDimension("lon", n_lon)
        ds.createDimension("level", n_level)

        # --- Global attributes (diverse types) ---
        ds.title = "Atmospheric Reanalysis Part A"
        ds.institution = "Test Data Lab"
        ds.source = "synthetic random data for merge testing"
        ds.history = "created by create_test_files.py"
        ds.max_temp = np.float64(55.0)
        ds.min_temp = np.float64(-89.2)
        ds.num_stations = np.int32(1500)
        ds.grid_resolution = np.float32(0.25)
        ds.conventions = "CF-1.8"
        ds.missing_value_policy = "NaN fill"

        # --- Variable: temperature (float32, 4D) ---
        v = ds.createVariable("temperature", "f4", ("time", "lat", "lon", "level"),
                              chunksizes=(1, 90, 90, n_level))
        v.units = "K"
        v.long_name = "Air Temperature"
        v.standard_name = "air_temperature"
        v.valid_range = np.array([180.0, 330.0], dtype=np.float32)
        # Fill in chunks to avoid 500MB all-at-once allocation
        print("  Writing temperature...", end="", flush=True)
        for t in range(n_time):
            v[t, :, :, :] = np.random.uniform(200, 320, (n_lat, n_lon, n_level)).astype(np.float32)
        print(" done")

        # --- Variable: pressure (float64, 4D) ---
        v = ds.createVariable("pressure", "f8", ("time", "lat", "lon", "level"),
                              chunksizes=(1, 90, 90, n_level))
        v.units = "Pa"
        v.long_name = "Atmospheric Pressure"
        v.standard_name = "air_pressure"
        print("  Writing pressure...", end="", flush=True)
        for t in range(n_time):
            v[t, :, :, :] = np.random.uniform(10000, 101325, (n_lat, n_lon, n_level)).astype(np.float64)
        print(" done")

        # --- Variable: wind_speed (float32, 4D) ---
        v = ds.createVariable("wind_speed", "f4", ("time", "lat", "lon", "level"),
                              chunksizes=(1, 90, 90, n_level))
        v.units = "m/s"
        v.long_name = "Wind Speed"
        v.standard_name = "wind_speed"
        print("  Writing wind_speed...", end="", flush=True)
        for t in range(n_time):
            v[t, :, :, :] = np.random.uniform(0, 80, (n_lat, n_lon, n_level)).astype(np.float32)
        print(" done")

        # --- Variable: elevation (float32, 2D — lat x lon, no time) ---
        v = ds.createVariable("elevation", "f4", ("lat", "lon"))
        v.units = "m"
        v.long_name = "Surface Elevation"
        v[:] = np.random.uniform(-400, 8850, (n_lat, n_lon)).astype(np.float32)
        print("  Written elevation (2D)")

        # --- Variable: station_id (int32, 1D — just lat dim) ---
        v = ds.createVariable("station_id", "i4", ("lat",))
        v.long_name = "Station Identifier"
        v[:] = np.arange(1, n_lat + 1, dtype=np.int32)
        print("  Written station_id (1D)")

    size = os.path.getsize(path)
    print(f"  Created: {path} ({size / 1024 / 1024:.1f} MB)")
    print(f"  5 variables, 4 dimensions, 10 global attributes\n")


def create_part_b(path, target_mb=500):
    """
    Part B: Ocean data
    - Dimensions: time (same size as part_a!), depth, lat, lon (same size as part_a!)
    - Variables: salinity (f32, 4D), sea_surface_temp (f64, 3D), ocean_current_u (f32, 4D),
                 ocean_current_v (f32, 4D), depth_levels (f64, 1D)
    - Global attributes: different from part_a, plus one shared name to test "first file wins"
    - Shared dimensions: time=24, lat=360, lon=360 (must match part_a exactly)
    - New dimension: depth (does not exist in part_a)
    """
    print(f"Generating part_b.nc (~{target_mb} MB)...")

    n_time = 24       # shared with part_a (same size — no conflict)
    n_lat = 360       # shared with part_a
    n_lon = 360       # shared with part_a
    n_depth = 15      # new dimension, only in part_b

    total_4d = n_time * n_lat * n_lon * n_depth  # 46,656,000

    print(f"  4D grid: time={n_time}, lat={n_lat}, lon={n_lon}, depth={n_depth} ({total_4d:,} elements)")

    with nc.Dataset(path, "w", format="NETCDF4") as ds:
        # --- Dimensions ---
        ds.createDimension("time", n_time)
        ds.createDimension("lat", n_lat)
        ds.createDimension("lon", n_lon)
        ds.createDimension("depth", n_depth)

        # --- Global attributes ---
        ds.title = "Ocean Observation Part B"       # CONFLICT: same name as part_a → part_a wins
        ds.institution = "Test Data Lab"            # CONFLICT: same name → part_a wins
        ds.ocean_model = "HYCOM v3.1"
        ds.avg_salinity = np.float64(35.0)
        ds.max_depth = np.float64(5500.0)
        ds.num_depth_levels = np.int32(n_depth)
        ds.coordinate_system = "WGS84"
        ds.data_quality = "synthetic"

        # --- Variable: salinity (float32, 4D) ---
        v = ds.createVariable("salinity", "f4", ("time", "lat", "lon", "depth"),
                              chunksizes=(1, 90, 90, n_depth))
        v.units = "PSU"
        v.long_name = "Sea Water Salinity"
        v.standard_name = "sea_water_salinity"
        print("  Writing salinity...", end="", flush=True)
        for t in range(n_time):
            v[t, :, :, :] = np.random.uniform(30, 40, (n_lat, n_lon, n_depth)).astype(np.float32)
        print(" done")

        # --- Variable: sea_surface_temp (float64, 3D — no depth) ---
        v = ds.createVariable("sea_surface_temp", "f8", ("time", "lat", "lon"),
                              chunksizes=(1, 90, 90))
        v.units = "K"
        v.long_name = "Sea Surface Temperature"
        v.standard_name = "sea_surface_temperature"
        print("  Writing sea_surface_temp...", end="", flush=True)
        for t in range(n_time):
            v[t, :, :] = np.random.uniform(270, 305, (n_lat, n_lon)).astype(np.float64)
        print(" done")

        # --- Variable: ocean_current_u (float32, 4D) ---
        v = ds.createVariable("ocean_current_u", "f4", ("time", "lat", "lon", "depth"),
                              chunksizes=(1, 90, 90, n_depth))
        v.units = "m/s"
        v.long_name = "Eastward Ocean Current"
        v.standard_name = "eastward_sea_water_velocity"
        print("  Writing ocean_current_u...", end="", flush=True)
        for t in range(n_time):
            v[t, :, :, :] = np.random.uniform(-2, 2, (n_lat, n_lon, n_depth)).astype(np.float32)
        print(" done")

        # --- Variable: ocean_current_v (float32, 4D) ---
        v = ds.createVariable("ocean_current_v", "f4", ("time", "lat", "lon", "depth"),
                              chunksizes=(1, 90, 90, n_depth))
        v.units = "m/s"
        v.long_name = "Northward Ocean Current"
        v.standard_name = "northward_sea_water_velocity"
        print("  Writing ocean_current_v...", end="", flush=True)
        for t in range(n_time):
            v[t, :, :, :] = np.random.uniform(-2, 2, (n_lat, n_lon, n_depth)).astype(np.float32)
        print(" done")

        # --- Variable: depth_levels (float64, 1D) ---
        v = ds.createVariable("depth_levels", "f8", ("depth",))
        v.units = "m"
        v.long_name = "Depth Below Sea Surface"
        v.positive = "down"
        v[:] = np.array([5, 10, 25, 50, 100, 200, 500, 1000, 1500, 2000, 2500, 3000, 4000, 5000, 5500],
                        dtype=np.float64)
        print("  Written depth_levels (1D)")

    size = os.path.getsize(path)
    print(f"  Created: {path} ({size / 1024 / 1024:.1f} MB)")
    print(f"  5 variables, 4 dimensions, 8 global attributes\n")


if __name__ == "__main__":
    a_path = os.path.join(_dir, "part_a.nc")
    b_path = os.path.join(_dir, "part_b.nc")

    create_part_a(a_path, target_mb=500)
    create_part_b(b_path, target_mb=500)

    print("=" * 50)
    print("MERGE TEST MATRIX")
    print("=" * 50)
    print("Shared dimensions (must match):  time=24, lat=360, lon=360")
    print("Part A only dimension:           level=10")
    print("Part B only dimension:           depth=15")
    print()
    print("Conflicting global attributes:   title, institution  (part_a wins)")
    print("Part A only attributes:          max_temp, min_temp, num_stations, etc.")
    print("Part B only attributes:          ocean_model, avg_salinity, max_depth, etc.")
    print()
    print("Part A variables:  temperature(4D), pressure(4D), wind_speed(4D), elevation(2D), station_id(1D)")
    print("Part B variables:  salinity(4D), sea_surface_temp(3D), ocean_current_u(4D), ocean_current_v(4D), depth_levels(1D)")
    print("No variable name conflicts — all 10 should appear in merged output.")
    print()
    print("Ready to upload!")
